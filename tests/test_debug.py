import json
import tempfile
import unittest
from pathlib import Path

from app.debug import DebugRecorder


class DebugRecorderCase(unittest.TestCase):
    def test_routine_events_are_ram_first_and_flush_on_request(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = DebugRecorder(Path(directory), flush_interval=60)
            try:
                recorder.app("routine", value=1)
                path = recorder.session_dir / "application.jsonl"
                self.assertFalse(path.exists())
                self.assertEqual(recorder.status()["pending_events"], 1)
                self.assertTrue(recorder.status()["sudden_power_loss_may_lose_pending"])
                recorder.flush()
                self.assertEqual(json.loads(path.read_text())["event"], "routine")
                self.assertEqual(recorder.status()["pending_events"], 0)
            finally:
                recorder.close()

    def test_errors_are_preserved_immediately(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = DebugRecorder(Path(directory), flush_interval=60)
            try:
                recorder.error("important", detail="failure")
                row = json.loads((recorder.session_dir / "errors.jsonl").read_text())
                self.assertEqual(row["event"], "important")
                self.assertEqual(row["payload"]["detail"], "failure")
            finally:
                recorder.close()

    def test_queue_is_bounded_and_reports_dropped_routine_events(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = DebugRecorder(Path(directory), queue_capacity=64, flush_interval=60)
            try:
                for value in range(70):
                    recorder.tracking("sample", value=value)
                status = recorder.status()
                self.assertEqual(status["pending_events"], 64)
                self.assertEqual(status["dropped_events"], 6)
                recorder.flush()
                rows = (recorder.session_dir / "tracking.jsonl").read_text().splitlines()
                self.assertEqual(len(rows), 64)
                self.assertEqual(json.loads(rows[0])["payload"]["value"], 6)
            finally:
                recorder.close()

    def test_old_debug_sessions_are_bounded_without_deleting_current_session(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "debug"
            root.mkdir()
            operator_data = Path(directory) / "profiles" / "camera.json"
            operator_data.parent.mkdir()
            operator_data.write_text("operator data", encoding="utf-8")
            for number in range(5):
                (root / f"20000101-00000{number}").mkdir()
            recorder = DebugRecorder(Path(directory), session_retention=3, flush_interval=60)
            try:
                sessions = sorted(path for path in root.iterdir() if path.is_dir())
                self.assertEqual(len(sessions), 3)
                self.assertTrue(recorder.session_dir.exists())
                self.assertFalse((root / "20000101-000000").exists())
                self.assertEqual(operator_data.read_text(encoding="utf-8"), "operator data")
            finally:
                recorder.close()

    def test_diagnostic_zip_retention_is_bounded_and_keeps_newest_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder = DebugRecorder(Path(directory), bundle_retention=2, flush_interval=60)
            try:
                bundles = [recorder.create_bundle([]) for _ in range(3)]
                retained = sorted(Path(directory).glob("Kairix-RealLines-Diagnostics-*.zip"))
                self.assertEqual(len(retained), 2)
                self.assertFalse(bundles[0].exists())
                self.assertTrue(bundles[-1].exists())
            finally:
                recorder.close()


if __name__ == "__main__":
    unittest.main()
