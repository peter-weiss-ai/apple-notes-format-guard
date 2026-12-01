"""After a write: which text survived, what formatting it lost, and the restore plan."""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from unittest import mock

import notes_guard
from notes_fixtures import BLUE, RED, GuardTestCase, set_note, snap_of, styled_note

HL = {"highlight": 5}
SMALL_VOCABULARY = ("the a to and of in for on call book trip hotel car rental confirm send pack buy "
                    "milk tent").split()


def plan_view(report):
    """The parts of each plan item a person acts on."""
    return [(i["text"], i["color"], i["occurrence"], i["of"], i["partial"]) for i in report.plan]


class CompareTests(unittest.TestCase):
    def test_highlight_lost_on_unchanged_text_is_planned(self):
        before = snap_of("Packing list\n", "Fold the towels\n", ("Charge the camera battery", HL))
        after = snap_of("Packing list\n", "Fold the towels\n", "Charge the camera battery\n", "Pack chargers")
        report = notes_guard.compare(before, after)
        self.assertTrue(report)
        self.assertEqual(plan_view(report), [("Charge the camera battery", 5, 1, 1, False)])
        item = report.plan[0]
        self.assertEqual(after.slice(item["start"], item["end"]), "Charge the camera battery")
        self.assertEqual(report.lost, [])
        self.assertEqual(report.edited, [])

    def test_edited_highlighted_text_is_reported_not_planned(self):
        before = snap_of("Plan\n", ("Call Avery", HL), "\nBuy milk")
        after = snap_of("Plan\n", "Email Jordan", "\nBuy milk")
        report = notes_guard.compare(before, after)
        self.assertFalse(report)
        self.assertEqual(report.plan, [])
        self.assertEqual(report.edited, ["Call Avery"])

    def test_similar_words_are_not_taken_for_unchanged_text(self):
        before = snap_of(("cat", HL), "\nend")
        after = snap_of("cot\nend")
        report = notes_guard.compare(before, after)
        self.assertEqual(report.plan, [])
        self.assertEqual(report.edited, ["cat"])

    def test_partly_edited_highlight_still_plans_the_unchanged_part(self):
        # The first version of the guard missed this: one changed word meant no plan and no warning at all.
        before = snap_of("Plan\n", ("Call Avery about the camping trip", HL))
        after = snap_of("Plan\n", "Call Avery about the fishing trip")
        report = notes_guard.compare(before, after)
        self.assertTrue(report)
        self.assertEqual(plan_view(report), [
            ("Call Avery about the", 5, 1, 1, True),
            ("trip", 5, 1, 1, True),
        ])
        self.assertEqual(report.edited, ["Call Avery about the camping trip"])

    def test_text_inserted_inside_a_highlight(self):
        before = snap_of(("Pack the tent", HL))
        after = snap_of("Pack the big tent")
        report = notes_guard.compare(before, after)
        self.assertEqual([i["text"] for i in report.plan], ["Pack the", "tent"])
        self.assertTrue(all(i["partial"] for i in report.plan))

    def test_highlight_spanning_two_lines_is_planned_line_by_line(self):
        before = snap_of("Plan\n", ("Call Avery\nEmail Jordan", HL), "\nBuy milk")
        after = snap_of("Plan\n", "Call Avery\nEmail Jordan\nBuy milk")
        report = notes_guard.compare(before, after)
        self.assertEqual(plan_view(report), [("Call Avery", 5, 1, 1, False), ("Email Jordan", 5, 1, 1, False)])

    def test_soft_line_break_also_splits_the_plan(self):
        before = snap_of(("Call Avery\u2028Email Jordan", HL))
        after = snap_of("Call Avery\u2028Email Jordan")
        self.assertEqual([i["text"] for i in notes_guard.compare(before, after).plan], ["Call Avery", "Email Jordan"])

    def test_repeated_text_gets_the_right_occurrence(self):
        # Find in Notes ignores case, so the title counts as the first copy.
        before = snap_of("Camera battery notes\n", ("Charge the camera battery", HL), "\nPut a spare ",
                         ("camera battery", HL), " in the side pocket")
        after = snap_of("Camera battery notes\nCharge the camera battery\nPut a spare camera battery in the side pocket\nPack chargers")
        self.assertEqual(plan_view(notes_guard.compare(before, after)), [
            ("Charge the camera battery", 5, 1, 1, False),
            ("camera battery", 5, 3, 3, False),
        ])

    def test_occurrence_positions_survive_case_folding_that_changes_length(self):
        # "İ".lower() is two characters; counting on lower-cased text would shift every offset.
        before = snap_of("İİİ hotel\n", ("hotel", HL))
        after = snap_of("İİİ hotel\nhotel")
        self.assertEqual(plan_view(notes_guard.compare(before, after)), [("hotel", 5, 2, 2, False)])

    def test_emoji_before_the_highlight(self):
        before = snap_of("🎒🎒 Packing\n", ("Tent 🏕️ and stove", HL))
        after = snap_of("🎒🎒 Packing\nTent 🏕️ and stove\n🌮 Snacks")
        [item] = notes_guard.compare(before, after).plan
        self.assertEqual(item["text"], "Tent 🏕️ and stove")
        self.assertEqual(after.slice(item["start"], item["end"]), "Tent 🏕️ and stove")
        self.assertEqual(item["start"], len("🎒🎒 Packing\n".encode("utf-16-le")) // 2)

    def test_moved_line_is_still_unchanged_text(self):
        before = snap_of("Groceries\n", "Buy milk\n", ("Call Avery", HL), "\nPack chargers")
        after = snap_of("Groceries\nCall Avery\nBuy milk\nPack chargers")
        self.assertEqual(plan_view(notes_guard.compare(before, after)), [("Call Avery", 5, 1, 1, False)])

    def test_changed_highlight_color_is_planned_in_the_old_color(self):
        before = snap_of("Note\n", ("Renew passport", {"highlight": 2}))
        after = snap_of("Note\n", ("Renew passport", HL))
        self.assertEqual(plan_view(notes_guard.compare(before, after)), [("Renew passport", 2, 1, 1, False)])

    def test_part_of_a_run_that_kept_its_highlight_is_not_planned(self):
        before = snap_of(("Call Avery today", HL))
        after = snap_of(("Call Avery", HL), " today")
        self.assertEqual([i["text"] for i in notes_guard.compare(before, after).plan], ["today"])

    def test_lost_bold_link_and_color_are_reported(self):
        before = snap_of(("Packing list", {"bold": True}), "\nSee ", ("the map", {"link": "https://example.com/map"}),
                         "\n", ("Urgent", {"color": RED}), "\n", ("Renew passport", HL))
        after = snap_of("Packing list\nSee the map\n", ("Urgent", {"color": BLUE}), "\nRenew passport")
        report = notes_guard.compare(before, after)
        self.assertEqual(report.lost, [("bold/italic", "Packing list"), ("link", "the map"), ("text color", "Urgent")])
        self.assertEqual([i["text"] for i in report.plan], ["Renew passport"])

    def test_nothing_lost(self):
        before = snap_of(("Packing list", {"bold": True}), "\nFold the towels")
        after = snap_of(("Packing list", {"bold": True}), "\nFold the towels and the quilt\nPack chargers")
        report = notes_guard.compare(before, after)
        self.assertFalse(report)
        self.assertEqual((report.plan, report.lost, report.edited), ([], [], []))

    def test_find_starts_is_case_insensitive_and_does_not_overlap(self):
        folded = [c.casefold() for c in "Aaa aA"]
        self.assertEqual(notes_guard._find_starts(folded, "aa"), [0, 4])
        self.assertEqual(notes_guard._find_starts(folded, ""), [])

    def test_overlapped_copy_has_no_occurrence_number(self):
        before = snap_of("a", ("aa", HL))
        after = snap_of("aaa")
        [item] = notes_guard.compare(before, after).plan
        self.assertEqual((item["text"], item["occurrence"], item["of"]), ("aa", None, 1))
        self.assertIn("select it by hand", notes_guard._item_line(1, item))


class LargeRewriteTests(unittest.TestCase):
    """A write that edits most of a long note: bounded time, and the plan is still right."""

    @staticmethod
    def lines(count, width=10):
        # A small, repetitive vocabulary is the slow case for matching words.
        size = len(SMALL_VOCABULARY)
        return [" ".join(SMALL_VOCABULARY[(n * 7 + k * 3 + n * k) % size] for k in range(width)) + f" {n}"
                for n in range(count)]

    def test_every_line_edited_in_a_long_note_is_fast(self):
        # Matching words across the whole block took more than a minute here.
        lines = self.lines(500)
        segments = []
        for n, line in enumerate(lines):
            segments += [(line, HL) if n % 10 == 0 else line, "\n"]
        before = snap_of(*segments[:-1])
        after = snap_of("\n".join(line + " done" for line in lines))
        self.assertGreater(len(before), 20_000)
        started = time.perf_counter()
        report = notes_guard.compare(before, after)
        self.assertLess(time.perf_counter() - started, 2.0)
        self.assertEqual([i["text"] for i in report.plan], lines[::10])
        self.assertTrue(all(after.slice(i["start"], i["end"]) == i["text"] for i in report.plan))
        self.assertEqual(report.edited, [])

    def test_lining_up_repeated_lines_has_a_bound(self):
        # 40,000 blank lines once took 113 s; a repeating pattern with no unchanged ends was worse.
        blank = "\n" * 40_000
        repeat_a = "\n".join(["", "", "a"] * 2000)
        repeat_b = "\n".join(["a", "", "b"] * 2000)
        for before_text, after_text in (("Title\n" + blank + "end", "Title\n" + blank + "END"),
                                        ("x\n" + repeat_a + "\ny", "z\n" + repeat_b + "\nw")):
            started = time.perf_counter()
            where = notes_guard._align(before_text, after_text)
            self.assertLess(time.perf_counter() - started, 10.0)
            self.assertEqual(len(where), len(before_text))
        same = "Title\n" + blank
        self.assertEqual(notes_guard._align(same, same), list(range(len(same))))
        where = notes_guard._align("Title\n" + blank + "end", "Title\n" + blank + "END")
        self.assertEqual(where[:-3], list(range(len(blank) + 6)), "the unchanged lines are kept")

    def test_large_rewrite_with_lines_added_and_removed(self):
        lines = self.lines(300)
        highlighted = {40, 150, 250}
        segments = []
        for n, line in enumerate(lines):
            segments += [(line, HL) if n in highlighted else line, "\n"]
        before = snap_of(*segments[:-1])
        new_lines = []
        for n, line in enumerate(lines):
            if n == 200:
                continue  # removed
            words = line.split()
            words[0] = "changed"  # every line edited
            new_lines.append(" ".join(words))
            if n == 100:
                new_lines.append("a line the write added")
        after = snap_of("\n".join(new_lines))
        report = notes_guard.compare(before, after)
        self.assertEqual([i["text"] for i in report.plan], [" ".join(lines[n].split()[1:]) for n in sorted(highlighted)])
        self.assertTrue(all(i["partial"] for i in report.plan))
        self.assertEqual(len(report.edited), 3)


class AfterWriteTests(GuardTestCase):
    def setUp(self):
        super().setUp()
        self.store = self.store_with("Packing list\n", ("Charge the camera battery", HL), "\nBuy milk")
        self.before = notes_guard.before_write("p1", self.store, self.plan)

    def write(self, *segments):
        set_note(self.store, 1, styled_note(*segments))

    def test_plan_is_saved_with_owner_only_permissions(self):
        self.write("Packing list\nCharge the camera battery\nBuy milk\nPack chargers")
        report = notes_guard.after_write(self.before, self.store, self.plan, wait=0)
        self.assertTrue(report.restore_needed)
        saved = json.loads(self.plan.read_text(encoding="utf-8"))
        self.assertEqual(saved["note_id"], "p1")
        self.assertEqual(saved["store"], str(self.store.resolve()))
        self.assertEqual(saved["note_text"], "Packing list\nCharge the camera battery\nBuy milk\nPack chargers")
        self.assertEqual([i["text"] for i in saved["items"]], ["Charge the camera battery"])
        self.assertEqual(self.plan.stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(p.name for p in self.plan.parent.iterdir()), ["restore_plan.json"])

    def test_failed_plan_write_leaves_the_old_plan(self):
        self.write("Packing list\nCharge the camera battery\nBuy milk\nPack chargers")
        notes_guard.after_write(self.before, self.store, self.plan, wait=0)
        old = self.plan.read_bytes()
        self.write("Note moved on\nPacking list\nCharge the camera battery\nBuy milk\nPack chargers")
        with mock.patch.object(notes_guard.os, "replace", side_effect=OSError(28, "No space left on device")):
            with self.assertRaisesRegex(notes_guard.NotesGuardError, "cannot write .*No space left"):
                notes_guard.verify(self.store, self.plan)  # would rewrite the plan for the edited note
        self.assertEqual(self.plan.read_bytes(), old)
        self.assertEqual(sorted(p.name for p in self.plan.parent.iterdir()), ["restore_plan.json"])
        self.assertTrue(os.access(self.plan, os.R_OK))

    def test_snapshot_from_another_store_is_refused(self):
        other = self.store_with("Packing list\nCharge the camera battery\nBuy milk")
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "made against the Notes database at .*same --store"):
            notes_guard.after_write(self.before, other, self.plan, wait=0)
        self.assertFalse(self.plan.exists())

    def test_wait_must_be_a_finite_number_of_seconds(self):
        for wait, poll in ((float("inf"), 0.5), (float("nan"), 0.5), (-1, 0.5), (601, 0.5), (1, 0)):
            with self.subTest(wait=wait, poll=poll):
                with self.assertRaisesRegex(notes_guard.NotesGuardError, "wait must be from 0 to 600"):
                    notes_guard.after_write(self.before, self.store, self.plan, wait=wait, poll=poll)

    def test_nothing_lost_writes_no_plan(self):
        self.write("Packing list\n", ("Charge the camera battery", HL), "\nBuy milk and eggs")
        report = notes_guard.after_write(self.before, self.store, self.plan, wait=0)
        self.assertFalse(report)
        self.assertFalse(self.plan.exists())

    def test_lost_bold_raises_after_saving_the_plan(self):
        store = self.store_with(("Packing list", {"bold": True}), "\n", ("Renew passport", HL), pk=2)
        before = notes_guard.before_write("p2", store, self.plan)
        set_note(store, 2, styled_note("Packing list\nRenew passport"))
        with self.assertRaises(notes_guard.FormattingLost) as caught:
            notes_guard.after_write(before, store, self.plan, wait=0)
        self.assertIn("bold/italic: 'Packing list'", str(caught.exception))
        self.assertEqual(caught.exception.report.lost, [("bold/italic", "Packing list")])
        self.assertTrue(self.plan.exists(), "the highlight plan is saved before the error is raised")

    def test_lost_link_raises(self):
        store = self.store_with("See ", ("the map", {"link": "https://example.com/map"}), pk=3)
        before = notes_guard.before_write("p3", store, self.plan)
        set_note(store, 3, styled_note("See the map"))
        with self.assertRaisesRegex(notes_guard.FormattingLost, "link: 'the map'"):
            notes_guard.after_write(before, store, self.plan, wait=0)
        self.assertFalse(self.plan.exists())

    def test_write_never_seen_is_an_error_not_a_pass(self):
        # The first version of the guard compared the old snapshot with itself here and
        # reported "nothing lost".
        calls = []
        real_snapshot = notes_guard.snapshot

        def counting(*args, **kwargs):
            calls.append(args)
            return real_snapshot(*args, **kwargs)

        with mock.patch.object(notes_guard, "snapshot", side_effect=counting):
            with self.assertRaisesRegex(notes_guard.WriteNotSeen, "did not change .* within 0.3 s"):
                notes_guard.after_write(self.before, self.store, self.plan, wait=0.3, poll=0.02)
        self.assertEqual(len(calls), 1, "while nothing moves, polling is a stat, not a copy of the database")

    def test_write_that_lands_during_the_wait_is_picked_up(self):
        timer = threading.Timer(0.3, self.write, args=("Packing list\nCharge the camera battery\nBuy milk",))
        started = time.monotonic()
        timer.start()
        try:
            report = notes_guard.after_write(self.before, self.store, self.plan, wait=5, poll=0.05)
        finally:
            timer.join()
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual([i["text"] for i in report.plan], ["Charge the camera battery"])

    def test_store_change_that_leaves_the_note_alone_keeps_waiting(self):
        other = threading.Timer(0.1, set_note, args=(self.store, 1, styled_note(
            "Packing list\n", ("Charge the camera battery", HL), "\nBuy milk")), kwargs={"modified": 1000.0})
        mine = threading.Timer(0.5, self.write, args=("Packing list\nCharge the camera battery\nBuy milk",))
        other.start()
        mine.start()
        try:
            report = notes_guard.after_write(self.before, self.store, self.plan, wait=5, poll=0.05)
        finally:
            other.join()
            mine.join()
        self.assertEqual([i["text"] for i in report.plan], ["Charge the camera battery"])

    def test_pending_plan_stops_a_second_comparison(self):
        self.plan.parent.mkdir(parents=True)
        self.plan.write_text(json.dumps({"note_id": "p1", "note_text": "x", "items": []}), encoding="utf-8")
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "already pending"):
            notes_guard.after_write(self.before, self.store, self.plan, wait=0)


if __name__ == "__main__":
    unittest.main()
