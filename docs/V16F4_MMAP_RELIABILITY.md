# V1.6F4 rich shared-memory pathname integrity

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

The rich-state publisher verifies its pathname at most once per second. The
check runs in the existing 50 Hz rich-publication thread, never in the 200 Hz
tracking/acquisition loop. It compares the open descriptor's device/inode and
size with the pathname and validates the mapped protocol and producer identity.

A missing, replaced, size-incompatible or producer-incompatible mapping raises
a clear `TrackingMmapError`. Existing owner error handling records the error in
health, clears `configured`, stops rich publication and consequently stops new
native tracking publication. Web consumption then follows the existing bounded
handoff and fail-closed rules. The owner does not open, unlink or write to the
replacement file, and no reference or encoder state is manufactured.

## Recovery boundary

V1.6F4 deliberately detects but does not automatically repair this lifecycle
fault. The current owner process remains alive after its rich worker stops, so
`Restart=on-failure` is not triggered automatically. Recovery remains a
controlled restart of `kairix-reallines-tracking.service`; the existing web
drop-in binds the web service lifecycle to the owner, after which both axes must
be referenced again.

A future automatic recovery should route the fatal rich-worker result to the
owner's main thread, terminate the process non-zero, and let the existing
systemd `Restart=on-failure` plus `BindsTo`/`PartOf` relationships restart the
pair. That needs a dedicated service-lifecycle test. It must not unlink or
adopt an unknown replacement mapping, so it is intentionally outside this
narrow correction.

## Cost

The healthy path adds two metadata syscalls and one fixed-size header inspection
per second on the rich worker. There is no new work in the 5 ms acquisition
tick and no extra JSON encoding, UART reader or filesystem polling loop.
