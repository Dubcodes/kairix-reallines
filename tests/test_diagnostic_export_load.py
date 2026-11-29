import asyncio
import json
import time
import unittest
from collections import deque

from app.stability import TrackingStabilityRecorder


class DiagnosticExportLoadTests(unittest.IsolatedAsyncioTestCase):
    async def test_large_export_preserves_rows_while_event_loop_keeps_ticking(self):
        recorder = TrackingStabilityRecorder(clock=lambda: 1000.0)
        event = {
            'stage': 'publication', 'mono': 999.0, 'utc_s': 1.0,
            'render_pose': {'pan': 12.3, 'tilt': -4.5, 'fov': 56.0, 'valid': True},
            'tracking': {'valid': True, 'integrity': 'TRUSTED'},
        }
        recorder._recent = deque(
            ({**event, 'publication_sequence': index, 'mono': 999.0 + index / 100000.0}
             for index in range(5000)), maxlen=31000,
        )
        intervals = []
        finished = False
        previous = time.perf_counter()

        async def ticker():
            nonlocal previous
            while not finished:
                await asyncio.sleep(.02)
                current = time.perf_counter()
                intervals.append((current - previous) * 1000)
                previous = current

        task = asyncio.create_task(ticker())
        payload = await asyncio.to_thread(recorder.export_jsonl, 'recent')
        finished = True
        await task

        rows = [json.loads(row) for row in payload.splitlines()]
        self.assertEqual(len([row for row in rows if row['stage'] == 'publication']), 5000)
        self.assertGreaterEqual(len(intervals), 3)
        self.assertLess(max(intervals), 150.0)


if __name__ == '__main__':
    unittest.main()
