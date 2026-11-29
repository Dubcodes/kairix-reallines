"""50-Hz web presentation of independently calculated camera state.

This loop never opens UART, runs camera mapping, or sends an RPC per frame.
Browser WebSocket publication still belongs to the existing web event loop.
"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from copy import deepcopy

from .tracking_mmap import TrackingMmapError
from .native_pose import LatestPoseReader, NativePoseError
from .pose_handoff_guard import HandoffGuard
from .runtime import publish_pose_once


def mark_unavailable(store):
    store.tracking['valid'] = False
    store.tracking['available'] = False
    store.tracking['integrity'] = 'UNKNOWN'
    for runtime in store.tracking['axes'].values():
        if runtime.get('source') == 'pico_uart':
            runtime['valid'] = False
            runtime['driver_alive'] = False
            runtime['availability'] = 'UNAVAILABLE'
            runtime['integrity'] = 'UNKNOWN'
            runtime['health'] = 'ERROR'
            runtime['status'] = 'Dedicated tracking unavailable or stale'
    store.camera['valid'] = False
    store.camera['world_valid'] = False
    store.camera['tracking_integrity'] = 'UNKNOWN'


def adopt(store, state, last_identity):
    identity = (state['producer_id'], state['generation'])
    if identity == last_identity:
        return identity
    if last_identity is not None and identity[0] != last_identity[0]:
        # Never interpolate across two producer lifetimes.
        store.pose_history.reset('dedicated tracking producer changed')
        store._pose_reference_key = None
    store.tracking = deepcopy(state['tracking'])
    store.camera = deepcopy(state['camera'])
    # A local operator Zoom endpoint edit can be awaiting owner ACK. While
    # that transaction is in flight, do not overwrite its pending calibration
    # with an older owner snapshot (the owner token is still the old token).
    if not getattr(store, '_dedicated_config_syncing', False):
        store.zoom_fov_mapping = deepcopy(state['zoom_fov'])
    store._refresh_pose_reference_and_sample()
    return identity


async def dedicated_pose_consumer_loop(store, proxy, rate_hz=50):
    period = 1.0 / rate_hz
    next_tick = time.monotonic()
    last_identity = None
    unavailable = False
    held = False
    guard = HandoffGuard()
    native_path = Path(os.getenv('KAIRIX_NATIVE_POSE_PATH', '/dev/shm/kairix-reallines-pose-v1'))
    native_reader = LatestPoseReader(native_path, stale_seconds=.04)

    def native_evidence():
        # The native writer belongs to the owner, not the Uvicorn process.
        # Three nonblocking attempts accommodate a concurrent 200-Hz commit.
        for attempt in range(3):
            try:
                if native_reader._map is None:
                    native_reader.open()
                return native_reader.read()
            except (NativePoseError, OSError, ValueError):
                # Failed opens must not retain an orphan file descriptor.
                if native_reader._map is None:
                    native_reader.close()
                if attempt == 2:
                    return None
        return None

    try:
        while True:
            try:
                value = proxy.latest()
            except (TrackingMmapError, OSError, ValueError, KeyError) as exc:
                now = time.monotonic()
                evidence = native_evidence()
                can_hold = (not unavailable and store.camera.get('valid') is True
                            and guard.can_hold(now, proxy._token, evidence, exc))
                # Preserve precise failure causes in debug logs and exported
                # pose snapshots. The previous version threw away the reason.
                reason = str(exc)[:160]
                store.debug.tracking('dedicated_handoff_read_error', reason=reason,
                                     native_confirmed=bool(can_hold),
                                     native_age_ms=evidence.get('age_ms') if evidence else None,
                                     native_rejection=guard.last_rejection)
                async with store.lock:
                    if can_hold:
                        # Do not advance tracking/pose history or invent counts.
                        # The last published VALID pose remains a bounded hold.
                        store.tracking['handoff'] = {
                            'status': 'HELD_NATIVE_CONFIRMED', 'reason': reason,
                            'hold_ms': round((now - guard.last_good_at) * 1000, 3),
                            'total_holds': guard.holds,
                        }
                        held = True
                    else:
                        guard.break_chain()
                        if not unavailable:
                            mark_unavailable(store)
                            store.pose_history.reset('dedicated tracking producer unavailable')
                            store._pose_reference_key = None
                            store._refresh_pose_reference_and_sample()
                            unavailable = True
                            last_identity = None
                            store.debug.tracking('dedicated_handoff_invalidated', reason=reason)
                        store.tracking['handoff'] = {
                            'status': 'INVALIDATED', 'reason': reason,
                            'total_holds': guard.holds,
                        }
                        held = False
            else:
                evidence = native_evidence()
                now = time.monotonic()
                async with store.lock:
                    if unavailable or held:
                        store.debug.tracking('dedicated_handoff_recovered',
                                             from_invalid=unavailable,
                                             from_hold=held,
                                             generation=value.get('generation'))
                    last_identity = adopt(store, value, last_identity)
                    unavailable = False
                    held = False
                    guard.confirm(now, proxy._token, value, evidence)
                    store.tracking['handoff'] = {
                        'status': 'OK', 'age_ms': round(value.get('age_ms', 0.0), 3),
                        'total_holds': guard.holds,
                    }
            # The publisher remains 50 Hz, independently of the 200-Hz owner.
            await publish_pose_once(store)
            next_tick += period
            if next_tick < time.monotonic() - period:
                next_tick = time.monotonic()
            await asyncio.sleep(max(0, next_tick - time.monotonic()))
    finally:
        native_reader.close()
