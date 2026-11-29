import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.tracking_mmap import TrackingMmapError, TrackingReader, TrackingWriter, HEADER, HEADER_BYTES, ENTRY, SLOT_BYTES, SLOTS
from app.tracking_consumer import adopt, mark_unavailable
from app.tracking_owner import OwnerLifecycleError, TrackingOwner, serve_until_fatal


class TrackingMmapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'tracking.bin'
        self.now = [100.0]
        self.writer = TrackingWriter(self.path, clock=lambda: self.now[0])
        self.writer.open()
        self.reader = TrackingReader(self.path, clock=lambda: self.now[0])

    def tearDown(self):
        self.reader.close()
        self.writer.close()
        self.temp.cleanup()

    def test_coherent_latest_generation_and_pose(self):
        self.writer.write({'camera': {'pan': 1.5}, 'config_token': 'a'})
        self.assertEqual(self.reader.read()['camera']['pan'], 1.5)
        self.writer.write({'camera': {'pan': 3.5}, 'config_token': 'a'})
        self.assertEqual(self.reader.read()['generation'], 2)
        self.assertEqual(self.reader.read()['camera']['pan'], 3.5)

    def test_producer_stale_is_rejected(self):
        self.writer.write({'camera': {'pan': 1.5}})
        self.now[0] += .11
        with self.assertRaisesRegex(TrackingMmapError, 'stale'):
            self.reader.read()

    def test_corruption_is_rejected(self):
        self.writer.write({'camera': {'pan': 1.5}})
        offset = HEADER_BYTES + SLOT_BYTES
        self.writer.mm[offset + ENTRY.size + 2] = 0x55
        with self.assertRaises(TrackingMmapError):
            self.reader.read()

    def test_producer_restart_is_explicit(self):
        self.writer.write({'camera': {'pan': 1.5}})
        original = self.reader.read()['producer_id']
        self.writer.close()
        new_writer = TrackingWriter(self.path, clock=lambda: self.now[0])
        try:
            new_writer.open()
            new_writer.write({'camera': {'pan': 4.5}})
            self.assertNotEqual(self.reader.read()['producer_id'], original)
        finally:
            new_writer.close()

    def test_writer_path_integrity_accepts_healthy_mapping(self):
        self.writer.write({'camera': {'pan': 1.5}})
        self.writer.verify_path_integrity()

    def test_writer_path_integrity_rejects_changed_producer_identity(self):
        self.writer.write({'camera': {'pan': 1.5}})
        HEADER.pack_into(
            self.writer.mm, 0, HEADER.unpack_from(self.writer.mm, 0)[0],
            HEADER.unpack_from(self.writer.mm, 0)[1], 0,
            self.writer.producer_id ^ 1, self.writer.generation,
        )
        with self.assertRaisesRegex(TrackingMmapError, 'producer identity incompatible'):
            self.writer.verify_path_integrity()

    def test_owner_path_check_is_bounded_outside_tracking_tick(self):
        owner = TrackingOwner.__new__(TrackingOwner)
        owner.tracking_writer = Mock()
        owner.native_writer = Mock()
        owner._rich_path_check_interval = 1.0
        owner._next_rich_path_check = 0.0

        owner._verify_paths_if_due(10.0)
        owner._verify_paths_if_due(10.5)
        owner._verify_paths_if_due(11.0)

        self.assertEqual(owner.tracking_writer.verify_path_integrity.call_count, 2)
        self.assertEqual(owner.native_writer.verify_path_integrity.call_count, 2)

    def test_owner_path_failure_stops_rich_publication_and_configuration(self):
        owner = TrackingOwner.__new__(TrackingOwner)
        owner._rich_cv = threading.Condition()
        owner._rich_pending = {'camera': {'pan': 1.5}}
        owner._stop = threading.Event()
        owner._lock = threading.RLock()
        owner._cached_status = {'connected': True}
        owner._next_rich_path_check = 0.0
        owner._rich_path_check_interval = 1.0
        owner._fatal_error = threading.Event()
        owner._fatal_reason = None
        owner._last_error = None
        owner.configured = True
        owner.manager = Mock()
        owner.native_writer = Mock()
        owner.tracking_writer = Mock()
        owner.tracking_writer.verify_path_integrity.side_effect = TrackingMmapError(
            'tracking mmap pathname missing'
        )

        owner._rich_loop()

        self.assertFalse(owner.configured)
        self.assertIn('tracking mmap pathname missing', owner._last_error)
        self.assertTrue(owner._fatal_error.is_set())
        owner.tracking_writer.write.assert_not_called()

    def test_fatal_writer_failure_exits_ipc_service_for_systemd_restart(self):
        owner = Mock()
        owner._fatal_error = threading.Event()
        owner._fatal_reason = 'tracking mmap pathname missing'
        server = Mock()
        server.handle_request.side_effect = owner._fatal_error.set

        with self.assertRaisesRegex(OwnerLifecycleError, 'pathname missing'):
            serve_until_fatal(server, owner)
        self.assertEqual(server.timeout, 0.1)
        server.handle_request.assert_called_once_with()

    def test_unavailable_does_not_keep_valid_camera(self):
        store = Mock()
        store.tracking = {'valid': True, 'available': True, 'integrity': 'TRUSTED',
                          'axes': {'pan': {'source': 'pico_uart', 'valid': True, 'reference_id': 'keep'}}}
        store.camera = {'valid': True, 'world_valid': True}
        mark_unavailable(store)
        self.assertFalse(store.camera['valid'])
        self.assertFalse(store.tracking['axes']['pan']['valid'])
        self.assertEqual(store.tracking['axes']['pan']['reference_id'], 'keep')

    def test_producer_id_change_resets_history(self):
        store = Mock()
        store.tracking = {}
        store.camera = {}
        store.zoom_fov_mapping = {}
        value = {'producer_id': 2, 'generation': 1, 'tracking': {'valid': True},
                 'camera': {'pan': 1.5}, 'zoom_fov': {}}
        self.assertEqual(adopt(store, value, (1, 99)), (2, 1))
        store.pose_history.reset.assert_called_once()
        store._refresh_pose_reference_and_sample.assert_called_once()


@unittest.skipUnless(os.name == 'posix', 'open mmap unlink semantics are POSIX-specific')
class TrackingMmapPathLossTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'tracking.bin'
        self.now = [100.0]
        self.writer = TrackingWriter(self.path, clock=lambda: self.now[0])
        self.writer.open()

    def tearDown(self):
        self.writer.close()
        self.temp.cleanup()

    def test_unlinked_writer_keeps_updating_but_new_reader_cannot_open(self):
        self.writer.write({'camera': {'pan': 1.5}})
        attached_reader = TrackingReader(self.path, clock=lambda: self.now[0])
        self.assertEqual(attached_reader.read()['camera']['pan'], 1.5)

        self.path.unlink()
        self.writer.write({'camera': {'pan': 3.5}})
        self.assertEqual(attached_reader.read()['camera']['pan'], 3.5)
        with self.assertRaisesRegex(TrackingMmapError, 'missing or incompatible'):
            TrackingReader(self.path, clock=lambda: self.now[0]).read()
        with self.assertRaisesRegex(TrackingMmapError, 'pathname missing'):
            self.writer.verify_path_integrity()
        attached_reader.close()

    def test_replacement_inode_is_rejected_without_publishing_to_it(self):
        self.writer.write({'source': 'original'})
        original_producer = self.writer.producer_id
        self.path.unlink()
        replacement = TrackingWriter(self.path, clock=lambda: self.now[0])
        replacement.open()
        replacement_reader = TrackingReader(self.path, clock=lambda: self.now[0])
        try:
            replacement.write({'source': 'replacement'})
            replacement_snapshot = replacement_reader.read()
            self.assertNotEqual(replacement_snapshot['producer_id'], original_producer)

            self.writer.write({'source': 'orphaned-original'})
            self.assertEqual(replacement_reader.read()['source'], 'replacement')
            with self.assertRaisesRegex(TrackingMmapError, 'pathname replaced'):
                self.writer.verify_path_integrity()
            restarted = TrackingWriter(self.path, clock=lambda: self.now[0])
            with self.assertRaisesRegex(TrackingMmapError, 'live writer'):
                restarted.open()
        finally:
            replacement_reader.close()
            replacement.close()

if __name__ == '__main__':
    unittest.main()
