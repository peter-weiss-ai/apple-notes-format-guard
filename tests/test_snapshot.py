"""Reading one note from a copy of a synthetic NoteStore.sqlite, and decoding its runs."""
from __future__ import annotations

import contextlib
import gzip
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import notes_guard
from notes_fixtures import (BLUE, GuardTestCase, bump_mtime, f_bytes, f_varint, make_store, run,
                            snap_of, styled_note)


class SnapshotFromStoreTests(GuardTestCase):
    def test_reads_text_and_formatting(self):
        store = self.store_with(("Packing list\n", {"bold": True}), "Fold the towels\n",
                                ("Charge the camera battery", {"highlight": 5}), pk=7)
        snap = notes_guard.snapshot("STORE-ID/ICNote/p7", store)  # the tail of an AppleScript id
        self.assertEqual(snap.text, "Packing list\nFold the towels\nCharge the camera battery")
        self.assertEqual(snap.pk, 7)
        self.assertEqual(snap.modified, 1000.0)
        self.assertEqual(snap.attrs[0], ((5, 1),))
        self.assertEqual(notes_guard.highlight_runs(snap), [(29, 54, 5)])
        self.assertEqual(notes_guard.lossy_formatting(snap), [("highlight (color 5)", "Charge the camera battery")])
        self.assertEqual(snap.store, str(store.resolve()))

    def test_note_id_forms(self):
        for given in ("p12", "12", " p12 ", "STORE-ID/ICNote/p12", "//STORE-ID/ICNote/p12"):
            with self.subTest(given=given):
                self.assertEqual(notes_guard.parse_note_id(given), 12)
        self.assertEqual(notes_guard.parse_note_id("p" + "9" * 18), 10**18 - 1)  # still fits SQLite
        too_long = ("p" + "9" * 19, "p" + "9" * 5000)  # SQLite overflow; int() limit on 3.11+
        other_entities = ("//STORE-ID/ICFolder/p12", "STORE-ID/ICAttachment/p12")
        for bad in ("", "note", "p", "p12x", "../p12/extra", *too_long, *other_entities):
            with self.subTest(bad=bad[:30]), self.assertRaisesRegex(notes_guard.NotesGuardError, "not a note id"):
                notes_guard.parse_note_id(bad)

    def test_change_that_is_only_in_the_wal_is_seen(self):
        path = make_store(self.tmp / "NoteStore.sqlite", {1: styled_note("Old text")}, wal=True)
        with contextlib.closing(sqlite3.connect(str(path))) as writer:
            writer.execute("pragma wal_checkpoint(truncate)")
            writer.execute("pragma wal_autocheckpoint=0")
            writer.execute("update ZICNOTEDATA set ZDATA = ? where Z_PK = 101", (styled_note("New text"),))
            writer.commit()
            wal = Path(str(path) + "-wal")
            self.assertGreater(wal.stat().st_size, 0)
            # The main file alone still holds the old note: the change lives only in the WAL.
            with tempfile.TemporaryDirectory() as other:
                alone = Path(other) / "main_only.sqlite"
                shutil.copyfile(path, alone)
                with contextlib.closing(sqlite3.connect(str(alone))) as con:
                    data = con.execute("select ZDATA from ZICNOTEDATA where Z_PK = 101").fetchone()[0]
                self.assertIn(b"Old text", gzip.decompress(data))
            self.assertEqual(notes_guard.snapshot("p1", path).text, "New text")
            self.assertGreater(wal.stat().st_size, 0, "the guard must not checkpoint the real WAL")

    def test_null_data_row_is_a_clear_error(self):
        store = make_store(self.tmp / "NoteStore.sqlite", {3: None})
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "locked note"):
            notes_guard.snapshot("p3", store)

    def test_encrypted_data_is_a_clear_error(self):
        store = make_store(self.tmp / "NoteStore.sqlite", {3: b"\x8a\x11not gzip at all"})
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "not gzip.*locked note"):
            notes_guard.snapshot("p3", store)
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "not gzip"):
            notes_guard.decode_note(styled_note("Hello")[:-12])  # cut short

    def test_data_that_inflates_too_far_is_refused(self):
        bomb = gzip.compress(b"\0" * (notes_guard.MAX_NOTE_BYTES + 1))
        self.assertLess(len(bomb), 20_000)
        with self.assertRaisesRegex(notes_guard.NoteTooLarge, "inflates to more than 4 MiB"):
            notes_guard.decode_note(bomb)

    def test_missing_note(self):
        store = self.store_with("Hello")
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "note p9 is not in the Notes database"):
            notes_guard.snapshot("p9", store)

    def test_missing_column_names_the_column(self):
        columns = ["Z_PK integer primary key", "ZNOTEDATA integer", "ZMODIFICATIONDATE timestamp"]
        store = make_store(self.tmp / "NoteStore.sqlite", {1: styled_note("Hi")}, columns=columns)
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "no column ZMODIFICATIONDATE1"):
            notes_guard.snapshot("p1", store)

    def test_missing_table(self):
        path = self.tmp / "NoteStore.sqlite"
        with contextlib.closing(sqlite3.connect(str(path))) as con:
            con.execute("create table something_else (x)")
            con.commit()
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "table ZICNOTEDATA is missing"):
            notes_guard.snapshot("p1", path)

    def test_no_store_file(self):
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "there is no Notes database"):
            notes_guard.snapshot("p1", self.tmp / "absent.sqlite")

    def test_store_that_is_a_folder(self):
        with self.assertRaises(notes_guard.NotesGuardError) as caught:
            notes_guard.snapshot("p1", self.tmp)
        self.assertIn("is not a file", str(caught.exception))
        self.assertNotIn("Full Disk Access", str(caught.exception), "only a permission error needs that hint")

    def test_body_stored_as_text_is_a_clear_error(self):
        store = make_store(self.tmp / "NoteStore.sqlite", {3: "plain text, not a blob"})
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "stored body is a str"):
            notes_guard.snapshot("p3", store)

    def test_not_a_database(self):
        path = self.tmp / "NoteStore.sqlite"
        path.write_bytes(b"this is not sqlite" * 100)
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "consistent copy.*could not be read"):
            notes_guard.snapshot("p1", path)

    def test_unreadable_store_mentions_full_disk_access(self):
        store = self.store_with("Hi")
        with mock.patch.object(notes_guard.shutil, "copyfile", side_effect=PermissionError(1, "Operation not permitted")):
            with self.assertRaisesRegex(notes_guard.NotesGuardError, "Full Disk Access"):
                notes_guard.snapshot("p1", store)

    def test_torn_copy_is_taken_again(self):
        store = self.store_with("Steady text")
        real_copy = shutil.copyfile
        calls = []

        def copy_then_write(src, dst, *args, **kwargs):
            out = real_copy(src, dst, *args, **kwargs)
            calls.append(src)
            if len(calls) == 1:
                bump_mtime(store)  # Notes wrote while the first copy was being taken
            return out

        with mock.patch.object(notes_guard.shutil, "copyfile", side_effect=copy_then_write):
            snap = notes_guard.snapshot("p1", store)
        self.assertEqual(snap.text, "Steady text")
        self.assertEqual(len(calls), 2, "the first, torn copy is thrown away and taken again")

    def test_store_that_never_holds_still_gives_up_with_a_reason(self):
        store = self.store_with("Busy")
        real_copy = shutil.copyfile

        def always_written(src, dst, *args, **kwargs):
            out = real_copy(src, dst, *args, **kwargs)
            bump_mtime(store)
            return out

        with mock.patch.object(notes_guard.shutil, "copyfile", side_effect=always_written), \
                mock.patch.object(notes_guard.time, "sleep"):
            with self.assertRaisesRegex(notes_guard.NotesGuardError, "consistent copy .* 3 attempts"):
                notes_guard.snapshot("p1", store)

    def test_snapshot_round_trips_through_json(self):
        store = self.store_with(("Link", {"link": "https://example.com/a"}), " and ",
                                ("blue", {"color": BLUE, "highlight": 2}), " 😀")
        snap = notes_guard.snapshot("p1", store)
        again = notes_guard.Snapshot.from_dict(json.loads(json.dumps(snap.to_dict())))
        self.assertEqual(again.text, snap.text)
        self.assertEqual(again.runs, snap.runs)
        self.assertEqual(again.store_sig, snap.store_sig)
        self.assertEqual(again.fingerprint(), snap.fingerprint())

    def test_bad_snapshot_file(self):
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "not a snapshot file"):
            notes_guard.Snapshot.from_dict({"text": "x"})

    def test_corrupt_run_lengths_are_refused_before_anything_is_expanded(self):
        # A huge length used to be expanded first and ended in MemoryError.
        good = snap_of("Hi").to_dict()
        for runs, message in (([[2**62, [], False]], "cover 4611686018427387904 UTF-16 units"),
                              ([[2**62, [], False], [2 - 2**62, [], False]], "negative length")):
            with self.subTest(runs=runs[0][0]):
                with self.assertRaisesRegex(notes_guard.NotesGuardError, f"not a snapshot file.*{message}"):
                    notes_guard.Snapshot.from_dict(dict(good, runs=runs))
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "not a snapshot file"):
            notes_guard.Snapshot.from_dict(dict(good, store=["not", "a", "path"]))


class DecodeTests(GuardTestCase):
    def test_emoji_take_two_utf16_units_and_positions_line_up(self):
        snap = snap_of("Pack 🎒 and ", ("👋 say hi", {"highlight": 5}), " to Dana 🌮")
        self.assertEqual(len(snap), len(snap.text.encode("utf-16-le")) // 2)
        self.assertEqual(len(snap.text), 29)
        self.assertEqual(len(snap), 32)  # three emoji, one extra unit each
        [(start, end, color)] = notes_guard.highlight_runs(snap)
        self.assertEqual((start, end, color), (12, 21, 5))
        self.assertEqual(snap.slice(start, end), "👋 say hi")
        self.assertEqual(snap.highlight[start - 1], None)
        self.assertEqual(snap.highlight[start], 5)

    def test_checklist_items_are_found(self):
        snap = snap_of("Packing\n", ("Tent\n", {"checklist": False}), ("Stove", {"checklist": True}))
        self.assertEqual(
            notes_guard.lossy_formatting(snap), [("checklist item", "Tent"), ("checklist item", "Stove")]
        )

    def test_other_paragraph_styles_are_not_checklists(self):
        snap = snap_of(("Heading\n", {"style": 1}), ("- bullet", {"style": 100}))
        self.assertEqual(notes_guard.lossy_formatting(snap), [])

    def test_runs_shorter_than_the_text_are_refused(self):
        data = raw_note("Hello there", [run(5), run(3)])
        units, runs = notes_guard.decode_note(data)
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "cover 8 UTF-16 units but the text has 11"):
            notes_guard.Snapshot("p1", 1, units, runs)

    def test_runs_longer_than_the_text_are_refused_through_snapshot(self):
        store = make_store(self.tmp / "NoteStore.sqlite", {1: raw_note("Hi", [run(5)])})
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "note p1: the attribute runs cover 5"):
            notes_guard.snapshot("p1", store)

    def test_run_without_a_length(self):
        bad_run = f_varint(5, 1)
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "no length"):
            notes_guard.decode_note(raw_note("Hi", [bad_run]))

    def test_missing_document_or_note(self):
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "no document"):
            notes_guard.decode_note(gzip.compress(f_varint(1, 1)))
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "no note body"):
            notes_guard.decode_note(gzip.compress(f_bytes(2, f_varint(2, 0))))

    def test_invalid_utf8_text(self):
        note = f_bytes(2, b"\xff\xfe") + f_bytes(5, run(2))
        data = gzip.compress(f_bytes(2, f_bytes(3, note)))
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "not valid UTF-8"):
            notes_guard.decode_note(data)

    def test_empty_note(self):
        units, runs = notes_guard.decode_note(raw_note("", []))
        self.assertEqual((units, runs), (b"", []))


def raw_note(text, runs):
    """A note whose runs are given raw, so their lengths can be wrong on purpose."""
    note = f_bytes(2, text) + b"".join(f_bytes(5, r) for r in runs)
    return gzip.compress(f_bytes(2, f_varint(2, 0) + f_bytes(3, note)))


if __name__ == "__main__":
    unittest.main()
