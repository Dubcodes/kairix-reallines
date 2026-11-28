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
        identity = self.native_identity_of(native_pose)
        # Native generations are captured in the same owner 200-Hz tick as
        # the rich snapshot. This prevents seeding a hold with a new native
        # reference while the old rich-state snapshot is still in flight.
        try:
            embedded_identity = (int(rich_state['native_producer_id']),
                                 int(rich_state['native_model_generation']),
                                 int(rich_state['native_reference_generation']))
        except (KeyError, TypeError, ValueError, OverflowError):
            return
        if identity is None or identity != embedded_identity:
            return
        self.last_good_at = now
        self.expected_config_token = config_token
        self.native_identity = identity

    def can_hold(self, now, config_token, native_pose, error):
        # An acknowledged configuration transition must never be bridged.
        if 'configuration mismatch' in str(error).lower():
            return False
        if self.last_good_at is None or config_token != self.expected_config_token:
            return False
        if not 0 <= now - self.last_good_at <= MAX_HOLD_SECONDS:
            return False
        if self.native_identity_of(native_pose) != self.native_identity:
            return False
        self.holds += 1
        return True

    def break_chain(self):
        self.last_good_at = None
        self.native_identity = None
        self.expected_config_token = None
        self.failures += 1
