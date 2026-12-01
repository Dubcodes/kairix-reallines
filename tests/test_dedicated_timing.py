"""V1.6E safety regressions: single publication clock and Zoom edit integrity."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.tracking_consumer import adopt, advance_deadline, dedicated_pose_consumer_loop


class FakeHistory:
    def __init__(self): self.resets=[]
    def reset(self, reason): self.resets.append(reason)


class FakeStore:
    def __init__(self):
        self.lock=asyncio.Lock()
        self.tracking={'valid':True,'axes':{}}
        self.camera={'valid':True,'world_valid':False}
        self.zoom_fov_mapping={'wide':{'relative_count':12},'tight':None}
        self.pose_history=FakeHistory()
        self._pose_reference_key=None
        self._dedicated_config_syncing=0
        self.sample_count=0
    def _refresh_pose_reference_and_sample(self): self.sample_count+=1


class Native:
    def __init__(self, *args, **kwargs): self._map=object()
    def open(self): pass
    def close(self): self._map=None
    def read(self):
        return {'producer_id':777,'model_generation':1,'reference_generation':1,
                'age_ms':2,'stale':False,'tracking_valid':True,
                'integrity_trusted':True,'producer_restart':False}


class AdoptTests(unittest.TestCase):
    def test_zoom_edit_not_overwritten_during_ack(self):
        store=FakeStore();store._dedicated_config_syncing=1
        state={'producer_id':22,'generation':1,'tracking':store.tracking,
               'camera':store.camera,'zoom_fov':{'wide':None,'tight':None}}
        adopt(store,state,None)
        self.assertEqual(store.zoom_fov_mapping['wide']['relative_count'],12)
        store._dedicated_config_syncing=0
        adopt(store,{**state,'generation':2},(22,1))
        self.assertIsNone(store.zoom_fov_mapping['wide'])

    def test_duplicate_owner_generation_is_not_new_pose(self):
        store=FakeStore()
        state={'producer_id':22,'generation':1,'tracking':store.tracking,
               'camera':store.camera,'zoom_fov':store.zoom_fov_mapping}
        identity=adopt(store,state,None)
        adopt(store,state,identity)
        self.assertEqual(store.sample_count,1)

    def test_fresh_reader_trees_transfer_ownership_without_recursive_copy(self):
        store=FakeStore()
        state={'producer_id':22,'generation':1,
               'tracking':{'valid':True,'axes':{'pan':{'raw_count':7}}},
               'camera':{'valid':True,'pan':12.0},
               'zoom_fov':{'wide':{'relative_count':20},'tight':None}}
        adopt(store,state,None)
        self.assertIs(store.tracking,state['tracking'])
        self.assertIs(store.camera,state['camera'])
        self.assertIs(store.zoom_fov_mapping,state['zoom_fov'])
        next_state={**state,'generation':2,
                    'tracking':{'valid':True,'axes':{'pan':{'raw_count':8}}},
                    'camera':{'valid':True,'pan':13.0},
                    'zoom_fov':{'wide':{'relative_count':21},'tight':None}}
        adopt(store,next_state,(22,1))
        self.assertEqual(state['tracking']['axes']['pan']['raw_count'],7)


class PublicationTests(unittest.IsolatedAsyncioTestCase):
    def test_missed_ticks_resume_on_future_boundary_without_backlog(self):
        deadline, skipped = advance_deadline(10.020, .020, 10.095)
        self.assertAlmostEqual(deadline, 10.115)
        self.assertEqual(skipped, 3)
        deadline, skipped = advance_deadline(deadline, .020, 10.116)
        self.assertAlmostEqual(deadline, 10.135)
        self.assertEqual(skipped, 0)

    async def test_one_publish_per_consumer_cycle(self):
        store=FakeStore()
        state={'producer_id':44,'generation':1,'tracking':store.tracking,
               'camera':store.camera,'zoom_fov':store.zoom_fov_mapping,
               'native_producer_id':777,'native_model_generation':1,
               'native_reference_generation':1}
        class Proxy:
            _token='current-config'
            reads=0
            def latest(self):
                self.reads+=1
                return {**state,'generation':self.reads}
        proxy=Proxy(); published=[]
        async def publish(s):
            published.append(s.sample_count)
            if len(published)>=3:
                raise asyncio.CancelledError
        with patch('app.tracking_consumer.LatestPoseReader',Native), \
             patch('app.tracking_consumer.publish_pose_once',publish):
            with self.assertRaises(asyncio.CancelledError):
                await dedicated_pose_consumer_loop(store,proxy,rate_hz=1000)
        self.assertEqual(proxy.reads,3)
        self.assertEqual(published,[1,2,3])


if __name__=='__main__':unittest.main()
