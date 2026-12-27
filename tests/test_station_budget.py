"""A station-budget grasp is refused only when no policy can finish it within its steps."""

import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

from dozo.hardware.deployment import transfer
from dozo.scenes import SceneStore, runtime, station_budget
from dozo.scenes.evaluation_matrix import require_station_horizon
from dozo.scenes.tasks import GraspYellowCube

HOME = [-0.72, 0.30, 1.45, 1.25, -1.57]
URDF = (Path(__file__).resolve().parents[1]
        / "third_party/roarm_ws/src/roarm_main/roarm_description/urdf/roarm_m3/roarm_m3.xacro")


class StationBudgetTests(unittest.TestCase):
    def setUp(self):
        area = TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)

    def body(self, cube, *extra):
        pose = dict(rotation_deg=[0, 0, 0], scale=[1, 1, 1])
        scene = SceneStore(self.root).save({"name": "Budget", "objects": [
            dict(id="arm", asset_id="roarm-m3", position_m=[0, 0, 0], **pose),
            dict(id="cube", asset_id="cube", position_m=cube, **pose), *extra]})
        return dict(scene_id=scene["id"], engine="mujoco", mode="policy", robot_id="arm", target_id="cube",
                    task_id=GraspYellowCube.id, checkpoint_id="vla-" + "a" * 32, checkpoint_digest="a" * 64)

    def test_tool_position_matches_the_native_model(self):
        # Grasp site of the settled MuJoCo model at the shipped home pose.
        for measured, computed in zip((0.18752868, -0.16447660, 0.14653659), station_budget.tool_position(
                dict(position_m=[0, 0, 0], rotation_deg=[0, 0, 0]), HOME)):
            self.assertAlmostEqual(measured, computed, places=6)

    @unittest.skipUnless(URDF.is_file(), "Needs the pinned RoArm description.")
    def test_joint_origins_match_the_pinned_description(self):
        joints = [j for j in ElementTree.parse(URDF).findall("joint") if j.get("type") == "revolute"][:5]
        for joint, (xyz, rpy) in zip(joints, station_budget.ARM_JOINTS, strict=True):
            origin = joint.find("origin")
            self.assertEqual([*map(float, origin.get("xyz").split())], list(xyz))
            self.assertEqual([*map(float, origin.get("rpy").split())], list(rpy))
            self.assertEqual([*map(float, joint.find("axis").get("xyz").split())], [0, 0, 1])

    def test_unreachable_horizon_names_the_bound_the_limit_and_the_setting(self):
        body = self.body([0.257, 0.013, 0])
        with self.assertRaisesRegex(ValueError, r"at least 34 control steps .* has 32\. Raise max_steps in configs/project/physical-transfer\.json"):
            runtime.plan_run(self.root, dict(body, station_budget=True))
        self.assertNotIn("station_budget", runtime.plan_run(self.root, body)["settings"])
        limits = dict(transfer.profile(), max_steps=34)
        with patch.object(transfer, "profile", return_value=limits):
            self.assertEqual(runtime.plan_run(self.root, dict(body, station_budget=True))["settings"]["policy"]["steps"], 34)

    def test_a_target_near_the_tool_stays_admitted(self):
        # A scripted controller has finished this grasp in 32 steps with a stiffer contact.
        x, y, _ = station_budget.tool_position(dict(position_m=[0, 0, 0], rotation_deg=[0, 0, 0]), HOME)
        for height in (0.06, 0.10):
            table = dict(id="table", asset_id="table", position_m=[0.42, -0.30, height - 0.04],
                         rotation_deg=[0, 0, 0], scale=[1, 1, 1])
            with self.subTest(height):
                plan = runtime.plan_run(self.root, dict(self.body([x, y, height], table), station_budget=True))
                self.assertLessEqual(math.ceil(sum(station_budget.minimum_steps(plan))), 32)

    def test_the_bound_follows_the_limits_of_the_profile(self):
        body = dict(self.body([0.257, 0.013, 0]), station_budget=True)
        plan = runtime.plan_run(self.root, body, require_horizon=False)
        shipped = station_budget.minimum_steps(plan)
        plan["settings"]["policy"].update(max_translation_m=0.010, max_rotation_rad=0.08)
        faster = station_budget.minimum_steps(plan)
        self.assertAlmostEqual(shipped[0], 2 * faster[0])
        self.assertAlmostEqual(shipped[1], 2 * faster[1])
        self.assertEqual((shipped[2], faster[2]), (2, 2))

    def test_a_station_matrix_is_refused_before_it_is_frozen(self):
        body = self.body([0.257, 0.013, 0])
        family = dict(task_id=GraspYellowCube.id, robot_id="arm", target_id="cube")
        cell = {k: body[k] for k in ("scene_id", "engine", "checkpoint_id", "checkpoint_digest")}
        matrix = dict(station_budget=True, cells=[dict(cell, reset_seed=10), dict(cell, engine="isaac", reset_seed=11)])
        with self.assertRaisesRegex(ValueError, "cannot fit into the station budget"):
            require_station_horizon(self.root, family, matrix, runtime.plan_run)
        require_station_horizon(self.root, family, dict(matrix, station_budget=False), runtime.plan_run)
        with patch.object(transfer, "profile", return_value=dict(transfer.profile(), max_steps=64)):
            require_station_horizon(self.root, family, matrix, runtime.plan_run)


if __name__ == "__main__":
    unittest.main()
