"""Single-producer latest-only tracking snapshots. No disk flush on each update.

A fixed 4-slot ring prevents a producer from overwriting the currently read slot
except when the consumer falls more than three updates behind. CRC and a second
header check reject torn reads. Producer PID is *not* an authority token; the
owner Unix socket and explicit configuration token are the authority boundary.
"""
from __future__ import annotations

import json
import mmap
import os
import secrets
import struct
import time
import zlib
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows test compatibility; production owner is Linux.
    fcntl = None

MAGIC = b'KRLTRK01'
VERSION = 1
SLOTS = 4
SLOT_BYTES = 65536
HEADER = struct.Struct('<8sIIQQ')  # magic, version, reserved, producer ID, latest generation (8-byte aligned)
ENTRY = struct.Struct('<QII')   # generation, JSON bytes, CRC32
HEADER_BYTES = 64
SIZE = HEADER_BYTES + SLOTS * SLOT_BYTES


class TrackingMmapError(RuntimeError):
    pass


class TrackingMmapContention(TrackingMmapError):
    """A torn/in-progress writer commit that merits an immediate bounded retry."""
    pass


class TrackingWriter:
    def __init__(self, path: Path, clock=time.monotonic):
        self.path = Path(path)
        self.clock = clock
        self.handle = None
        self.mm = None
        self.generation = 0
        self.producer_id = secrets.randbits(64) or 1

    def open(self):
        if self.mm is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        existed = self.path.exists()
        self.handle = self.path.open('r+b' if existed else 'w+b')
        if fcntl is not None:
            try:
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                self.handle.close(); self.handle = None
                raise TrackingMmapError('tracking mmap already has a live writer') from exc
        os.chmod(self.path, 0o640)
        if existed and self.path.stat().st_size != SIZE:
            self.handle.close(); self.handle = None
            raise TrackingMmapError('existing tracking mmap has incompatible size')
        if not existed:
            self.handle.truncate(SIZE)
        self.mm = mmap.mmap(self.handle.fileno(), SIZE)
        if existed and HEADER.unpack_from(self.mm, 0)[:2] != (MAGIC, VERSION):
            self.close()
            raise TrackingMmapError('existing tracking mmap has incompatible protocol')
        self.mm[:] = b'\0' * SIZE
        HEADER.pack_into(self.mm, 0, MAGIC, VERSION, 0, self.producer_id, 0)

    def write(self, payload: dict):
        if self.mm is None:
            raise TrackingMmapError('writer not open')
        data = json.dumps({'mono': self.clock(), **payload}, separators=(',', ':'), allow_nan=False).encode('utf8')
        if len(data) > SLOT_BYTES - ENTRY.size:
            raise TrackingMmapError('tracking snapshot exceeds fixed slot capacity')
        self.generation += 1
        generation = self.generation
        offset = HEADER_BYTES + generation % SLOTS * SLOT_BYTES
        self.mm[offset + ENTRY.size:offset + ENTRY.size + len(data)] = data
        ENTRY.pack_into(self.mm, offset, generation, len(data), zlib.crc32(data) & 0xffffffff)
        struct.pack_into('<Q', self.mm, HEADER.size - 8, generation)
        return generation

    def verify_path_integrity(self):
        """Reject a missing/replaced pathname without reopening or repairing it."""
        if self.mm is None or self.handle is None:
            raise TrackingMmapError('tracking writer not open')
        try:
            opened = os.fstat(self.handle.fileno())
            linked = self.path.stat()
        except FileNotFoundError as exc:
            raise TrackingMmapError('tracking mmap pathname missing') from exc
        except OSError as exc:
            raise TrackingMmapError(f'tracking mmap pathname unavailable: {exc}') from exc
        if (opened.st_dev, opened.st_ino) != (linked.st_dev, linked.st_ino):
            raise TrackingMmapError('tracking mmap pathname replaced')
        if opened.st_size != SIZE or linked.st_size != SIZE:
            raise TrackingMmapError('tracking mmap backing file incompatible')
        header = HEADER.unpack_from(self.mm, 0)
        if header[:2] != (MAGIC, VERSION) or header[3] != self.producer_id:
            raise TrackingMmapError('tracking mmap producer identity incompatible')

    def close(self):
        if self.mm is not None:
            self.mm.close()
            self.mm = None
        if self.handle is not None:
            self.handle.close()
            self.handle = None


class TrackingReader:
    def __init__(self, path: Path, *, stale_seconds=0.10, clock=time.monotonic):
        self.path = Path(path)
        self.stale_seconds = stale_seconds
        self.clock = clock
        self.handle = None
        self.mm = None
        self.last_producer = None

    def open(self):
        if self.mm is not None:
            return
        if not self.path.exists() or self.path.stat().st_size != SIZE:
            raise TrackingMmapError('tracking mmap missing or incompatible')
        self.handle = self.path.open('rb')
        self.mm = mmap.mmap(self.handle.fileno(), SIZE, access=mmap.ACCESS_READ)
        if HEADER.unpack_from(self.mm, 0)[:2] != (MAGIC, VERSION):
            self.close()
            raise TrackingMmapError('tracking mmap protocol mismatch')

    def read(self):
        if self.mm is None:
            self.open()
        first = HEADER.unpack_from(self.mm, 0)
        if first[:2] != (MAGIC, VERSION) or first[4] == 0:
            raise TrackingMmapError('no tracking snapshot')
        offset = HEADER_BYTES + first[4] % SLOTS * SLOT_BYTES
        generation, length, crc = ENTRY.unpack_from(self.mm, offset)
        if generation != first[4] or not (0 < length <= SLOT_BYTES - ENTRY.size):
            raise TrackingMmapContention('torn tracking snapshot')
        raw = self.mm[offset + ENTRY.size:offset + ENTRY.size + length]
        second = HEADER.unpack_from(self.mm, 0)
        if first != second or zlib.crc32(raw) & 0xffffffff != crc:
            raise TrackingMmapContention('tracking snapshot changed during read')
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise TrackingMmapError('invalid tracking JSON') from exc
        mono = float(value['mono'])
        age = self.clock() - mono
        if not (0 <= age <= self.stale_seconds):
            raise TrackingMmapError('tracking producer stale or clock invalid')
        value['producer_id'] = first[3]
        value['generation'] = generation
        value['age_ms'] = age * 1000
        return value

    def close(self):
        if self.mm is not None:
            self.mm.close()
            self.mm = None
        if self.handle is not None:
            self.handle.close()
            self.handle = None
