# Security

The guard reads private data: each snapshot copies the whole Notes database, every note in it. This
page says what it reads, where the copy goes, what it never does, why a security tool may flag it
and how to check all of that.

## What it reads

The guard reads a Notes database only when you name it (`--store` or `NOTES_GUARD_STORE`) or allow
the default location with `NOTES_GUARD_ALLOW_REAL_STORE=1`; otherwise it stops before reading
anything. It never opens the real database with SQLite and never writes to it: it only copies it.

Reading the real database needs Full Disk Access for the terminal app, which is a broad permission.
The [quick start](README.md#quick-start) says how to limit it.

## Where the copy goes

Each snapshot copies the whole database and its write-ahead log, every note in it, into a private
temporary folder on the Mac, reads one note from the copy and deletes the copy. The command line
also deletes it when it is stopped with Ctrl-C, `Ctrl-\` (SIGQUIT), SIGTERM or SIGHUP. Once one of
these arrives, further ones are ignored until the copy is gone, so a second signal cannot cut the
delete short. From the command line only a hard kill (`kill -9`, a crash of the interpreter) can
leave the copy behind, in a folder named `notes_guard_*`. A library caller that wants the same cleanup on SIGTERM turns that signal into an
exception itself (see [Limits](README.md#limits)).

The restore plan and the before-write snapshot hold note text. By default they live in
`~/.notes_guard/`, outside the repository, with owner-only permissions.

## What it never does

Nothing is sent anywhere: the code opens no network connections and starts no other programs.

## Why an endpoint security tool may flag it

Copying `NoteStore.sqlite` is also something macOS data-stealing malware does, so an endpoint
security tool may flag the guard.

## How to check

Read `default_store()` and `_read_row()` in [`notes_guard.py`](notes_guard.py);
`grep -nE 'socket|urllib|http|subprocess|osascript' notes_guard.py` finds nothing.

## Reporting a problem

To report a security problem privately, use **Report a vulnerability** on this repository's **Security** tab.
