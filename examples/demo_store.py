#!/usr/bin/env python3
"""A synthetic Notes database for trying the guard without touching your own notes.

    create     build a small NoteStore.sqlite holding one made-up note (p1) with two highlights
    write      stand in for a scripted AppleScript write: edit the text, drop every highlight
    highlight  stand in for Edit > Find, then Format > Font > Highlight, in the Notes app

The file it builds has the same tables, columns and gzipped protobuf layout the guard reads from
the real store (docs/FORMAT.md). This script refuses to open anything inside the real Notes
folder, and `write` and `highlight` only work on a file that `create` made.
"""
from __future__ import annotations

import argparse
import contextlib
import gzip
import sqlite3
import sys
from pathlib import Path

NOTE_PK, DATA_PK = 1, 11
MARKER_TABLE = "NOTES_GUARD_DEMO"
HIGHLIGHT = 14
MAX_COLOR = 99  # highlight colors are small numbers; Format > Font > Highlight stored 5

BEFORE = [  # (text, {field: value}) runs; field 5 = 1 is bold, field 14 is the highlight color
    ("Packing list\n", {5: 1}),
    ("Fold the towels and the blanket\n", {}),
    ("Charge the camera battery", {HIGHLIGHT: 5}),
    ("\nFill the water bottles\nPut a spare ", {}),
    ("camera battery", {HIGHLIGHT: 5}),
    (" in the side pocket", {}),
]
AFTER_WRITE = [  # what an HTML body round trip leaves: one line edited, one added, no highlights
    ("Packing list\n", {5: 1}),
    ("Fold the towels and the quilt\nCharge the camera battery\nFill the water bottles\n"
     "Put a spare camera battery in the side pocket\nPack chargers", {}),
]


class DemoError(Exception):
    pass


def _guard():
    """Import notes_guard from the folder above this one, for its protobuf reader."""
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    import notes_guard

    return notes_guard


# Protobuf writing (the guard itself only reads) -------------------------------------------------
def _varint(value: int) -> bytes:
    if value < 0:
        raise DemoError(f"cannot store {value}: this writer only stores numbers from 0 up")
    out = bytearray()
    while True:
        low, value = value & 0x7F, value >> 7
        out.append(low | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _field(number: int, value) -> bytes:
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    data = value.encode("utf-8") if isinstance(value, str) else bytes(value)
    return _varint(number << 3 | 2) + _varint(len(data)) + data


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _encode(runs) -> bytes:
    """[(text, {field: value})] -> the gzipped note blob Notes keeps in ZICNOTEDATA.ZDATA."""
    text = "".join(t for t, _ in runs)
    body = _field(2, text)
    for piece, attrs in runs:
        if not piece:
            continue
        run = _field(1, _units(piece)) + b"".join(_field(f, v) for f, v in sorted(attrs.items()))
        body += _field(5, run)
    return gzip.compress(_field(1, 0) + _field(2, _field(2, 0) + _field(3, body)), mtime=0)


# The demo store ---------------------------------------------------------------------------------
def _check_path(path: Path) -> Path:
    path = path.expanduser()
    if any(part.casefold() == "group.com.apple.notes" for part in path.resolve().parts):  # the disk ignores case
        raise DemoError(f"{path} is inside the real Notes folder. The demo never touches it.")
    return path


def _open_demo(path: Path):
    path = _check_path(path)
    if not path.is_file():
        raise DemoError(f"there is no demo store at {path}. Run `create` first.")
    con = sqlite3.connect(str(path), timeout=5)
    found = con.execute("select 1 from sqlite_master where type = 'table' and name = ?", (MARKER_TABLE,)).fetchone()
    if not found:
        con.close()
        raise DemoError(f"{path} was not made by this script, so it will not be changed.")
    return con


def _save(con, runs, step: float = 60.0) -> None:
    con.execute("update ZICNOTEDATA set ZDATA = ? where Z_PK = ?", (_encode(runs), DATA_PK))
    con.execute("update ZICCLOUDSYNCINGOBJECT set ZMODIFICATIONDATE1 = ZMODIFICATIONDATE1 + ? where Z_PK = ?",
                (step, NOTE_PK))
    con.commit()


def create(path: Path) -> None:
    path = _check_path(path)
    if path.exists():
        raise DemoError(f"{path} already exists. Remove it or pick another path.")
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(str(path))) as con:
        con.execute(f"create table {MARKER_TABLE} (note text)")
        con.execute(f"insert into {MARKER_TABLE} values ('synthetic store for the notes_guard demo')")
        con.execute("create table ZICNOTEDATA (Z_PK integer primary key, ZNOTE integer, ZDATA blob)")
        con.execute("create table ZICCLOUDSYNCINGOBJECT (Z_PK integer primary key, ZNOTEDATA integer, "
                    "ZMODIFICATIONDATE1 timestamp, ZTITLE1 varchar)")
        con.execute("insert into ZICNOTEDATA values (?, ?, ?)", (DATA_PK, NOTE_PK, _encode(BEFORE)))
        # Modification time 0 is 2001-01-01 UTC, the Core Data epoch: plainly not a real date.
        con.execute("insert into ZICCLOUDSYNCINGOBJECT values (?, ?, 0, 'Packing list')", (NOTE_PK, DATA_PK))
        con.commit()
    print(f"Created {path} with note p1 (two highlights, one bold title).")


def write(path: Path) -> None:
    with contextlib.closing(_open_demo(path)) as con:
        _save(con, AFTER_WRITE)
    print("Rewrote note p1 the way an HTML body write does: one line edited, one added, highlights gone.")


def highlight(path: Path, text: str, occurrence: int = 1, color: int = 5) -> None:
    """Highlight the Nth case-insensitive, non-overlapping match, like Find and then Highlight."""
    if not 1 <= color <= MAX_COLOR:
        raise DemoError(f"the highlight color must be from 1 to {MAX_COLOR}, not {color}")
    guard = _guard()
    with contextlib.closing(_open_demo(path)) as con:
        (data,) = con.execute("select ZDATA from ZICNOTEDATA where Z_PK = ?", (DATA_PK,)).fetchone()
        try:
            snap = guard.Snapshot("p1", NOTE_PK, *guard.decode_note(data))
        except guard.NotesGuardError as exc:
            raise DemoError(f"the demo note cannot be read: {exc}") from exc
        folded = [c.casefold() for c in snap.text]
        starts = guard._find_starts(folded, text)
        if not 1 <= occurrence <= len(starts):
            raise DemoError(f"Find gives {len(starts)} match(es) for {text!r}; there is no occurrence {occurrence}.")
        start = _units(snap.text[:starts[occurrence - 1]])
        end = start + _units(text)
        per_unit = [dict(a) for a in snap.attrs]
        for k in range(start, end):
            per_unit[k][HIGHLIGHT] = color
        merged = []
        for k, attrs in enumerate(per_unit):
            if merged and merged[-1][1] == attrs:
                merged[-1][0].append(k)
            else:
                merged.append(([k], attrs))
        _save(con, [(snap.slice(ks[0], ks[-1] + 1), attrs) for ks, attrs in merged])
    print(f"Highlighted occurrence {occurrence} of {text!r} in color {color}.")


def _whole_number(low: int, high=None):
    """argparse type: a whole number from low to high."""
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
        if value < low or (high is not None and value > high):
            raise argparse.ArgumentTypeError(
                f"must be {low} or more, not {text}" if high is None else f"must be from {low} to {high}, not {text}")
        return value
    return parse


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Synthetic Notes database for trying notes_guard.py.")
    commands = parser.add_subparsers(dest="command", metavar="{create,write,highlight}")
    commands.required = True
    for name, help_text in (("create", "build the demo store with one note, p1"),
                            ("write", "edit p1 the way a scripted HTML write does (highlights are lost)")):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("store", type=Path, help="path of the demo NoteStore.sqlite")
    sub = commands.add_parser("highlight", help="highlight text in p1, like Find + Format > Font > Highlight")
    sub.add_argument("store", type=Path, help="path of the demo NoteStore.sqlite")
    sub.add_argument("text", help="text to find")
    sub.add_argument("--occurrence", type=_whole_number(1), default=1,
                     help="which Find match to highlight (default: 1)")
    sub.add_argument("--color", type=_whole_number(1, MAX_COLOR), default=5,
                     help=f"highlight color number, 1 to {MAX_COLOR} (default: 5)")
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            create(args.store)
        elif args.command == "write":
            write(args.store)
        else:
            highlight(args.store, args.text, args.occurrence, args.color)
    except (DemoError, sqlite3.Error) as exc:
        print(f"demo_store: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
