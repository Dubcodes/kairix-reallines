import math
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from app.state import StateStore


class SilentDebug:
    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


class DevelopmentOverridesTests(unittest.IsolatedAsyncioTestCase):
    def store(self, directory):
        return StateStore(Path(directory), SilentDebug())

    async def test_defaults_off_and_session_only(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.store(directory)
            self.assertFalse(store.snapshot()["engineering"]["development_overrides"]["enabled"])
            await store.update_development_overrides({
                "enabled": True,
                "allow_provisional_gfx": True,
                "use_fixed_pose": True,
                "manual_fov_enabled": True,
                "fixed_pose": {"x": 2, "y": 12, "z": 2.1, "pan": 4, "tilt": -3, "roll": 0, "fov": 48},
            })
            self.assertTrue(store.development_overrides["enabled"])
            self.assertTrue(store.engineering["allow_provisional_gfx"])
            restarted = self.store(directory)
            self.assertFalse(restarted.development_overrides["enabled"])
            self.assertFalse(restarted.development_overrides["use_fixed_pose"])

    async def test_presentation_overrides_preserve_tracking_calibration_and_references(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.store(directory)
            before = {
                "profile": deepcopy(store.profile),
                "world": deepcopy(store.world_calibration),
                "references": {
                    axis: {key: deepcopy(runtime.get(key)) for key in
                           ("referenced", "reference_id", "reference_count", "reference_angle")}
                    for axis, runtime in store.tracking["axes"].items()
                },
                "zoom": deepcopy(store.zoom_fov_mapping),
            }
            await store.update_development_overrides({
                "enabled": True, "use_fixed_pose": True, "manual_fov_enabled": True,
                "fixed_pose": {"pan": 25, "tilt": -12, "fov": 35},
            })
            self.assertEqual(store.profile, before["profile"])
            self.assertEqual(store.world_calibration, before["world"])
            references = {
                axis: {key: deepcopy(runtime.get(key)) for key in
                       ("referenced", "reference_id", "reference_count", "reference_angle")}
                for axis, runtime in store.tracking["axes"].items()
            }
            self.assertEqual(references, before["references"])
            self.assertEqual(store.zoom_fov_mapping, before["zoom"])

    async def test_reset_restores_normal_restrictions(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.store(directory)
            await store.update_development_overrides({
                "enabled": True, "allow_provisional_gfx": True,
                "use_fixed_pose": True, "manual_fov_enabled": True,
            })
            result = await store.update_development_overrides({}, reset=True)
            self.assertFalse(result["enabled"])
            self.assertFalse(result["use_fixed_pose"])
            self.assertFalse(result["manual_fov_enabled"])
            self.assertFalse(store.engineering["allow_provisional_gfx"])

    async def test_non_finite_and_out_of_range_pose_is_rejected_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            store = self.store(directory)
            original = deepcopy(store.development_overrides)
            for values in ({"fixed_pose": {"x": math.nan}}, {"fixed_pose": {"fov": 180}},
                           {"fixed_pose": {"tilt": -181}}, {"fixed_pose": {"unknown": 1}}):
                with self.subTest(values=values), self.assertRaises(ValueError):
                    await store.update_development_overrides(values)
                self.assertEqual(store.development_overrides, original)


if __name__ == "__main__":
    unittest.main()
