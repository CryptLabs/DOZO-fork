"""Scientific parity checks for the frozen yellow-cube grasp protocol."""
from copy import deepcopy
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from dozo.simulation.grasp_settings import (
    CONFIG_PATH, archive_grasp_settings, grasp_revision, load_grasp_settings, passed_grasp, simulator_revision,
    publish_replay, replay_command, validate_grasp_settings,
)
from dozo.robot_learning.evaluation.archive import experiment_record, summarize_records

BASE = Path(__file__).resolve().parents[1]


class GraspSettingsTest(unittest.TestCase):
    def setUp(self):
        self.settings = load_grasp_settings(CONFIG_PATH)

    def test_installed_grasp_settings_and_container_guard_load_without_renderers(self):
        from scripts.stage_modules import stage
        with TemporaryDirectory() as folder:
            root = Path(folder)
            stage(BASE, root)
            env = {**os.environ, "PYTHONPATH": str(root / "runtime"), "PATH": os.defpath,
                   "DOZO_ROOT": str(root), "DOZO_SIM_RUN_ID": "web-isaac-grasp-123456abcdef"}
            code = """
import sys
from pathlib import Path
from dozo.simulation import grasp_settings
from dozo.scenes import web_container_guard
for module in (grasp_settings, web_container_guard):
    assert Path(module.__file__).resolve().is_relative_to(Path.cwd() / "runtime")
assert grasp_settings.load_grasp_settings(grasp_settings.CONFIG_PATH)["schema_version"] == 1
assert not {"numpy", "scipy", "PIL", "mujoco", "isaacsim", "torch"}.intersection(sys.modules)
"""
            subprocess.run([sys.executable, "-S", "-m", "dozo.scenes.web_container_guard", "--",
                            sys.executable, "-S", "-c", code], cwd=root, env=env, timeout=15, check=True)

    def test_replay_arguments_and_public_paths_are_unchanged(self):
        with TemporaryDirectory() as folder:
            run = Path(folder)
            public = run / "public"
            public.mkdir()
            for engine, prefix in (("isaac", "isaac-grasp"), ("mujoco", "mujoco")):
                fps = self.settings[engine]["render_fps"]
                command = replay_command(run, 640, 480, fps)
                expected = ("ffmpeg -nostdin -loglevel error -y -f rawvideo -pix_fmt rgb24 -s 640x480 "
                            f"-r {fps} -i - -c:v libx264 -pix_fmt yuv420p -movflags +faststart")
                self.assertEqual(command, [*expected.split(), str(run / "replay.mp4")])
                (run / "replay.mp4").write_bytes(engine.encode())
                publish_replay(run, public, prefix)
                self.assertEqual((public / (prefix + "-replay.mp4")).read_bytes(), engine.encode())
                self.assertFalse((public / (prefix + "-replay.tmp")).exists())

    def test_task_protocol_thresholds_and_native_clock(self):
        evaluation = self.settings["evaluation"]
        self.assertTrue(passed_grasp(evaluation, 50.0, 0.95, 0))
        for measurement in [(49.99999, 1, 0), (100, .949999, 0), (100, 1, 1)]:
            self.assertFalse(passed_grasp(evaluation, *measurement))
        for key, expected, frames in [("isaac", [480, 384, 288, 480, 240], 16),
                                       ("mujoco", [750, 600, 350, 750, 500], 25)]:
            engine = self.settings[key]
            durations = engine["phase_seconds"] + [self.settings["motion"]["hold_seconds"]]
            self.assertEqual([round(t * engine["physics_hz"]) for t in durations], expected)
            self.assertEqual(engine["physics_hz"] // engine["render_fps"], frames)

    def test_changed_protocol_read_from_launch_snapshot_and_pinned(self):
        tuned = deepcopy(self.settings)
        tuned["evaluation"]["min_lift_mm"] = 65
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            plan = folder / "launch.json"
            plan.write_text(json.dumps({"grasp": tuned, "preset": "isaac-grasp"}))
            with patch.dict("os.environ", {"DOZO_GRASP_CONFIG": str(plan)}):
                resolved = load_grasp_settings()
                revision = archive_grasp_settings(folder, resolved)
            self.assertEqual(resolved, load_grasp_settings(folder / "grasp-config.json"))
            self.assertNotEqual(revision, grasp_revision(self.settings))
            self.assertFalse(passed_grasp(resolved["evaluation"], 60, 1.0, 0))
            row = {"id": "r", "simulator":"isaac", "task":"yellow_cube_grasp", "state":"finished"}
            records = [experiment_record(row, {"status":"grasp_passed","grasp_config_revision":rev}, "agent")
                       for rev in (None, revision, grasp_revision(self.settings))]
            self.assertEqual(len(summarize_records(records)["by_method"]), 3)
        for section, name, wrong in (("isaac", "render_fps", 17), ("scene", "image_size_px", [639, 480]),
                                     ("evaluation", "min_bilateral_fraction", 1.01),
                                     ("motion", "ik_axis_weights", [1])):
            invalid = deepcopy(self.settings)
            invalid[section][name] = wrong
            with self.assertRaises(ValueError):
                validate_grasp_settings(invalid)

    def test_changed_simulator_code_forms_its_own_comparison_group(self):
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "grasp.py").write_text("PAD = .005\n")
            before = simulator_revision(folder, "grasp.py")
            self.assertEqual(before, simulator_revision(folder, "grasp.py"))
            (folder / "grasp.py").write_text("PAD = .006\n")
            after = simulator_revision(folder, "grasp.py")
        self.assertNotEqual(before, after)
        row = {"id": "r", "simulator": "mujoco", "task": "yellow_cube_grasp", "state": "finished"}
        result = {"status": "grasp_passed", "grasp_config_revision": grasp_revision(self.settings)}
        results = [result, *({**result, "engine": engine, "simulator_revision": revision}
                             for engine, revision in (("MuJoCo 1", before), ("MuJoCo 1", after), ("MuJoCo 2", after)))]
        records = [experiment_record(row, item, "agent") for item in [*results, results[-1]]]
        groups = summarize_records(records)["by_method"]
        self.assertEqual(sorted((g["engine"] or "", g["simulator_revision"] or "", g["runs"]) for g in groups),
                         sorted([("", "", 1), ("MuJoCo 1", before, 1), ("MuJoCo 1", after, 1), ("MuJoCo 2", after, 2)]))

    def test_mujoco_scene_uses_physics_and_camera_values_from_same_snapshot(self):
        from simulation.mujoco.model import make_scene
        settings = deepcopy(self.settings)
        settings["mujoco"].update(physics_hz=1000, overhead_fovy_deg=44, solver_iterations=61)
        settings["scene"].update(cube_mass_kg=.012, image_size_px=[512, 384])
        with TemporaryDirectory() as folder:
            output = Path(folder) / "scene.xml"
            desc = BASE / "third_party/roarm_ws/src/roarm_main/roarm_description"
            make_scene(desc, output, validate_grasp_settings(settings))
            root = ET.parse(output)
            self.assertAlmostEqual(float(root.find("option").get("timestep")), .001)
            self.assertEqual(root.find("option").get("iterations"), "61")
            self.assertEqual(root.find("visual/global").get("offheight"), "384")
            self.assertEqual(root.find(".//camera[@name='top']").get("fovy"), "44")
            self.assertEqual(float(root.find(".//geom[@name='yellow']").get("mass")), .012)
