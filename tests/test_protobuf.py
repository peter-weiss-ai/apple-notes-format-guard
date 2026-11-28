"""The hand-written protobuf reader: varints, the four wire types the guard accepts, bad input."""
from __future__ import annotations

import struct
import unittest

import notes_guard
from notes_fixtures import f_bytes, f_fixed32, f_fixed64, f_varint, key, varint


class VarintTests(unittest.TestCase):
    def test_round_trip(self):
        for value in (0, 1, 127, 128, 300, 16383, 16384, 2**31 - 1, 2**32, 2**63 - 1, 2**64 - 1):
            with self.subTest(value=value):
                data = b"\xff" + varint(value) + b"\x00"  # read from the middle of a buffer
                got, end = notes_guard.read_varint(data, 1)
                self.assertEqual(got, value)
                self.assertEqual(end, len(data) - 1)

    def test_known_encodings(self):
        self.assertEqual(varint(1), b"\x01")
        self.assertEqual(varint(150), b"\x96\x01")
        self.assertEqual(notes_guard.read_varint(b"\xac\x02", 0), (300, 2))

    def test_truncated_varint_is_an_error_not_an_index_error(self):
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "middle of a varint"):
            notes_guard.read_varint(b"\x80\x80", 0)

    def test_overlong_varint_is_rejected(self):
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "longer than 10 bytes"):
            notes_guard.read_varint(b"\x80" * 11 + b"\x01", 0)


class FieldTests(unittest.TestCase):
    def test_all_four_wire_types_round_trip(self):
        double = struct.pack("<d", 2.5)
        single = struct.pack("<f", 0.5)
        data = (f_varint(1, 300) + f_fixed64(2, double) + f_bytes(3, "Avery") + f_fixed32(4, single)
                + f_varint(536870911, 7))  # the largest field number protobuf allows
        self.assertEqual(
            notes_guard.read_fields(data),
            [(1, 0, 300), (2, 1, double), (3, 2, b"Avery"), (4, 5, single), (536870911, 0, 7)],
        )

    def test_nested_and_empty_messages(self):
        inner = f_varint(1, 5) + f_bytes(2, b"")
        fields = notes_guard.read_fields(f_bytes(7, inner))
        self.assertEqual(fields, [(7, 2, inner)])
        self.assertEqual(notes_guard.read_fields(fields[0][2]), [(1, 0, 5), (2, 2, b"")])
        self.assertEqual(notes_guard.read_fields(b""), [])

    def test_repeated_fields_keep_their_order(self):
        data = f_bytes(5, b"a") + f_varint(1, 1) + f_bytes(5, b"b")
        self.assertEqual([v for f, _, v in notes_guard.read_fields(data) if f == 5], [b"a", b"b"])

    def test_groups_are_rejected(self):
        for wire in (3, 4):
            with self.subTest(wire=wire), self.assertRaisesRegex(notes_guard.NotesGuardError, "group"):
                notes_guard.read_fields(key(2, wire) + f_varint(1, 1))

    def test_unknown_wire_types_are_rejected(self):
        for wire in (6, 7):
            with self.subTest(wire=wire), self.assertRaisesRegex(notes_guard.NotesGuardError, "unknown wire type"):
                notes_guard.read_fields(key(2, wire) + b"\x00")

    def test_field_zero_is_rejected(self):
        with self.assertRaisesRegex(notes_guard.NotesGuardError, "field number 0"):
            notes_guard.read_fields(b"\x00\x01")

    def test_values_that_run_past_the_end_are_errors(self):
        cases = {
            "length-delimited": key(3, 2) + varint(10) + b"short",
            "fixed64": key(2, 1) + b"\x00" * 7,
            "fixed32": key(4, 5) + b"\x00" * 3,
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaisesRegex(notes_guard.NotesGuardError, "past the end"):
                notes_guard.read_fields(data)


if __name__ == "__main__":
    unittest.main()
