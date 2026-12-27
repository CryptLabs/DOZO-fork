"""Check the first authored-scene observation against the final settling step."""

import importlib.util
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


@unittest.skipUnless(importlib.util.find_spec("mujoco"), "Requires the native MuJoCo runtime")
class MuJoCoResetStateTests(unittest.TestCase):
    def test_first_observation_includes_contact_on_last_settling_step(self):
        import mujoco

        native = Path(__file__).resolve().parents[1] / "simulation/mujoco"
        with patch.object(sys, "path", [str(native), *sys.path]), patch.dict(os.environ):
            from authored_scene import Backend

        # The bottom of this box crosses the floor between steps 150 and 151.
        plan = {
            "robot_id": None,
            "settings": {
                "physics_hz": 500, "settle_steps": 151, "dynamic_box_density_kg_m3": 500,
                "image_size_px": [64, 64], "camera_direction": [1, 1, 1],
                "camera_fovy_deg": 45, "min_view_radius_m": 0.3,
            },
            "scene": {
                "assets": {"cube": {"kind": "box", "size_m": [0.1] * 3, "color": "#ffff00"}},
                "objects": [{"id": "box", "asset_id": "cube", "scale": [1] * 3,
                             "rotation_deg": [0] * 3, "position_m": [0, 0, 0.45]}],
            },
        }
        # Keep real native integration and collision detection without requiring a GL context.
        with TemporaryDirectory() as folder, patch.object(mujoco, "Renderer"):
            backend = Backend(Path(folder), plan)
            backend.reset(None)
            initial = backend.state()
            self.assertAlmostEqual(backend.data.time, 151 / 500)
            self.assertGreater(initial["contacts"], 0)
            self.assertAlmostEqual(initial["body_centers_m"]["box"][2], backend.data.qpos[2] + 0.05)
