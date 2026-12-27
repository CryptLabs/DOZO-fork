"""The monitor loop with synthetic clouds and without a camera or an arm."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "jetson/src"), str(ROOT / "web")]
import workbench_monitor  # noqa: E402
from scene_geometry import VERTEX  # noqa: E402

WHITE, WOOD = (210, 210, 205), (150, 110, 70)


class Passes:
    """Stop event that runs one prepared step before every pass and keeps the scene that the pass published."""

    def __init__(self, folder, steps):
        self.folder, self.steps, self.scenes = folder, list(steps), []

    def is_set(self):
        if not self.steps:
            return True
        self.steps.pop(0)()
        return False

    def wait(self, _):
        self.scenes.append(json.loads((self.folder / "monitor-status.json").read_text())["scene"])


class TableRefitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "captures"
        self.folder.mkdir()
        self.request = self.root / "refit.request"
        self.rng = np.random.default_rng(3)

    def cloud(self, color, count=3000):
        table = np.zeros(count, dtype=VERTEX)
        table["x"], table["y"] = self.rng.uniform(-.4, .4, count), self.rng.uniform(-.3, .3, count)
        table["z"] = .9 + self.rng.normal(0, .001, count)
        table["red"], table["green"], table["blue"] = color
        staged = self.folder / "staged"
        staged.write_bytes(b"ply\nformat binary_little_endian 1.0\nelement vertex %d\nend_header\n" % count + table.tobytes())
        # The monitor reads a cloud with a new time. Two clouds within one tick of the file system clock share their time.
        os.utime(staged, ns=(time.time_ns(),) * 2)
        staged.replace(self.folder / "cloud.ply")

    def run_monitor(self, *steps):
        stop = Passes(self.folder, steps)
        with patch.multiple(workbench_monitor, ROOT=self.root, CAPTURE=self.folder, PORTS={}, STOP=stop,
                            snapshot=lambda: {}, MetricHistory=Mock(return_value=Mock(sample=lambda *_: {})),
                            SystemStats=Mock(), Path=lambda _: self.request):
            workbench_monitor.main()
        return stop.scenes

    def test_a_refit_without_a_table_keeps_the_live_cloud_and_the_previous_frame(self):
        def ask(color, count=3000):
            self.request.touch()
            self.cloud(color, count)
        first, plain, failed, later, returned, fitted = self.run_monitor(
            lambda: self.cloud(WHITE), lambda: self.cloud(WOOD), lambda: ask(WOOD, 2500), lambda: self.cloud(WOOD, 2000),
            lambda: self.cloud(WHITE), lambda: ask(WHITE))
        self.assertEqual([s["cloud_status"] for s in (first, plain, failed, later, returned, fitted)], ["Live"] * 6)
        self.assertIsNone(plain["refit_error"])
        self.assertIsInstance(failed["refit_error"]["message"], str)
        self.assertGreaterEqual(failed["refit_error"]["at"], first["fitted_at"])
        self.assertEqual((failed["points"], later["points"]), (2500, 2000))
        # The failed request is closed. A table that comes into view later must not move the world frame.
        for scene in (failed, later, returned):
            self.assertEqual((scene["fitted_at"], scene["T_world_color_optical"]), (first["fitted_at"], first["T_world_color_optical"]))
        self.assertGreater(fitted["fitted_at"], first["fitted_at"])
        self.assertIsNone(fitted["refit_error"])
        self.assertFalse(self.request.exists())

    def test_the_first_fit_waits_for_a_table(self):
        waiting, fitted = self.run_monitor(lambda: self.cloud(WOOD), lambda: self.cloud(WHITE))
        self.assertEqual((waiting["cloud_status"], waiting["T_world_color_optical"]), ("Unavailable", None))
        self.assertEqual(fitted["cloud_status"], "Live")
        self.assertIsNotNone(fitted["T_world_color_optical"])


if __name__ == "__main__":
    unittest.main()
