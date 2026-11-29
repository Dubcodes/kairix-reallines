# Shared-memory pathname integrity and controlled recovery

## Reproduced failure mechanism

On POSIX, unlinking the rich-state mmap pathname does not invalidate an
already-open file descriptor or mapping. The owner can therefore continue to
advance its orphaned mapping while an attached reader continues to see those
updates, but a newly created reader cannot open the expected pathname. If a
different file is created at the same pathname, it has a different inode and
does not receive the original owner's writes.

The POSIX regression tests use a temporary directory only. They cover both the
missing pathname and a replacement valid mmap with a different producer.

## Correction

The rich-state publisher verifies both the rich-state and native-pose pathnames
at most once per second. The
check runs in the existing 50 Hz rich-publication thread, never in the 200 Hz
tracking/acquisition loop. It compares the open descriptor's device/inode and
size with each pathname and validates both mapped protocols and producer identities.

A missing, replaced, size-incompatible or producer-incompatible mapping raises
a clear error. The owner clears `configured`, stops both publication threads,
and raises a fatal lifecycle error on its main thread. It never opens, unlinks
or writes to the replacement pathname.

## Recovery

The non-zero owner exit deliberately delegates recovery to the existing
`kairix-reallines-tracking.service` lifecycle. `Restart=on-failure` creates a
new owner and producer identity. `Upholds` plus the web service's
`BindsTo`/`PartOf` drop-in restarts the web process so it reopens the new files
and resends full configuration. Session-only encoder references are not stored
in configuration and must be established again; graphics remain invalid until
the required references return.

If a pathname was replaced rather than simply removed, the failing owner does
not adopt it. Writers also hold a nonblocking POSIX exclusive lock. A restarted
owner refuses a replacement still owned by another cooperative producer, and
refuses existing files with an incompatible size or protocol instead of
truncating them. Operators must inspect the journal and unexpected inode in
that case; this correction does not attempt to identify the external remover.

## Cost

The healthy path adds four metadata syscalls and two fixed-size header
inspections per second on the rich worker. There is no new work in the 5 ms
acquisition tick and no extra JSON encoding, UART reader or filesystem polling
loop.
