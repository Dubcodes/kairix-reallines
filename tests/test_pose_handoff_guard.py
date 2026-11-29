import unittest
from app.pose_handoff_guard import HandoffGuard


def native(*, generation=12, producer=3, model=4, reference=5, age=3, valid=True):
    return {'producer_id': producer, 'generation': generation, 'model_generation': model,
            'reference_generation': reference, 'age_ms': age, 'tracking_valid': valid,
            'integrity_trusted': True, 'producer_restart': False, 'stale': False}


class GuardTests(unittest.TestCase):
    def test_one_or_two_missing_rich_frames_can_be_held_with_native_truth(self):
        g=HandoffGuard()
        g.confirm(1, 'a', {'tracking':{'valid':True},'camera':{'valid':True},'native_producer_id':3,'native_model_generation':4,'native_reference_generation':5},native())
        self.assertTrue(g.can_hold(1.02,'a',native(generation=15),'tracking producer stale or clock invalid'))
        self.assertTrue(g.can_hold(1.04,'a',native(generation=19),'tracking mmap missing or incompatible'))
        self.assertFalse(g.can_hold(1.08,'a',native(generation=25),'tracking producer stale or clock invalid'))

    def test_producer_restart_reference_change_and_failed_native_are_not_hidden(self):
        g=HandoffGuard()
        g.confirm(10,'a',{'tracking':{'valid':True},'camera':{'valid':True},'native_producer_id':3,'native_model_generation':4,'native_reference_generation':5},native())
        for new_pose in (native(producer=99),native(reference=99),native(model=99),
                         native(age=40),native(valid=False)):
            self.assertFalse(g.can_hold(10.02,'a',new_pose,'read failed'))
        self.assertFalse(g.can_hold(10.02,'b',native(),'read failed'))
        self.assertFalse(g.can_hold(10.02,'a',native(),'dedicated tracking configuration mismatch'))

    def test_native_and_rich_identity_must_match_exactly(self):
        g=HandoffGuard()
        rich={'tracking':{'valid':True},'camera':{'valid':True},
              'native_producer_id':3,'native_model_generation':4,
              'native_reference_generation':99}
        g.confirm(1.0,'a',rich,native())
        self.assertFalse(g.can_hold(1.01,'a',native(),'rich read error'))

    def test_unvalidated_rich_pose_cannot_seed_hold(self):
        g=HandoffGuard()
        g.confirm(2,'a',{'tracking':{'valid':False},'camera':{'valid':True}},native())
        self.assertFalse(g.can_hold(2.01,'a',native(),'read failed'))

    def test_transient_native_read_during_rich_success_does_not_prevent_later_proof(self):
        g=HandoffGuard()
        g.confirm(2,'a',{'tracking':{'valid':True},'camera':{'valid':True},'native_producer_id':3,'native_model_generation':4,'native_reference_generation':5},None)
        self.assertTrue(g.can_hold(2.01,'a',native(),'tracking producer stale or clock invalid'))

    def test_break_chain_prevents_hold(self):
        g=HandoffGuard()
        g.confirm(2,'a',{'tracking':{'valid':True},'camera':{'valid':True},'native_producer_id':3,'native_model_generation':4,'native_reference_generation':5},native())
        g.break_chain()
        self.assertFalse(g.can_hold(2.01,'a',native(),'read failed'))

if __name__=='__main__': unittest.main()
