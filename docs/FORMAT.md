# How Notes stores a note

This is the part of the Apple Notes storage format that `notes_guard.py` reads. Apple does not
document this format. The field numbers below match what community reverse-engineering of the
Notes database has published, and they were checked against notes created for the purpose when the
guard was written. No code from those projects is used here. The macOS version they were checked on was
not recorded, so treat every number here as something an OS update could change. This project
is independent and not made or endorsed by Apple.

## Where it lives

| What | Where |
| --- | --- |
| Database | `~/Library/Group Containers/group.com.apple.notes/NoteStore.sqlite` |
| Recent writes | `NoteStore.sqlite-wal` next to it (SQLite write-ahead log) |
| Permission needed | Full Disk Access for the terminal app that runs the guard (System Settings > Privacy & Security > Full Disk Access). Without it, macOS refuses to let the terminal read the folder. |

The guard reads this database only when it is named (`--store` or `NOTES_GUARD_STORE`) or
`NOTES_GUARD_ALLOW_REAL_STORE=1` is set, and it never opens it. Each snapshot copies
`NoteStore.sqlite` and its `-wal` file into a new owner-only temporary folder, opens the copy
with `sqlite3`, and deletes the folder afterwards. Nothing is ever written to the Notes folder: the guard also refuses to put its
own restore plan or snapshot there, or over the database and its `-wal` and `-shm` files, if a
path is given by mistake. Notes writes to the database all the time, so the guard takes the
file sizes and modification times before and after copying, and takes the copy again if they
moved (up to three tries).

The WAL copy matters. Notes' most recent save is often only in the write-ahead log, so a copy
of the main file alone can show the note as it was before the write.

## The two tables the guard reads

| Table | Column | Meaning |
| --- | --- | --- |
| `ZICCLOUDSYNCINGOBJECT` | `Z_PK` | The note's number. The id AppleScript gives a note is a Core Data URL ending in `/ICNote/p123`; that note is number 123. Folders and attachments are numbered in the same table, so the guard accepts an id with a slash only when it names an `ICNote`. |
| | `ZNOTEDATA` | Key of the note's row in `ZICNOTEDATA` |
| | `ZMODIFICATIONDATE1` | Last modified, in seconds since 2001-01-01 UTC (the Core Data epoch) |
| `ZICNOTEDATA` | `Z_PK` | Row key |
| | `ZDATA` | The note body: a gzipped protobuf message. `NULL` for some locked notes; a locked note's body is encrypted, so it is not gzip either way. |

If a table or column is missing, the guard stops with an error that names it rather than
guessing.

## The protobuf inside `ZDATA`

The guard has its own protobuf reader (a few dozen lines), so it needs no schema file and no
third-party package. It accepts the four wire types the format uses (varint, 64-bit,
length-delimited, 32-bit) and rejects groups and anything else.

```
root
  field 2  document
    field 2  version (varint)
    field 3  note
      field 2  text (UTF-8 string, the whole note including the title line)
      field 5  attribute run (repeated, in order; together they cover the text end to end)
```

### Attribute runs

Each run gives the formatting of the next stretch of text. The length is counted in UTF-16
code units, not characters, so an emoji outside the Basic Multilingual Plane counts as 2. The
guard expands the runs to one entry per UTF-16 unit and checks that they add up to the length of
the text. If they do not, it stops with an error instead of comparing misaligned formatting.

| Field | Holds | Type | What the guard does with it |
| --- | --- | --- | --- |
| 1 | Run length, in UTF-16 units | varint | Expands the run |
| 2 | Paragraph style | message (below) | Looks for a checklist |
| 3 | Font: 1 name, 2 point size, 3 hints | message | Not compared |
| 5 | Font weight (emphasis): 1 bold, 2 italic, 3 both | varint | Compared |
| 6 | Underline | varint | Compared |
| 7 | Strikethrough | varint | Compared |
| 8 | Superscript or subscript | varint | Not compared |
| 9 | Link URL | string | Compared |
| 10 | Text color: 1 red, 2 green, 3 blue, 4 alpha, each a 32-bit float | message | Compared (as stored bytes) |
| 12 | Attachment information | message | Not compared |
| 14 | Highlight: a small number naming the highlight color (an "emphasis style") | varint | Compared, and restored |

When the guard was written, Format > Font > Highlight in the Notes app stored the value 5.
Other values are the app's other highlight colors; the guard does not map numbers to color
names. A highlight is restored only in its original color, so for any value other than 5 the
restore steps ask for that color to be picked in the app's format controls.

### Paragraph style (run field 2)

| Field | Holds |
| --- | --- |
| 1 | Style type: title, heading, body, monospaced, bulleted, dashed or numbered list, checklist |
| 2 | Alignment |
| 4 | Indent level |
| 5 | Checklist item: a message with 1 an id and 2 done (0 or 1) |
| 8 | Block quote |

The guard only looks at field 5. A scripted write turns checklist items into plain bullets,
and the guard has no way to put them back, so it refuses the write instead.

## What a scripted write can carry

A script that edits a note through AppleScript reads `body` as HTML and writes the whole body
back. Notes rebuilds the stored runs from that HTML.

| Formatting | Carried by the HTML round trip (as observed) | How the guard handles it |
| --- | --- | --- |
| Bold, italic | Yes | Compared on unchanged text; a loss is an error |
| Underline, strikethrough | Yes | Compared; a loss is an error |
| Links | Yes | Compared; a loss is an error |
| Text color | Yes | Compared; a change is an error |
| Highlight | No | Saved in a restore plan, restored in the app, then verified |
| Checklist items | No, they become plain bullets | Write refused before it happens |
| Fonts, superscript, attachments, other paragraph styles | Not checked | Not compared |
