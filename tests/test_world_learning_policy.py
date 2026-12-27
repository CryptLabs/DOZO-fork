"""Check frozen learning contracts independently of the optional GPU/runtime."""
import fcntl
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from dozo.robot_learning.policies.agentic_robotics.world_learning.world_learning_policy import world_learning_observation, predict_world_learning_trajectory
from dozo.robot_learning.policies.agentic_robotics.world_learning.world_learning_protocol import commit, digest, layouts, prior_procedure, write_once

ROOT = Path(__file__).resolve().parents[1]
CAMERA = {"robot_from_color": np.eye(4).tolist(), "rgb_size_px": [320, 240], "intrinsics": [[300, 0, 159.5], [0, 300, 119.5], [0, 0, 1]]}


class WorldLearningPolicyTest(unittest.TestCase):
    def setUp(self):
        self.profile = json.loads((ROOT / "configs/robot_learning/policies/agentic_robotics/world_learning/world-learning.json").read_text())

    def test_independent_split_streams_and_write_once_commitment(self):
        split = layouts(self.profile)
        seeds = [world["seed"] for layouts_in_split in split.values() for world in layouts_in_split]
        self.assertEqual(len(set(seeds)), len(seeds))
        self.assertEqual(layouts(self.profile), split)
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            record = commit(self.profile, {"example": "reference"}, folder, CAMERA)
            sealed = record.pop("sha256")
            self.assertEqual(digest(record), sealed)
            with self.assertRaises(FileExistsError):
                write_once(folder / "commitment.json", {})

    def test_prior_card_is_pinned_and_only_development_procedure_is_projected(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            card = {"schema":"astra_experience_card_v1","status":"verified","id":"repair-1",
                    "finding":"Acquire more visible target positions.","applicability":"Stationary yellow cube.",
                    "extra_evidence":"Private material outside the model prompt"}
            write_once(folder/"prior-skill.json",card)
            artifact = commit(self.profile,{},folder,CAMERA)
            self.assertEqual(artifact["prior_skill"]["source_sha256"],digest(card))
            self.assertNotIn("extra_evidence",prior_procedure(folder))
            card["status"] = "candidate"
            (folder/"prior-skill.json").write_text(json.dumps(card))
            with self.assertRaisesRegex(ValueError,"verified"):
                prior_procedure(folder)

    def test_a_status_poll_does_not_stop_a_campaign_and_another_run_does(self):
        from dozo.robot_learning.policies.agentic_robotics.world_learning import world_learning_campaign
        from dozo.training import gpu_devices
        with tempfile.TemporaryDirectory() as directory, patch.object(world_learning_campaign, "Campaign") as campaign:
            root = Path(directory)
            (root / "logs").mkdir()
            argv = ["campaign", "develop", str(root / "study"), "--root", str(root)]
            for ends in (True, False):
                with self.subTest(ends=ends), (root / "logs/simulation-gpu.lock").open("a") as other, \
                        patch.object(sys, "argv", argv), patch.object(gpu_devices.time, "sleep") as pause:
                    fcntl.flock(other, fcntl.LOCK_EX)
                    pause.side_effect = lambda seconds: ends and fcntl.flock(other, fcntl.LOCK_UN)
                    if ends:
                        world_learning_campaign.main()
                    else:
                        self.assertRaises(BlockingIOError, world_learning_campaign.main)
            campaign.return_value.develop.assert_called_once_with()

    def campaign(self, profile):
        """A campaign on a real reference plan, without its native backend."""
        from dozo.robot_learning.policies.agentic_robotics.world_learning.world_learning_campaign import Campaign, fixed_camera
        from dozo.scenes import SceneStore, runtime
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pose = dict(rotation_deg=[0, 0, 0], scale=[1, 1, 1])
            scene = SceneStore(root).save({"name": "Reference", "objects": [
                dict(id="arm", asset_id="roarm-m3", position_m=[0, 0, 0], **pose),
                dict(id="cube", asset_id="cube", position_m=[.257, .013, 0], **pose)]})
            plan = runtime.plan_run(root, dict(scene_id=scene["id"], engine="mujoco", mode="demonstrate", robot_id="arm",
                                               task_id=profile["task"]))
            camp = Campaign.__new__(Campaign)
            camp.plan, camp.profile = plan, profile
            camp.commit = commit(profile, plan, root, fixed_camera(plan, profile["image_size_px"]))
            return camp

    def test_current_protocol_draws_the_arm_start_from_its_own_stream(self):
        from dozo.robot_learning.policies.agentic_robotics.world_learning.world_learning_campaign import position
        worlds = [{"seed": seed} for seed in range(5000, 5400)]
        for schema, repetition, related in (("v1", 0, True), ("v2", 0, False), ("v2", 1, False)):
            profile = dict(self.profile, schema="dozo.world-learning.protocol." + schema)
            camp = self.campaign(profile)
            starts = [camp.arm_start(world, repetition).uniform(-1, 1) for world in worlds]
            cubes = [position(world, profile["radius_m"])[0] for world in worlds]
            correlation = abs(np.corrcoef(starts, cubes)[0, 1])
            with self.subTest(schema=schema, repetition=repetition):
                self.assertTrue(correlation > .999 if related else correlation < .2, correlation)
        # A stored study replays with exactly the starts it was run with.
        old = self.campaign(dict(self.profile, schema="dozo.world-learning.protocol.v1"))
        self.assertEqual(old.arm_start({"seed": 7}, 1).uniform(), np.random.default_rng(8).uniform())

    def test_current_protocol_keeps_the_camera_of_the_reference_layout(self):
        from dozo.scenes.capture import camera
        from dozo.scenes.world_camera import CameraProjection
        left, right = ({"id": "x", "offset": [x, 0]} for x in (-.012, .012))
        old = self.campaign(dict(self.profile, schema="dozo.world-learning.protocol.v1"))
        self.assertNotIn("camera", old.commit)
        moved = [camera(old.plan_for(layout, "heldout"))[0][0] for layout in (left, right)]
        self.assertAlmostEqual(moved[1]-moved[0], .012, places=6)
        camp = self.campaign(self.profile)
        reference, target = camera(camp.plan)
        for layout in (left, right):
            plan = camp.plan_for(layout, "heldout")
            projection = CameraProjection(plan["capture_camera"], plan["settings"]["image_size_px"])
            np.testing.assert_allclose(projection.eye, reference, atol=1e-9)
            view = (target-reference)/np.linalg.norm(target-reference)
            np.testing.assert_allclose(projection.target-projection.eye, view, atol=1e-9)
            self.assertAlmostEqual(projection.fovy, plan["settings"]["camera_fovy_deg"], places=9)
            rgb = np.random.default_rng(1).integers(0, 256, (240, 320, 3), np.uint8)
            np.testing.assert_array_equal(projection.rgb(rgb), rgb)
        # A transferred scene can place the arm elsewhere. The camera keeps its pose relative to the arm base.
        external = json.loads(json.dumps(camp.plan))
        arm = next(o for o in external["scene"]["objects"] if o["id"] == "arm")
        arm.update(position_m=[.5, 0, 0], rotation_deg=[0, 0, 90])
        eye = camera(camp.plan_for({"id": "x"}, "integrated", external))[0]
        np.testing.assert_allclose(eye, [.5-reference[1], reference[0], reference[2]], atol=1e-9)

    def test_stored_protocol_keeps_its_record_and_an_unknown_one_is_refused(self):
        stored = dict(self.profile, schema="dozo.world-learning.protocol.v1")
        with tempfile.TemporaryDirectory() as directory:
            record = commit(stored, {"example": "reference"}, Path(directory), CAMERA)
        self.assertEqual(record["schema"], "dozo.world-learning.commitment.v1")
        self.assertEqual(set(record), {"schema", "profile", "splits", "reference_plan_sha256", "rule", "sha256"})
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "fixed camera"):
                commit(self.profile, {}, Path(directory))
            with self.assertRaisesRegex(ValueError, "Unknown"):
                commit(dict(self.profile, schema="dozo.world-learning.protocol.v9"), {}, Path(directory), CAMERA)

    def test_frozen_layout_owns_one_backend_and_releases_it_on_error(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from dozo.robot_learning.policies.agentic_robotics.world_learning.world_learning_campaign import Campaign, sha

        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as directory:
                camp = Campaign.__new__(Campaign)
                camp.folder = Path(directory)
                camp.commit = {"sha256": "registered"}
                camp.profile = {"repetitions": 2}
                camp.splits = {"integrated": [{"id": "left"}, {"id": "right"}]}
                models = {}
                for name in ("a", "b"):
                    path = camp.folder / name
                    path.write_bytes(name.encode())
                    models[name] = {"file": name, "sha256": sha(path)}
                write_once(camp.folder / "freeze.json", dict(commitment_sha256="registered", models=models, skill={}, agent={}))
                external = {"plans": {key: {"layout": key} for key in ("left", "right")}}
                camp.plan_for = lambda layout, partition, source: source
                built, seen = [], []
                def construct(folder, plan):
                    backend = SimpleNamespace(renderer=Mock())
                    built.append(backend)
                    (folder / "scene.xml").write_text(plan["layout"])
                    return backend
                def trial(partition, label, layout, repeat, path, *, transfer_hold, prepared):
                    plan, backend, xml = prepared
                    self.assertTrue(transfer_hold)
                    self.assertEqual(xml, layout["id"].encode())
                    self.assertEqual(plan, external["plans"][layout["id"]])
                    seen.append(backend)
                    if fail and len(seen) == 3:
                        raise RuntimeError("replay failed")
                    return {"model": label}
                camp.backend, camp.rollout = construct, trial
                if fail:
                    with self.assertRaisesRegex(RuntimeError, "replay failed"):
                        camp.evaluate("integrated", external)
                    self.assertFalse((camp.folder / "integrated-results.json").exists())
                    self.assertEqual(len(built), 1)
                else:
                    camp.evaluate("integrated", external)
                    self.assertEqual(len(built), 2)
                    self.assertEqual(seen, [built[0]] * 4 + [built[1]] * 4)
                self.assertFalse(list(camp.folder.glob(".native-layout-*")))
                for backend in built:
                    backend.renderer.close.assert_called_once_with()

    def test_observation_and_prediction_use_sensor_inputs_only(self):
        mask = {"min_red":90, "min_green":65, "max_blue_green_ratio":0.60, "min_green_red_ratio":0.58,
                "area_px":[4, 64]}
        rgb = np.zeros((20,40,3), np.uint8)
        rgb[4:8,8:12] = [200,160,20]
        q = np.array([0.2,0,0,0,0,0])
        obs = world_learning_observation(rgb,q,mask)
        np.testing.assert_allclose(obs, [.25,.3,.2])
        weights = {"mean":np.zeros(3),"scale":np.ones(3),"weights":np.zeros((4,5,6))}
        weights["weights"][1,:,0] = 2
        trajectory = predict_world_learning_trajectory(weights,obs)
        self.assertEqual(trajectory.shape,(5,6))
        np.testing.assert_allclose(trajectory[:,0],.5)
        with self.assertRaisesRegex(ValueError,"absent"):
            world_learning_observation(np.zeros_like(rgb),q,mask)
