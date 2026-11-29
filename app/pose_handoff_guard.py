"""Pure safety rule for temporary dedicated rich-snapshot interruptions.

This is NOT camera smoothing and does not manufacture encoder observations.
A short hold is allowed only when the independent 200-Hz native ring
confirms a fresh valid pose from exactly the same producer/model/references.
"""
from __future__ import annotations

MAX_HOLD_SECONDS = 0.075   # <=4 missing 50-Hz publications; never an unlimited latch
MAX_NATIVE_AGE_MS = 30.0


class HandoffGuard:
    def __init__(self):
        self.last_good_at = None
        self.expected_config_token = None
        self.native_identity = None
        self.holds = 0
        self.failures = 0
        self.last_rejection = None

    @staticmethod
    def native_identity_of(pose):
        if not isinstance(pose, dict):
            return None
        if pose.get('producer_restart') or pose.get('stale') or not pose.get('tracking_valid') or not pose.get('integrity_trusted'):
            return None
        try:
            age = float(pose['age_ms'])
            if not 0 <= age <= MAX_NATIVE_AGE_MS:
                return None
            return (int(pose['producer_id']), int(pose['model_generation']),
                    int(pose['reference_generation']))
        except (KeyError, TypeError, ValueError, OverflowError):
            return None

    def confirm(self, now, config_token, rich_state, native_pose):
        self.last_good_at = None
        self.native_identity = None
        self.expected_config_token = None
        if not rich_state.get('tracking', {}).get('valid') or not rich_state.get('camera', {}).get('valid'):
            return
        # Native generations are captured in the same owner 200-Hz tick as
        # the rich snapshot. Store that identity now; independent native proof
        # is required at failure time. Requiring a second native-ring read here
        # made a harmless concurrent commit capable of leaving the guard
        # unseeded and causing a false one-frame invalidation later.
        try:
            embedded_identity = (int(rich_state['native_producer_id']),
                                 int(rich_state['native_model_generation']),
                                 int(rich_state['native_reference_generation']))
        except (KeyError, TypeError, ValueError, OverflowError):
            return
        self.last_good_at = now
        self.expected_config_token = config_token
        self.native_identity = embedded_identity
        self.last_rejection = None

    def can_hold(self, now, config_token, native_pose, error):
        # An acknowledged configuration transition must never be bridged.
        if 'configuration mismatch' in str(error).lower():
            self.last_rejection = 'configuration mismatch'
            return False
        if self.last_good_at is None:
            self.last_rejection = 'no validated rich identity'
            return False
        if config_token != self.expected_config_token:
            self.last_rejection = 'configuration token changed'
            return False
        if not 0 <= now - self.last_good_at <= MAX_HOLD_SECONDS:
            self.last_rejection = '75 ms hold window expired'
            return False
        if self.native_identity_of(native_pose) != self.native_identity:
            self.last_rejection = 'native producer/model/reference evidence mismatch'
            return False
        self.holds += 1
        self.last_rejection = None
        return True

    def break_chain(self):
        self.last_good_at = None
        self.native_identity = None
        self.expected_config_token = None
        self.failures += 1
