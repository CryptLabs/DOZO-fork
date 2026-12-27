"""Both grasp simulators score a localizer that misses the cube. Rendering, encoding and the model are scripted."""

from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
from io import BytesIO, StringIO
import json
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import scipy.ndimage  # noqa: F401  Compiled modules stay loaded when a test restores sys.modules.
import scipy.optimize  # noqa: F401

from dozo.data import DatasetStore
from dozo.simulation.grasp_settings import CONFIG_PATH, TargetMissed, load_grasp_settings

BASE = Path(__file__).resolve().parents[1]
DESCRIPTION = BASE / "third_party/roarm_ws/src/roarm_main/roarm_description"
SETTINGS = load_grasp_settings(CONFIG_PATH)
WIDTH, HEIGHT = SETTINGS["scene"]["image_size_px"]


def script(path):
    """Load an engine script the way its launcher does, with the script folder first on the import path."""
    spec = importlib.util.spec_from_file_location("tested_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    # Other suites load modules of the same short name, such as "model".
    for sibling in path.parent.glob("*.py"):
        sys.modules.pop(sibling.stem, None)
    with patch.object(sys, "path", [str(path.parent), *sys.path]):
        spec.loader.exec_module(module)
    return module


def overhead(u=None, v=None):
    image = np.full((HEIGHT, WIDTH, 3), 90, np.uint8)
    if u is not None:
        image[v - 6:v + 6, u - 6:u + 6] = (250, 210, 10)
    return image


def localizer(u, v, found=True):
    decision = dict(name="select_grasp_target", arguments=dict(found=found, u=u, v=v))
    return json.dumps({"model": "scripted-model", "decision": decision}) + "\n"


class Encoder:
    def __init__(self, command, stdin):
        Path(command[-1]).write_bytes(b"replay")
        self.stdin = BytesIO()

    def wait(self):
        return 0

    poll = wait


class ScriptedGraspTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "run"
        for guard in (patch.dict(sys.modules), patch.dict(os.environ, DOZO_GRASP_CONFIG=str(CONFIG_PATH))):
            guard.start()
            self.addCleanup(guard.stop)

    def result(self):
        return json.loads((self.out / "result.json").read_bytes())

    def assert_missed(self, simulator, event):
        result = self.result()
        self.assertEqual((result["status"], result["failure_reason"], result["model"]),
                         ("grasp_failed", "target_missed", "scripted-model"))
        self.assertEqual(result["evaluation"], SETTINGS["evaluation"])
        self.assertEqual(len(result["grasp_config_revision"]), 64)
        self.assertIs(result["open_jaw_control"], False)
        self.assertRegex(result["simulator_revision"], "^[0-9a-f]{64}$")
        status = json.loads(event.read_bytes())
        self.assertEqual((status["state"], status["result"]), ("complete", result))
        # A run without motion is no training episode.
        row = dict(id="run", state="finished", task="yellow_cube_grasp", simulator=simulator)
        self.assertIsNone(DatasetStore.channel_for(row, self.out))


class TargetProjectionTests(ScriptedGraspTest):
    """Exercise both public projection functions without a renderer or simulator."""

    def setUp(self):
        super().setUp()
        sys.modules["mujoco"] = ModuleType("mujoco")
        self.mj = script(BASE / "simulation/mujoco/grasp.py")
        self.isaac = script(BASE / "simulation/isaac/live_grasp.py")
        self.camera = MagicMock()
        self.camera.cam_pos = [SETTINGS["scene"]["overhead_position_m"]]
        self.camera.camera.return_value = Namespace(id=0, fovy=[SETTINGS["mujoco"]["overhead_fovy_deg"]])

    def project(self, engine, image, u, v, found=True):
        pick = dict(u=u, v=v, found=found)
        if engine == "isaac":
            return self.isaac.target_xy(image, pick, SETTINGS)
        return self.mj.target_xy(image, {"decision": {"arguments": pick}}, self.camera, SETTINGS)

    def test_off_center_pick_uses_centroid_and_engine_focal_length(self):
        image = overhead(300, 200)
        image[250:260, 320:330] = (230, 200, 10)
        scene = SETTINGS["scene"]
        top = np.array(scene["overhead_position_m"])
        offset = np.array([300 - WIDTH/2, HEIGHT/2 - 200]) * (top[2] - scene["cube_edge_m"])
        fovy = math.radians(SETTINGS["mujoco"]["overhead_fovy_deg"])
        for engine, focal in (("isaac", SETTINGS["isaac"]["overhead_focal_px"]),
                              ("mujoco", HEIGHT / (2 * math.tan(fovy / 2)))):
            with self.subTest(engine=engine):
                center = self.project(engine, image, 295, 195)
                np.testing.assert_allclose(center, top[:2] + offset / focal, atol=1e-14, rtol=0)
                for pick in ((12, 15), (WIDTH, 0), (300, 200, False)):
                    with self.assertRaises(TargetMissed):
                        self.project(engine, image, *pick)

    def test_green_threshold_and_area_limits_stay_engine_specific(self):
        image = overhead()
        image[20:24, 20:24] = (100, 60, 0)
        self.project("isaac", image, 20, 20)
        with self.assertRaisesRegex(ValueError, "missed the yellow surface") as rejected:
            self.project("mujoco", image, 20, 20)
        self.assertIs(type(rejected.exception), ValueError)  # No eligible target in this frame.
        image[20:60, 20:80] = (230, 200, 10)  # Area 2,400 px.
        self.project("mujoco", image, 20, 20)
        with self.assertRaisesRegex(ValueError, "outside expected block size"):
            self.project("isaac", image, 20, 20)


@unittest.skipUnless(importlib.util.find_spec("mujoco"), "requires the native MuJoCo runtime")
@unittest.skipUnless(DESCRIPTION.is_dir(), "requires the roarm_ws submodule")
class MujocoGraspTest(ScriptedGraspTest):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, MUJOCO_GL="disabled"):
            importlib.import_module("mujoco")

    def run_grasp(self, pick, *, cube_visible=True):
        grasp = script(BASE / "simulation/mujoco/grasp.py")
        case = self

        class Renderer:
            """Paint the overhead cube where the physics state has it. No GL context is available offline."""

            def update_scene(self, data, camera):
                scene = SETTINGS["scene"]
                x, y, z = scene["overhead_position_m"]
                focal = HEIGHT / (2 * math.tan(math.radians(SETTINGS["mujoco"]["overhead_fovy_deg"]) / 2))
                cube = data.body("yellow_block").xpos
                case.cube = tuple(round(value) for value in (
                    WIDTH / 2 + (cube[0] - x) * focal / (z - scene["cube_edge_m"]),
                    HEIGHT / 2 - (cube[1] - y) * focal / (z - scene["cube_edge_m"])))
                self.image = overhead(*case.cube) if camera == "top" and cube_visible else overhead()

            def __init__(self, model, height, width):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def render(self):
                return self.image

        make_scene = grasp.make_scene
        args = Namespace(run=self.out, public=self.root / "live", seed=3, open_jaw=False, realtime=False,
                         reuse_decision=None)
        with patch.object(grasp, "make_scene", lambda _, *rest: make_scene(DESCRIPTION, *rest)), \
                patch.object(grasp.mj, "Renderer", Renderer, create=True), \
                patch.object(grasp.subprocess, "Popen", Encoder), \
                patch.object(grasp.subprocess, "check_output", lambda *_, **__: localizer(*pick(self))), \
                redirect_stdout(StringIO()):
            grasp.run(args)

    def test_a_missed_target_is_a_scored_failure_of_the_model(self):
        self.run_grasp(lambda case: (5, 5))
        self.assert_missed("mujoco", self.root / "live/mujoco-status.json")
        self.assertEqual(self.result()["seed"], 3)
        self.assertRegex(self.result()["engine"], r"^MuJoCo \d")

    def test_an_absent_answer_is_a_scored_failure_of_the_model(self):
        self.run_grasp(lambda case: (0, 0, False))
        self.assert_missed("mujoco", self.root / "live/mujoco-status.json")

    def test_a_blank_frame_is_a_failed_run_and_not_a_missed_target(self):
        with self.assertRaisesRegex(ValueError, "missed the yellow surface"):
            self.run_grasp(lambda case: (5, 5), cube_visible=False)
        self.assertFalse((self.out / "result.json").exists())

    def test_a_selected_cube_is_grasped_and_measured(self):
        self.run_grasp(lambda case: case.cube)
        result = self.result()
        self.assertEqual((result["status"], result["model"], result["seed"]), ("grasp_passed", "scripted-model", 3))
        self.assertNotIn("failure_reason", result)
        self.assertRegex(result["engine"], r"^MuJoCo \d")
        self.assertRegex(result["simulator_revision"], "^[0-9a-f]{64}$")
        self.assertGreater(result["minimum_hold_lift_mm"], SETTINGS["evaluation"]["min_lift_mm"])

    def test_heights_and_contacts_belong_to_the_recorded_state(self):
        mj = importlib.import_module("mujoco")
        # After a single settling step the cube still falls, so a start height from the state before shows as well.
        for settle_steps in (SETTINGS["mujoco"]["settle_steps"], 1):
            settings = self.root / f"grasp-{settle_steps}.json"
            settings.write_text(json.dumps({**SETTINGS, "mujoco": {**SETTINGS["mujoco"], "settle_steps": settle_steps}}))
            self.out = self.root / f"run-{settle_steps}"
            with patch.dict(os.environ, DOZO_GRASP_CONFIG=str(settings)):
                self.run_grasp(lambda case: case.cube)
            model = mj.MjModel.from_xml_path(str(self.out / "scene.xml"))
            data = mj.MjData(model)
            names = {model.geom(name).id: name for name in ("fixed_pad", "moving_pad", "yellow", "table")}
            rows = [json.loads(line) for line in (self.out / "trajectory.jsonl").read_text().splitlines()]
            self.assertLessEqual({"Approach", "Lift", "Hold"}, {row["stage"] for row in rows})
            start = None
            for row in rows:
                mj.mj_setState(model, data, np.array(row["integration"]), mj.mjtState.mjSTATE_INTEGRATION)
                mj.mj_forward(model, data)
                height = float(data.body("yellow_block").xpos[2])
                start = height if start is None else start
                touching = set()
                for contact in data.contact:
                    pair = {names.get(int(contact.geom1)), names.get(int(contact.geom2))}
                    if "yellow" in pair and contact.efc_address >= 0:
                        touching |= pair
                with self.subTest(settle_steps=settle_steps, stage=row["stage"], t=row["t"]):
                    self.assertAlmostEqual(row["height_mm"], 1000 * (height - start), delta=0.0051)
                    self.assertEqual((row["pads"], row["table"]),
                                     (len({"fixed_pad", "moving_pad"} & touching), "table" in touching))


class IsaacGraspTest(ScriptedGraspTest):
    """The launcher and result code of the Isaac script. The engine itself is replaced by constant readings."""

    def run_grasp(self, pick, *, cube_visible=True):
        grasp = script(BASE / "simulation/isaac/live_grasp.py")
        settle = SETTINGS["scene"]["cube_edge_m"] / 2
        camera = MagicMock()
        camera.get_data.return_value = np.dstack(
            [overhead(300, 200) if cube_visible else overhead(), np.full((HEIGHT, WIDTH), 255, np.uint8)])
        cube = MagicMock()
        cube.get_world_poses.return_value = (np.array([[0.257, 0.013, settle]]), None)
        cube.get_contact_force_matrix.return_value = np.array([[0, 0, 0], [0, 0, 0], [0, 0, 1.0]])
        engine = {name: MagicMock() for name in (
            "isaacsim", "isaacsim.core", "isaacsim.core.api", "isaacsim.core.prims", "omni", "omni.usd",
            "omni.replicator", "omni.replicator.core")}
        engine["omni"].replicator.core.AnnotatorRegistry.get_annotator.return_value = camera
        engine["omni.replicator"].core = engine["omni"].replicator.core
        engine["isaacsim.core.prims"].RigidPrim = cube
        engine["isaacsim.core.api"].World.return_value.scene.add.side_effect = lambda item: item
        cube.return_value = cube
        scene = ModuleType("roarm_scene")
        vars(scene).update(ARM="/World/RoArm", PAD_PATHS=[], inverse=MagicMock(),
                           setup=lambda stage, settings: (None, None, []))
        sys.modules.update(engine, roarm_scene=scene)
        with patch.object(grasp, "PUBLIC", self.root), \
                patch.object(grasp.subprocess, "check_output", lambda *_, **__: localizer(*pick)), \
                redirect_stderr(StringIO()):
            grasp.run(self.out, open_jaw=False)
        engine["isaacsim"].SimulationApp.return_value.close.assert_called_once()

    def test_a_missed_target_is_a_scored_failure_of_the_model(self):
        self.run_grasp((5, 5))
        self.assert_missed("isaac", self.root / "isaac-grasp-status.json")
        self.assertIn("Isaac", self.result()["engine"])

    def test_a_blank_frame_is_a_failed_run_and_not_a_missed_target(self):
        with self.assertRaisesRegex(ValueError, "missed the yellow block"):
            self.run_grasp((5, 5), cube_visible=False)
        self.assertFalse((self.out / "result.json").exists())


del ScriptedGraspTest


if __name__ == "__main__":
    unittest.main()
