"""Read committed trajectory rows and replay at the capture rate."""
from contextlib import nullcontext
import importlib.util
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from dozo.simulation.grasp_settings import archive_grasp_settings, load_grasp_settings


@unittest.skipUnless(importlib.util.find_spec("mujoco.studio") if importlib.util.find_spec("mujoco") else False,
                     "MuJoCo Studio is optional")
class StudioTrajectoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        repo = Path(__file__).resolve().parents[1]
        with patch.object(sys, "path", [str(repo / "simulation/mujoco"), str(repo / "web"), *sys.path]):
            import studio
        cls.studio = studio

    def test_partial_tail_and_random_access(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "trajectory.jsonl"
            path.write_bytes(b"".join(b'{"t":%d}\n' % index for index in range(260)) + b'{"t":')
            track = self.studio.Trajectory(path)
            try:
                track.refresh()
                self.assertEqual(track.count, 260)
                with path.open("ab") as output:
                    output.write(b"260}\n")
                track.refresh()
                self.assertEqual(track.count, 261)
                for index in [260, 130, 131, 0, 259]:
                    self.assertEqual(track.row(index), {"t": index})
                self.assertFalse(track.refresh())
                self.assertEqual(track.next_index, 260)
                new = path.with_suffix(".new")
                new.write_bytes(b'{"t":701}\n')
                new.replace(path)
                self.assertTrue(track.refresh())
                self.assertEqual(track.count, 1)
                self.assertEqual(track.row(0), {"t": 701})
                path.write_bytes(b'{"t":2}\n')
                self.assertTrue(track.refresh())
                self.assertEqual(track.row(0), {"t": 2})
            finally:
                track.close()

    def test_rate_follows_a_replaced_recording_and_survives_a_damaged_protocol(self):
        with TemporaryDirectory() as folder:
            path, protocol = Path(folder) / "trajectory.jsonl", Path(folder) / "grasp-config.json"
            path.write_bytes(b'{"t":0}\n' * 3)
            protocol.write_text(json.dumps({"mujoco": {"render_fps": 10}}))
            track = self.studio.Trajectory(path)
            try:
                track.refresh()
                self.assertEqual(track.fps, 10)
                protocol.write_text(json.dumps({"mujoco": {"render_fps": 25}}))
                replacement = path.with_suffix(".new")
                replacement.write_bytes(b'{"t":1}\n')
                os.replace(replacement, path)
                self.assertTrue(track.refresh())
                self.assertEqual((track.fps, track.count), (25, 1))
            finally:
                track.close()
            for damaged in ("", "[]", "{", '{"mujoco": null}', '{"mujoco": {}}', *(
                    json.dumps({"mujoco": {"render_fps": fps}}) for fps in (0, -5, 12.5, True, "25", None))):
                protocol.write_text(damaged)
                with self.subTest(protocol=damaged):
                    self.assertEqual(self.studio.replay_fps(path), 20)

    def test_live_tail_then_loop_at_archived_rate(self):
        studio = self.studio
        with TemporaryDirectory() as folder:
            root = Path(folder)
            status = root / "mujoco-status.json"
            for name, fps in (("slow", 10), ("fast", 25), ("legacy", 20)):
                run = root / "runs" / name
                run.mkdir(parents=True)
                if name != "legacy":
                    settings = load_grasp_settings()
                    settings["mujoco"]["render_fps"] = fps
                    archive_grasp_settings(run, settings)
                (run / "scene.xml").write_text("<mujoco/>")
                (run / "trajectory.jsonl").write_text("".join(
                    json.dumps({"qpos": [], "t": i / fps}) + "\n" for i in range(30)))

            # Follow the newest frame live, then replay from zero and wrap after 30 frames.
            ticks = iter([(10, "slow", "running"), (11, "slow", "complete"),
                          (12, "slow", "complete"), (14.25, "slow", "complete"),
                          (15, "fast", "complete"), (16, "fast", "complete"),
                          (17, "legacy", "complete"), (18, "legacy", "complete")])
            clock, viewer = Mock(), Mock()
            seen = []

            def running():
                tick = next(ticks, None)
                if tick is None:
                    return False
                now, run_id, state = tick
                clock.monotonic.return_value = now
                status.write_text(json.dumps({"run": run_id, "state": state}))
                return True

            viewer.is_running.side_effect = running
            viewer.sync.side_effect = lambda: seen.append(viewer.set_model.call_args.kwargs["data"].time)
            with patch.dict(os.environ), patch.multiple(
                studio, time=clock, ROOT=root, STATUS=status, audience=1,
                site=lambda: {"network": {"studio_port": 8769}},
                read_policy=lambda _: {"values": {"studio_idle_s": 60}},
            ), patch.object(studio.launch_web, "launch", return_value=nullcontext(viewer)):
                os.environ.pop("CREDENTIALS_DIRECTORY", None)
                studio.main()
            self.assertEqual(seen, [2.9, 0.0, 1.0, 0.2, 0.0, 1.0, 0.0, 1.0])
