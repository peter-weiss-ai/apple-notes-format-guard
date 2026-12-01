"""before_write refusals, verify, the plan file, the command line and the demo walk-through."""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import notes_guard
from notes_fixtures import GuardTestCase, f_bytes, f_varint, make_store, note_bytes, set_note, styled_note

HL = {"highlight": 5}
ROOT = Path(__file__).resolve().parent.parent

BEFORE = ("Packing list\n", ("Charge the camera battery", HL), "\nPut a spare ", ("camera battery", HL), " in the side pocket")
AFTER_WRITE = ("Packing list\nCharge the camera battery\nPut a spare camera battery in the side pocket\nPack chargers",)
RESTORED = ("Packing list\n", ("Charge the camera battery", HL), "\nPut a spare ", ("camera battery", HL),
            " in the side pocket\nPack chargers")


class BeforeWriteTests(GuardTestCase):
    def test_snapshot_when_safe(self):
        store = self.store_with(*BEFORE)
        snap = notes_guard.before_write("p1", store, self.plan)
        self.assertEqual(len(notes_guard.highlight_runs(snap)), 2)

    def test_refuses_checklist_items(self):
        store = self.store_with("Packing\n", ("Tent", {"checklist": False}), "\nStove")
        with self.assertRaises(notes_guard.WriteRefused) as caught:
            notes_guard.before_write("p1", store, self.plan)
        self.assertIn("checklist items into plain bullets", str(caught.exception))
        self.assertIn("\n  - 'Tent'\n", str(caught.exception))
        self.assertNotIn("Stove", str(caught.exception))

    def test_refuses_while_a_restore_is_pending(self):
        store = self.store_with(*BEFORE)
        before = notes_guard.before_write("p1", store, self.plan)
        set_note(store, 1, styled_note(*AFTER_WRITE))
        notes_guard.after_write(before, store, self.plan, wait=0)
        with self.assertRaisesRegex(notes_guard.WriteRefused, "2 highlight\\(s\\) .* still waiting"):
            notes_guard.before_write("p1", store, self.plan)

    def test_unreadable_plan_is_a_clear_error(self):
        store = self.store_with(*BEFORE)
        self.plan.parent.mkdir(parents=True)
        self.plan.write_text("{not json", encoding="utf-8")
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "restore plan .* cannot be read"):
            notes_guard.before_write("p1", store, self.plan)
        self.plan.write_text(json.dumps({"note_id": "p1", "items": [{"text": "x"}]}), encoding="utf-8")
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "not in the form the guard writes"):
            notes_guard.before_write("p1", store, self.plan)


class VerifyTests(GuardTestCase):
    def setUp(self):
        super().setUp()
        self.store = self.store_with(*BEFORE)
        before = notes_guard.before_write("p1", self.store, self.plan)
        set_note(self.store, 1, styled_note(*AFTER_WRITE))
        report = notes_guard.after_write(before, self.store, self.plan, wait=0)
        self.assertEqual([(i["text"], i["occurrence"]) for i in report.plan],
                         [("Charge the camera battery", 1), ("camera battery", 2)])

    def items_left(self):
        plan = notes_guard.load_plan(self.plan)
        return None if plan is None else [i["text"] for i in plan["items"]]

    def test_nothing_restored_yet(self):
        result = notes_guard.verify(self.store, self.plan)
        self.assertFalse(result)
        self.assertEqual(len(result.missing), 2)
        self.assertEqual(self.items_left(), ["Charge the camera battery", "camera battery"])

    def test_wrong_occurrence_does_not_count(self):
        # The first copy of "camera battery" sits inside a highlighted line. The first version of
        # the guard accepted that as the restore; the planned copy is the second one.
        set_note(self.store, 1, styled_note("Packing list\n", ("Charge the camera battery", HL),
                                            "\nPut a spare camera battery in the side pocket\nPack chargers"))
        result = notes_guard.verify(self.store, self.plan)
        self.assertEqual([i["text"] for i in result.restored], ["Charge the camera battery"])
        self.assertEqual([i["text"] for i in result.missing], ["camera battery"])
        self.assertEqual(self.items_left(), ["camera battery"])

    def test_wrong_color_does_not_count(self):
        set_note(self.store, 1, styled_note("Packing list\n", ("Charge the camera battery", {"highlight": 2}),
                                            "\nPut a spare ", ("camera battery", HL), " in the side pocket\nPack chargers"))
        result = notes_guard.verify(self.store, self.plan)
        self.assertEqual([i["text"] for i in result.missing], ["Charge the camera battery"])

    def test_half_highlighted_does_not_count(self):
        set_note(self.store, 1, styled_note("Packing list\n", ("Charge the", HL), " camera battery",
                                            "\nPut a spare ", ("camera battery", HL), " in the side pocket\nPack chargers"))
        result = notes_guard.verify(self.store, self.plan)
        self.assertEqual([i["text"] for i in result.missing], ["Charge the camera battery"])

    def test_all_back_clears_the_plan(self):
        set_note(self.store, 1, styled_note(*RESTORED))
        result = notes_guard.verify(self.store, self.plan)
        self.assertTrue(result)
        self.assertEqual(len(result.restored), 2)
        self.assertFalse(self.plan.exists())
        self.assertFalse(notes_guard.verify(self.store, self.plan).note_id, "a second verify has nothing to do")

    def test_note_edited_since_the_plan_is_followed_through_the_edit(self):
        set_note(self.store, 1, styled_note("Camera battery first: Packing list\n", ("Charge the camera battery", HL),
                                            "\nPut a spare ", ("camera battery", HL), " in the side pocket\nPack chargers"))
        self.assertTrue(notes_guard.verify(self.store, self.plan))
        self.assertFalse(self.plan.exists())

    def test_missing_item_is_re_pointed_after_an_edit(self):
        set_note(self.store, 1, styled_note("Camera battery first: Packing list\n", ("Charge the camera battery", HL),
                                            "\nPut a spare camera battery in the side pocket\nPack chargers"))
        result = notes_guard.verify(self.store, self.plan)
        [item] = result.missing
        self.assertEqual((item["text"], item["occurrence"], item["of"]), ("camera battery", 3, 3))
        plan = notes_guard.load_plan(self.plan)
        self.assertTrue(plan["note_text"].startswith("Camera battery first"))
        self.assertEqual(plan["note_text"][item["start"]:item["end"]], "camera battery")

    def test_item_whose_text_is_gone_is_reported_and_stops_blocking(self):
        # The first version of the guard kept such an item forever and refused every later
        # write. Here the planned copy of "camera battery" is deleted; the copy that is left,
        # highlighted inside another line, must not be taken for it.
        set_note(self.store, 1, styled_note("Packing list\n", ("Charge the camera battery", HL), "\nPack chargers"))
        result = notes_guard.verify(self.store, self.plan)
        self.assertFalse(result)
        self.assertEqual([i["text"] for i in result.restored], ["Charge the camera battery"])
        self.assertEqual([i["text"] for i in result.gone], ["camera battery"])
        self.assertEqual(result.missing, [])
        self.assertFalse(self.plan.exists())
        notes_guard.before_write("p1", self.store, self.plan)  # no longer refused

    def test_item_whose_text_was_edited_is_gone(self):
        set_note(self.store, 1, styled_note("Packing list\nCharge the camera bag\n"
                                            "Put a spare camera battery in the side pocket\nPack chargers"))
        result = notes_guard.verify(self.store, self.plan)
        self.assertEqual([i["text"] for i in result.gone], ["Charge the camera battery"])
        self.assertEqual([i["text"] for i in result.missing], ["camera battery"])

    def test_discard_one_item_or_all(self):
        gone = notes_guard.discard_plan(self.plan, [2])
        self.assertEqual([i["text"] for i in gone], ["camera battery"])
        self.assertEqual(self.items_left(), ["Charge the camera battery"])
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "there is no item 5"):
            notes_guard.discard_plan(self.plan, [5])
        notes_guard.discard_plan(self.plan)
        self.assertIsNone(self.items_left())
        self.assertEqual(notes_guard.discard_plan(self.plan), [])
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "nothing to drop"):
            notes_guard.discard_plan(self.plan, [1])

    def test_damaged_plan_can_still_be_discarded(self):
        self.plan.write_text("{damaged", encoding="utf-8")
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "cannot be read"):
            notes_guard.verify(self.store, self.plan)
        notes_guard.discard_plan(self.plan)
        self.assertFalse(self.plan.exists())

    def test_unreadable_note_keeps_the_plan(self):
        set_note(self.store, 1, None)
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "locked note"):
            notes_guard.verify(self.store, self.plan)
        self.assertTrue(self.plan.exists(), "an error leaves the plan alone")

    def test_plan_made_against_another_store_is_refused(self):
        # Another database's note with the same number must not pass, or clear the plan.
        other = self.store_with(*RESTORED)
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "made against the Notes database at .*same --store"):
            notes_guard.verify(other, self.plan)
        self.assertEqual(self.items_left(), ["Charge the camera battery", "camera battery"])


class StatePathSafetyTests(GuardTestCase):
    """The plan and snapshot paths are typed by hand; a mix-up must never cost the user a file."""

    def setUp(self):
        super().setUp()
        self.store = self.store_with(*BEFORE)
        self.store_bytes = self.store.read_bytes()

    def test_discard_will_not_delete_a_file_that_is_not_a_plan(self):
        victim = self.tmp / "victim.txt"
        victim.write_text("keep me", encoding="utf-8")
        package = self.tmp / "package.json"
        package.write_text('{"name": "something else"}', encoding="utf-8")
        cases = [
            (victim, "not a .json file"),
            (package, "JSON file but not a restore plan"),
            (self.store, "is the Notes database"),
        ]
        for path, message in cases:
            with self.subTest(path=path.name):
                with self.assertRaisesRegex(notes_guard.NotesGuardError, message):
                    notes_guard.discard_plan(path, store=self.store)
                self.assertTrue(path.exists())
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep me")
        self.assertEqual(self.store.read_bytes(), self.store_bytes)

    def test_store_named_only_by_the_environment_is_protected_too(self):
        with mock.patch.dict(os.environ, {notes_guard.STORE_ENV: str(self.store)}):
            with self.assertRaisesRegex(notes_guard.NotesGuardError, "is the Notes database"):
                notes_guard.discard_plan(self.store)
            for suffix in ("-wal", "-shm", "-journal", "-SHM", "-Journal"):
                with self.assertRaisesRegex(notes_guard.NotesGuardError, "is the Notes database"):
                    notes_guard.discard_plan(Path(str(self.store) + suffix))
            with self.assertRaisesRegex(notes_guard.NotesGuardError, "is the Notes database"):
                notes_guard.discard_plan(self.store.with_name(self.store.name.upper()))
        self.assertEqual(self.store.read_bytes(), self.store_bytes)

    def test_nothing_is_written_or_deleted_in_the_notes_folder(self):
        folder = self.tmp / notes_guard.NOTES_FOLDER
        folder.mkdir()
        plan = folder / "restore_plan.json"
        plan.write_text("{damaged", encoding="utf-8")
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "inside the Notes folder"):
            notes_guard.discard_plan(plan)
        self.assertTrue(plan.exists())
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "inside the Notes folder"):
            notes_guard._write_json(folder / "before_write.json", {})
        shouting = self.tmp / notes_guard.NOTES_FOLDER.upper() / "snap.json"  # the disk ignores case
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "inside the Notes folder"):
            notes_guard._write_json(shouting, {})
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["restore_plan.json"])

    def test_damaged_plan_with_plan_fields_can_be_discarded(self):
        self.plan.parent.mkdir(parents=True)
        self.plan.write_text(json.dumps({"note_id": "p1", "items": "not a list"}), encoding="utf-8")
        self.assertEqual(notes_guard.discard_plan(self.plan), [])
        self.assertFalse(self.plan.exists())


class CommandLineTests(GuardTestCase):
    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = notes_guard.main(["--plan-file", str(self.plan), *args])
            except SystemExit as exc:  # argparse
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_snapshot_plan_verify(self):
        store = str(self.store_with(*BEFORE))
        code, out, _ = self.cli("--store", store, "show", "p1")
        self.assertEqual(code, 0)
        self.assertIn("highlight (color 5): 'camera battery'", out)

        code, out, _ = self.cli("--store", store, "snapshot", "p1")
        self.assertEqual(code, 0)
        snapshot_file = self.plan.with_name("before_write.json")
        self.assertTrue(snapshot_file.exists())

        set_note(Path(store), 1, styled_note(*AFTER_WRITE))
        code, out, _ = self.cli("--store", store, "plan", "--wait", "0")
        self.assertEqual(code, notes_guard.EXIT_RESTORE)
        self.assertIn("2. 'camera battery' (color 5; Find occurrence 2 of 2)", out)
        self.assertFalse(snapshot_file.exists(), "the snapshot holds note text and is removed once used")

        code, out, _ = self.cli("plan", "--show")
        self.assertEqual(code, notes_guard.EXIT_RESTORE)
        self.assertIn("Pending for note p1", out)

        code, out, _ = self.cli("--store", store, "verify")
        self.assertEqual(code, notes_guard.EXIT_RESTORE)
        self.assertIn("MISSING  'camera battery'", out)

        set_note(Path(store), 1, styled_note(*RESTORED))
        code, out, _ = self.cli("--store", store, "verify")
        self.assertEqual((code, out.splitlines()[-1]), (0, "All highlights are back. Restore plan cleared."))

    def test_lost_bold_exits_4(self):
        store = self.store_with(("Packing list", {"bold": True}), "\nBuy milk")
        self.cli("--store", str(store), "snapshot", "p1")
        set_note(store, 1, styled_note("Packing list\nBuy milk"))
        code, out, err = self.cli("--store", str(store), "plan", "--wait", "0")
        self.assertEqual(code, notes_guard.EXIT_LOST)
        self.assertIn("bold/italic: 'Packing list'", err)

    def test_user_mistakes_are_messages_not_tracebacks(self):
        store = str(self.store_with("Hi"))
        cases = [
            (("--store", store, "show", "my note"), "not a note id"),
            (("--store", store, "show", "p" + "9" * 20), "not a note id"),
            (("--store", store, "show", "p" + "9" * 5000), "not a note id"),
            (("--store", store, "show", "//STORE-ID/ICFolder/p1"), "not a note id"),
            (("--store", store, "show", "p404"), "not in the Notes database"),
            (("--store", str(self.tmp), "show", "p1"), "is not a file"),
            (("--store", str(self.tmp / "nope.sqlite"), "show", "p1"), "there is no Notes database"),
            (("--store", store, "plan"), "no before-write snapshot"),
        ]
        for args, message in cases:
            with self.subTest(args=args):
                code, out, err = self.cli(*args)
                self.assertEqual(code, notes_guard.EXIT_ERROR)
                self.assertIn(message, err)
                self.assertNotIn("Traceback", err)

    def test_crafted_inputs_are_messages_not_tracebacks(self):
        text_highlight = note_bytes("Title\nBuy milk", [f_varint(1, 6), f_varint(1, 8) + f_bytes(14, b"\x05")])
        odd_highlight = make_store(self.tmp / "odd.sqlite", {1: text_highlight})
        far_future = self.store_with("Hello")
        set_note(far_future, 1, styled_note("Hello"), modified=1e300)
        deep = self.tmp / "deep.json"
        deep.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
        cases = [
            (("--store", str(odd_highlight), "show", "p1"), notes_guard.EXIT_ERROR, "is not a number"),
            (("--store", str(far_future), "show", "p1"), notes_guard.EXIT_OK, "last modified unknown"),
            (("--store", str(far_future), "plan", "--before", str(deep)), notes_guard.EXIT_ERROR, "cannot be read"),
        ]
        for args, want, message in cases:
            with self.subTest(args=args[2:]):
                code, out, err = self.cli(*args)
                self.assertEqual(code, want, err)
                self.assertIn(message, out + err)
                self.assertNotIn("Traceback", err)
        self.assertTrue(deep.exists(), "a file that is not a snapshot is not deleted")

    def make_plan(self):
        """snapshot, scripted write, plan: leaves a two-item plan for BEFORE."""
        store = self.store_with(*BEFORE)
        self.assertEqual(self.cli("--store", str(store), "snapshot", "p1")[0], 0)
        set_note(store, 1, styled_note(*AFTER_WRITE))
        self.assertEqual(self.cli("--store", str(store), "plan", "--wait", "0")[0], notes_guard.EXIT_RESTORE)
        return store

    def test_drop_and_discard(self):
        self.make_plan()
        code, out, _ = self.cli("plan", "--drop", "2")
        self.assertEqual(code, notes_guard.EXIT_RESTORE)
        self.assertEqual(out.splitlines(), ["Dropped 1 item(s) from the restore plan:", "  - 'camera battery'"])
        code, _, err = self.cli("plan", "--drop", "5")
        self.assertEqual(code, notes_guard.EXIT_ERROR)
        self.assertIn("the plan has items 1 to 1; there is no item 5", err)
        code, out, _ = self.cli("plan", "--discard")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), [f"Removed the restore plan at {self.plan} (1 item(s)):",
                                            "  - 'Charge the camera battery'"])
        self.assertFalse(self.plan.exists())
        self.assertEqual(self.cli("plan", "--discard")[:2], (0, "No restore plan to drop.\n"))
        code, _, err = self.cli("plan", "--drop", "1")
        self.assertEqual(code, notes_guard.EXIT_ERROR)
        self.assertIn("nothing to drop", err)

    def test_drop_the_last_item_exits_0(self):
        self.make_plan()
        self.assertEqual(self.cli("plan", "--drop", "1", "--drop", "2")[0], 0)
        self.assertFalse(self.plan.exists())

    def test_discard_refuses_files_that_are_not_plans(self):
        store = self.store_with("Hi")
        victim = self.tmp / "victim.txt"
        victim.write_text("keep me", encoding="utf-8")
        for plan_file, message in ((victim, "will not delete it"), (store, "is the Notes database")):
            with self.subTest(plan_file=plan_file.name):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = notes_guard.main(["--store", str(store), "--plan-file", str(plan_file), "plan", "--discard"])
                self.assertEqual(code, notes_guard.EXIT_ERROR)
                self.assertIn(message, err.getvalue())
                self.assertTrue(plan_file.exists())

    def test_verify_exits_4_when_planned_text_is_gone(self):
        store = self.make_plan()
        set_note(store, 1, styled_note("Packing list\n", ("Charge the camera battery", HL), "\nPack chargers"))
        code, out, _ = self.cli("--store", str(store), "verify")
        self.assertEqual(code, notes_guard.EXIT_LOST)
        self.assertIn("ok       'Charge the camera battery'", out)
        self.assertIn("GONE     'camera battery' (changed or removed since the plan; dropped from it)", out)
        self.assertFalse(self.plan.exists())

    def test_snapshot_out_and_plan_before(self):
        store = self.store_with(*BEFORE)
        custom = self.tmp / "elsewhere" / "mine.json"
        code, out, _ = self.cli("--store", str(store), "snapshot", "p1", "--out", str(custom))
        self.assertEqual(code, 0)
        self.assertIn(f"to {custom}", out)
        self.assertEqual(json.loads(custom.read_text(encoding="utf-8"))["store"], str(store.resolve()))
        self.assertEqual(self.cli("--store", str(store), "snapshot", "p1", "--out", str(custom))[0], 0,
                         "an earlier snapshot may be replaced")
        set_note(store, 1, styled_note(*AFTER_WRITE))
        code, out, _ = self.cli("--store", str(store), "plan", "--before", str(custom), "--wait", "0")
        self.assertEqual(code, notes_guard.EXIT_RESTORE)
        self.assertIn("2. 'camera battery' (color 5; Find occurrence 2 of 2)", out)
        self.assertFalse(custom.exists(), "the snapshot is removed once used")

    def test_plan_before_will_not_read_or_delete_in_the_notes_folder(self):
        store = self.store_with(*BEFORE)
        self.assertEqual(self.cli("--store", str(store), "snapshot", "p1")[0], 0)
        folder = self.tmp / notes_guard.NOTES_FOLDER
        folder.mkdir()
        inside = folder / "snap.json"
        inside.write_bytes(self.plan.with_name("before_write.json").read_bytes())
        set_note(store, 1, styled_note(*AFTER_WRITE))
        for before in (inside, store):
            with self.subTest(before=before.name):
                code, _, err = self.cli("--store", str(store), "plan", "--before", str(before), "--wait", "0")
                self.assertEqual(code, notes_guard.EXIT_ERROR)
                self.assertRegex(err, "inside the Notes folder|is the Notes database")
                self.assertTrue(before.exists())

    def test_snapshot_out_will_not_replace_other_files(self):
        store = self.store_with(*BEFORE)
        before = store.read_bytes()
        victim = self.tmp / "victim.txt"
        victim.write_text("keep me", encoding="utf-8")
        for out_file, message in ((victim, "not a snapshot the guard wrote"), (store, "is the Notes database")):
            with self.subTest(out_file=out_file.name):
                code, _, err = self.cli("--store", str(store), "snapshot", "p1", "--out", str(out_file))
                self.assertEqual(code, notes_guard.EXIT_ERROR)
                self.assertIn(message, err)
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep me")
        self.assertEqual(store.read_bytes(), before)

    def test_other_highlight_color_gets_its_own_restore_step(self):
        store = self.store_with("Note\n", ("Renew passport", {"highlight": 2}))
        self.cli("--store", str(store), "snapshot", "p1")
        set_note(store, 1, styled_note("Note\nRenew passport"))
        code, out, _ = self.cli("--store", str(store), "plan", "--wait", "0")
        self.assertEqual(code, notes_guard.EXIT_RESTORE)
        self.assertIn("Items in color 2 need that color back, not the one Format > Font > Highlight sets\n(5)", out)
        code, out, _ = self.cli("--store", str(store), "verify")
        self.assertIn("Items in color 2 need that color back", out)

    def test_wait_must_be_a_finite_number_of_seconds(self):
        for wait in ("inf", "nan", "-3", "601", "soon"):
            with self.subTest(wait=wait):
                code, _, err = self.cli("plan", "--wait", wait)
                self.assertEqual(code, 2)
                self.assertIn("argument --wait", err)

    def test_version(self):
        code, out, _ = self.cli("--version")
        self.assertEqual((code, out), (0, f"notes_guard.py {notes_guard.__version__}\n"))

    def test_note_id_is_required(self):
        code, _, err = self.cli("show")
        self.assertEqual(code, 2)
        self.assertIn("the following arguments are required: note", err)

    def test_help_runs_as_a_script(self):
        env = dict(os.environ, HOME=str(self.tmp))
        done = subprocess.run([sys.executable, str(ROOT / "notes_guard.py"), "--help"], capture_output=True,
                              text=True, timeout=60, env=env)
        self.assertEqual(done.returncode, 0)
        self.assertIn("show,snapshot,plan,verify", done.stdout)


class DemoWalkThroughTests(unittest.TestCase):
    """The commands in the README's quick start, run as a reader would run them."""

    def test_readme_walk_through(self):
        with tempfile.TemporaryDirectory(prefix="notes_guard_demo_") as tmp:
            env = dict(os.environ, HOME=tmp, NOTES_GUARD_STORE="demo/NoteStore.sqlite",
                       NOTES_GUARD_PLAN="demo/plan.json")

            def run(*args):
                done = subprocess.run([sys.executable, *args], cwd=tmp, env=env, capture_output=True,
                                      text=True, timeout=60)
                return done.returncode, done.stdout + done.stderr

            demo, guard = str(ROOT / "examples" / "demo_store.py"), str(ROOT / "notes_guard.py")
            steps = [
                ((demo, "create", "demo/NoteStore.sqlite"), 0, "Created"),
                ((guard, "show", "p1"), 0, "highlight (color 5): 'camera battery'"),
                ((guard, "snapshot", "p1"), 0, "Highlighted stretches a write will remove: 2"),
                ((demo, "write", "demo/NoteStore.sqlite"), 0, "highlights gone"),
                ((guard, "plan"), 3, "2. 'camera battery' (color 5; Find occurrence 2 of 2)"),
                ((demo, "highlight", "demo/NoteStore.sqlite", "Charge the camera battery"), 0, "occurrence 1"),
                ((guard, "verify"), 3, "MISSING  'camera battery'"),
                ((demo, "highlight", "demo/NoteStore.sqlite", "camera battery", "--occurrence", "2"), 0, "occurrence 2"),
                ((guard, "verify"), 0, "All highlights are back"),
            ]
            for args, code, text in steps:
                with self.subTest(step=" ".join(Path(a).name if a in (demo, guard) else a for a in args)):
                    got, output = run(*args)
                    self.assertEqual(got, code, output)
                    self.assertIn(text, output)
            self.assertEqual(sorted(p.name for p in (Path(tmp) / "demo").iterdir()), ["NoteStore.sqlite"])

    def test_demo_refuses_the_real_notes_folder_and_foreign_files(self):
        sys.path.insert(0, str(ROOT / "examples"))
        try:
            import demo_store
        finally:
            sys.path.remove(str(ROOT / "examples"))
        with tempfile.TemporaryDirectory() as tmp:
            for folder in ("group.com.apple.notes", "GROUP.com.apple.Notes"):
                fake = Path(tmp) / folder / "NoteStore.sqlite"
                for action in (lambda: demo_store.create(fake), lambda: demo_store.write(fake)):
                    with self.assertRaisesRegex(demo_store.DemoError, "real Notes folder"):
                        action()
                self.assertFalse(fake.parent.exists())
            other = Path(tmp) / "other.sqlite"
            other.write_bytes(b"")
            with self.assertRaisesRegex(demo_store.DemoError, "not made by this script"):
                demo_store.write(other)
            with self.assertRaisesRegex(demo_store.DemoError, "from 0 up"):
                demo_store._varint(-1)

    def test_demo_rejects_bad_numbers_quickly(self):
        # A negative color once made the demo's varint writer loop forever.
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, HOME=tmp)
            demo = str(ROOT / "examples" / "demo_store.py")
            store = str(Path(tmp) / "NoteStore.sqlite")
            subprocess.run([sys.executable, demo, "create", store], capture_output=True, timeout=60, check=True, env=env)
            for option, value in (("--color", "-1"), ("--color", "0"), ("--color", "100"), ("--occurrence", "0")):
                with self.subTest(option=option, value=value):
                    done = subprocess.run([sys.executable, demo, "highlight", store, "camera battery", option, value],
                                          capture_output=True, text=True, timeout=30, env=env)
                    self.assertEqual(done.returncode, 2)
                    self.assertIn(f"argument {option}", done.stderr)


if __name__ == "__main__":
    unittest.main()
