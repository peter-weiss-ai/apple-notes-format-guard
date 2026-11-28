"""Synthetic Notes data for the tests: a tiny protobuf builder and a fake NoteStore.sqlite.

Nothing here reads the real Notes database. Every store is a temporary SQLite file holding just
the two tables and columns the guard queries.
"""
from __future__ import annotations

import contextlib
import gzip
import os
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import notes_guard

# ------------------------------------------------------------------------------------------------
# Protobuf writer (the inverse of notes_guard.read_fields)
# ------------------------------------------------------------------------------------------------


def varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("this builder only writes non-negative varints")
    out = bytearray()
    while True:
        low = value & 0x7F
        value >>= 7
        if value:
            out.append(low | 0x80)
        else:
            out.append(low)
            return bytes(out)


def key(field: int, wire: int) -> bytes:
    return varint(field << 3 | wire)


def f_varint(field: int, value: int) -> bytes:
    return key(field, 0) + varint(value)


def f_bytes(field: int, data) -> bytes:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return key(field, 2) + varint(len(data)) + data


def f_fixed64(field: int, data: bytes) -> bytes:
    assert len(data) == 8
    return key(field, 1) + data


def f_fixed32(field: int, data: bytes) -> bytes:
    assert len(data) == 4
    return key(field, 5) + data


def utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


# ------------------------------------------------------------------------------------------------
# Notes' note layout (docs/FORMAT.md)
# ------------------------------------------------------------------------------------------------
BLUE = b"".join(f_fixed32(n, struct.pack("<f", v)) for n, v in ((1, 0.0), (2, 0.3), (3, 0.9), (4, 1.0)))
RED = b"".join(f_fixed32(n, struct.pack("<f", v)) for n, v in ((1, 0.9), (2, 0.1), (3, 0.1), (4, 1.0)))


def run(length: int, *, bold=False, italic=False, underline=False, strike=False, link=None,
        color=None, highlight=None, checklist=None, font=None, style=None) -> bytes:
    """One attribute run. checklist is None, False (unchecked) or True (checked)."""
    parts = [f_varint(1, length)]
    paragraph = b""
    if style is not None:
        paragraph += f_varint(1, style)
    if checklist is not None:
        paragraph = f_varint(1, 103) + f_bytes(5, f_bytes(1, b"\x01" * 16) + f_varint(2, int(checklist)))
    if paragraph:
        parts.append(f_bytes(2, paragraph))
    if font:
        parts.append(f_bytes(3, f_bytes(1, font) + f_fixed32(2, struct.pack("<f", 13.0))))
    weight = (1 if bold else 0) | (2 if italic else 0)
    if weight:
        parts.append(f_varint(5, weight))
    if underline:
        parts.append(f_varint(6, 1))
    if strike:
        parts.append(f_varint(7, 1))
    if link:
        parts.append(f_bytes(9, link))
    if color:
        parts.append(f_bytes(10, color))
    if highlight is not None:
        parts.append(f_varint(14, highlight))
    return b"".join(parts)


def note_bytes(text: str, runs) -> bytes:
    """The gzipped protobuf Notes keeps in ZICNOTEDATA.ZDATA."""
    note = f_bytes(2, text) + b"".join(f_bytes(5, r) for r in runs)
    document = f_varint(2, 0) + f_bytes(3, note)
    root = f_varint(1, 0) + f_bytes(2, document)
    return gzip.compress(root)


def styled(*segments):
    """("plain text", {...run options...}) pairs -> (text, runs). Lengths in UTF-16 units."""
    text, runs = "", []
    for segment in segments:
        piece, options = (segment, {}) if isinstance(segment, str) else segment
        text += piece
        runs.append(run(utf16_len(piece), **options))
    return text, runs


def styled_note(*segments) -> bytes:
    return note_bytes(*styled(*segments))


def snap_of(*segments, note_id="p1") -> notes_guard.Snapshot:
    """A Snapshot straight from segments, through the same decoder the guard uses."""
    units, runs = notes_guard.decode_note(styled_note(*segments))
    return notes_guard.Snapshot(note_id, notes_guard.parse_note_id(note_id), units, runs, 0.0)


# ------------------------------------------------------------------------------------------------
# Fake store
# ------------------------------------------------------------------------------------------------
DATA_OFFSET = 100  # ZICNOTEDATA keys differ from note keys, so the join is really tested


def make_store(path: Path, notes: dict, wal: bool = False, columns=None) -> Path:
    """Create a NoteStore.sqlite with {note number: zdata} and modification time 1000.0."""
    columns = columns or ["Z_PK integer primary key", "Z_ENT integer", "ZNOTEDATA integer",
                          "ZMODIFICATIONDATE1 timestamp", "ZTITLE1 varchar"]
    with contextlib.closing(sqlite3.connect(str(path))) as con:
        if wal:
            con.execute("pragma journal_mode=wal")
        con.execute("create table ZICNOTEDATA (Z_PK integer primary key, Z_ENT integer, ZNOTE integer, ZDATA blob)")
        con.execute(f"create table ZICCLOUDSYNCINGOBJECT ({', '.join(columns)})")
        names = [c.split()[0] for c in columns]
        for pk, data in notes.items():
            con.execute("insert into ZICNOTEDATA (Z_PK, ZNOTE, ZDATA) values (?, ?, ?)",
                        (pk + DATA_OFFSET, pk, data))
            values = {"Z_PK": pk, "ZNOTEDATA": pk + DATA_OFFSET, "ZMODIFICATIONDATE1": 1000.0,
                      "ZTITLE1": "Synthetic note"}
            use = [n for n in names if n in values]
            con.execute(
                f"insert into ZICCLOUDSYNCINGOBJECT ({', '.join(use)}) values ({', '.join('?' * len(use))})",
                [values[n] for n in use],
            )
        con.commit()
    return path


def bump_mtime(path: Path) -> None:
    """Move a file's mtime forward one second, so the store signature always changes."""
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


def set_note(path: Path, pk: int, data, modified: float = None) -> None:
    """Stand-in for Notes saving a note: replace its data and move its modification time."""
    with contextlib.closing(sqlite3.connect(str(path))) as con:
        if modified is None:
            row = con.execute("select ZMODIFICATIONDATE1 from ZICCLOUDSYNCINGOBJECT where Z_PK = ?", (pk,)).fetchone()
            modified = (row[0] or 0) + 60.0
        con.execute("update ZICNOTEDATA set ZDATA = ? where Z_PK = ?", (data, pk + DATA_OFFSET))
        con.execute("update ZICCLOUDSYNCINGOBJECT set ZMODIFICATIONDATE1 = ? where Z_PK = ?", (modified, pk))
        con.commit()
    bump_mtime(path)


class GuardTestCase(unittest.TestCase):
    """Temp folder per test. The real store and the real plan location are made unreachable."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="notes_guard_test_")
        self.tmp = Path(self._tmp.name)
        self.plan = self.tmp / "state" / "restore_plan.json"

        def no_real_store():
            raise AssertionError("a test reached for the real Notes database")

        def no_real_plan():
            raise AssertionError("a test reached for the default restore-plan path")

        for name, fake in (("default_store", no_real_store), ("default_plan_path", no_real_plan)):
            patcher = mock.patch.object(notes_guard, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def store_with(self, *segments, pk: int = 1, **kwargs) -> Path:
        """A new store (its own folder) holding one note built from segments."""
        folder = self.tmp / f"store{len(list(self.tmp.glob('store*')))}"
        folder.mkdir()
        return make_store(folder / "NoteStore.sqlite", {pk: styled_note(*segments)}, **kwargs)
