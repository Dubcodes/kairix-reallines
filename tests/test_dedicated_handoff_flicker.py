"""Integration check for rich mmap error -> browser-facing validity transition."""
import asyncio
import unittest
from unittest.mock import patch

from app.tracking_consumer import dedicated_pose_consumer_loop
from app.tracking_mmap import TrackingMmapError


class StopSequence(Exception):
    pass


class PoseHistory:
    def __init__(self): self.resets = []
    def reset(self, reason): self.resets.append(reason)


class Debug:
    def __init__(self): self.events = []
    def tracking(self, name, **fields): self.events.append((name, fields))


class FakeStore:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.debug = Debug()
        self.pose_history = PoseHistory()
        self._pose_reference_key = 'stable'
        self.camera = {'valid': False}
        self.tracking = {'valid': False, 'axes': {'pan': {'source': 'pico_uart'},
                                               'tilt': {'source': 'pico_uart'}}}
        self.zoom_fov_mapping = {}
        self.pose_sequence = 0
    def _refresh_pose_reference_and_sample(self): self.pose_sequence += 1


class Native:
    def __init__(self, *args, **kwargs): self._map = object(); self.closed = False
    def open(self): pass
    def read(self):
        return {'producer_id': 777, 'model_generation': 1, 'reference_generation': 1,
                'age_ms': 2, 'stale': False, 'tracking_valid': True,
                'integrity_trusted': True, 'producer_restart': False}
    def close(self): self.closed = True


class Proxy:
    _token = 'a'
    def __init__(self, sequence): self.sequence = iter(sequence)
    def latest(self):
        value = next(self.sequence)
        if isinstance(value, Exception): raise value
        return value


def good(gen=1):
    return {'producer_id': 50, 'generation': gen, 'config_token': 'a',
            'native_producer_id': 777, 'native_model_generation': 1, 'native_reference_generation': 1,
            'tracking': {'valid': True, 'available': True, 'integrity': 'TRUSTED',
                         'axes': {'pan': {'source': 'pico_uart', 'valid': True},
                                  'tilt': {'source': 'pico_uart', 'valid': True}}},
            'camera': {'valid': True, 'world_valid': False, 'pan': 2.0},
            'zoom_fov': {}, 'age_ms': 1.0}


class ConsumerFlickerTests(unittest.IsolatedAsyncioTestCase):
    async def check_sequence(self, sequence, native_reader=Native):
        store = FakeStore()
        seen=[]
        async def publish(st):
            seen.append((st.camera['valid'], st.tracking.get('handoff', {}).get('status')))
            if len(seen) >= len(sequence): raise StopSequence()
        with patch('app.tracking_consumer.LatestPoseReader', native_reader), \
             patch('app.tracking_consumer.publish_pose_once', publish):
            with self.assertRaises(StopSequence):
                await dedicated_pose_consumer_loop(store, Proxy(sequence), rate_hz=1000)
        return store, seen

    async def test_one_transient_failure_does_not_blank_graphics(self):
        store, seen = await self.check_sequence([
            good(1), TrackingMmapError('tracking producer stale or clock invalid'), good(2)])
        self.assertEqual([valid for valid, _ in seen], [True, True, True])
        self.assertEqual(seen[1][1], 'HELD_NATIVE_CONFIRMED')
        self.assertEqual(store.pose_history.resets, [])

    async def test_no_native_evidence_means_immediate_invalidation(self):
        class DeadNative(Native):
            def read(self): return {**super().read(), 'tracking_valid': False}
        store, seen = await self.check_sequence([
            good(1), TrackingMmapError('tracking producer stale or clock invalid'), good(2)], DeadNative)
        self.assertEqual([valid for valid, _ in seen], [True, False, True])
        self.assertEqual(len(store.pose_history.resets), 1)

    async def test_prior_native_read_failure_does_not_blank_when_failure_evidence_matches(self):
        class FirstReadFails(Native):
            calls = 0
            def read(self):
                type(self).calls += 1
                if type(self).calls <= 3:
                    raise OSError('concurrent native commit')
                return super().read()
        store, seen = await self.check_sequence([
            good(1), TrackingMmapError('tracking producer stale or clock invalid'), good(2)], FirstReadFails)
        self.assertEqual([valid for valid, _ in seen], [True, True, True])
        self.assertEqual(seen[1][1], 'HELD_NATIVE_CONFIRMED')
        self.assertEqual(store.pose_history.resets, [])

if __name__ == '__main__': unittest.main()
