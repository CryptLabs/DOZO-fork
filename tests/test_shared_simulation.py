"""Cross-track observation/transition contracts and calibrated geometry."""

import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

from dozo.core.geometry import locate
from dozo.robot_learning.policies.agentic_robotics.episode import RoboDojoEnvironment
from dozo.simulation.robodojo import CAMERAS, RoboDojoSession
from dozo.robot_learning.world_models.transitions import transitions


class SharedSimulationTests(unittest.TestCase):
    def test_wrist_localization_keeps_the_pose_at_exposure(self):
        wrist = "cam_left_wrist"
        calibration = {name: {"resolution": [6, 4]} for name in CAMERAS}
        transform = np.eye(4).tolist()
        calibration[wrist].update(
            intrinsic=[[10, 0, 3], [0, 10, 2], [0, 0, 1]],
            camera_to_environment=transform,
        )
        raw = dict(
            observation_id="ep:0", step_id=0, native_terminal=False,
            camera_calibration=calibration,
            images={name: np.zeros((4, 6, 3), dtype=np.uint8) for name in CAMERAS},
        )
        env = RoboDojoEnvironment(SimpleNamespace(observation=raw))
        first = env.observe()
        # The transport reuses its pose buffer as the wrist moves 10 cm.
        transform[0][3] = 0.1
        raw.update(step_id=1, observation_id="ep:1")
        env.observe()
        prior = first.state["camera_calibration"][wrist]["camera_to_environment"]
        self.assertEqual(prior[0][3], 0)
        # A caller editing its own observation must not move a historical ray.
        prior[0][3] = 0.5
        result = env.execute("locate_point", {
            "observation_id": "ep:1",
            "first": {"camera": wrist, "step": 0, "pixel_xy": [3, 2]},
            "second": {"camera": wrist, "step": 1, "pixel_xy": [2, 2]},
        })
        self.assertTrue(result["metric_position_available"])
        np.testing.assert_allclose(result["position"], [0, 0, 1], atol=1e-10)

    def test_a_repeated_exposure_reports_the_time_that_is_left_now(self):
        raw = dict(
            observation_id="ep:0", step_id=0, native_terminal=False,
            camera_calibration={name: {"resolution": [6, 4]} for name in CAMERAS},
            images={name: np.zeros((4, 6, 3), dtype=np.uint8) for name in CAMERAS},
            remaining_wall_time_s=60.0, episode_deadline_monotonic=160.0,
        )
        env = RoboDojoEnvironment(SimpleNamespace(observation=raw))
        # locate_point leaves the scene in place, so the next turn reads the same exposure.
        with patch("dozo.simulation.robodojo.monotonic", side_effect=[100, 140, 170]):
            self.assertEqual([env.observe().state["remaining_wall_time_s"] for _ in range(3)], [60, 20, 0])
        self.assertEqual(raw["remaining_wall_time_s"], 60)
        # An archived exposure has no running clock and keeps the recorded value.
        raw["episode_deadline_monotonic"] = None
        self.assertEqual(env.observe().state["remaining_wall_time_s"], 60)

    def test_native_rgb_controls_belong_to_the_finalized_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            sim = Path(tmp)
            result = sim / "native_result.json"
            result.write_text(json.dumps(dict(episode_id="lab:ep", native_control_steps=2)))
            for i in range(3):
                directory = sim / "observations" / f"{i:06d}"
                directory.mkdir(parents=True)
                state = dict(episode_id="lab:ep", observation_id=f"lab:ep:{i}", step_id=i,
                             camera_calibration={"cam_high": {"resolution": [6, 4]}})
                (directory / "state.json").write_text(json.dumps(state))
                Image.new("RGB", (6, 4), (i, 0, 0)).save(directory / "cam_high.png")
            # One decision may legitimately cause several consecutive native controls.
            actions = sim / "actions.jsonl"
            start = dict(step=1, observation_id="lab:ep:0", command=[0.2] * 14)
            end = dict(start, step=2)

            def stream(second):
                actions.write_text(json.dumps(start) + "\n" + json.dumps(second) + "\n")
                return transitions(sim)

            self.assertEqual([t for t, *_ in stream(end)], [0, 1])
            for bad in (
                {"observation_id": "other:0"}, {"observation_id": "lab:ep:2"},
                {"observation_id": "lab:ep:-1"}, {"observation_id": None},
                {"observation_id": "lab:ep:00"}, {"observation_id": "lab:ep:\u0660"},
                {"episode_id": "other"}, {"command": [True] * 14},
            ):
                with self.subTest(bad=bad):
                    samples = stream({**end, **bad})
                    next(samples)
                    with self.assertRaises(ValueError):
                        next(samples)

            frame = sim / "observations/000002/state.json"
            original = frame.read_bytes()
            frame.write_text(json.dumps({**json.loads(original), "observation_id": "lab:ep:1"}))
            with self.assertRaisesRegex(ValueError, "Misaligned"):
                list(stream(end))
            frame.write_bytes(original)

            # The extra transition must never reach a caller that reads only a prefix.
            result.write_text(json.dumps(dict(episode_id="lab:ep", native_control_steps=1)))
            samples = stream(end)
            next(samples)
            with self.assertRaisesRegex(ValueError, "count"):
                next(samples)

    def test_empty_episode_and_invalid_control_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            sim = Path(tmp)
            result = sim / "native_result.json"
            result.write_text(json.dumps({"native_control_steps": 0}))
            self.assertEqual(list(transitions(sim)), [])
            for count in (False, -1, 1.5):
                result.write_text(json.dumps({"native_control_steps": count}))
                with self.subTest(count=count), self.assertRaisesRegex(ValueError, "count"):
                    list(transitions(sim))

    def test_public_observation_and_native_clock(self):
        calibration = {name: {"resolution": [6, 4]} for name in CAMERAS}
        image = np.arange(72, dtype=np.uint8).reshape(4, 6, 3)
        raw = dict(
            observation_id="episode:0",
            step_id=0,
            camera_calibration=calibration,
            images={n: image for n in CAMERAS},
            native_terminal=False,
            object_truth="private",
        )
        env = RoboDojoSession(SimpleNamespace(observation=raw))
        obs = env.observe()
        self.assertNotIn("object_truth", obs.state)
        self.assertEqual([i.shape for i in obs.images], [(4, 6, 3)] * 3)
        with self.assertRaisesRegex(ValueError, "advanced"):
            env.move({"observation_id": "stale"})

        with tempfile.TemporaryDirectory() as tmp:
            sim = Path(tmp)
            (sim / "native_result.json").write_text(
                json.dumps({"native_control_steps": 2})
            )
            for i in range(3):
                directory = sim / "observations" / f"{i:06d}"
                directory.mkdir(parents=True)
                (directory / "state.json").write_text(
                    json.dumps({"camera_calibration": calibration, "step_id": i})
                )
                Image.fromarray(image + i).save(directory / "cam_high.png")
            records = [dict(step=i, command=[i] * 14) for i in (1, 2)]
            log = sim / "actions.jsonl"
            log.write_text("".join(json.dumps(a) + "\n" for a in records))
            samples = list(transitions(sim))
            np.testing.assert_array_equal(samples[0][1], image)
            np.testing.assert_array_equal(samples[1][1], samples[0][3])
            np.testing.assert_array_equal(samples[1][2], [2] * 14)
            np.testing.assert_array_equal(samples[1][3], image + 2)
            log.write_text(json.dumps(records[-1]))
            with self.assertRaisesRegex(ValueError, "Nonconsecutive"):
                list(transitions(sim))

    def test_vla_cli_uses_recorded_wrist_image_and_instruction(self):
        from dozo.robot_learning.policies.vla.openvla.openvla_inference import main

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            name = "cam_right_wrist"
            state = {
                "instruction": "pick up the block",
                "camera_calibration": {name: {"resolution": [7, 3]}},
            }
            (directory / "state.json").write_text(json.dumps(state))
            image = np.arange(63, dtype=np.uint8).reshape(3, 7, 3)
            Image.fromarray(image).save(directory / (name + ".png"))
            with patch("dozo.robot_learning.policies.vla.openvla.openvla_inference.predict_openvla_action", return_value={}) as predict, patch(
                "builtins.print"
            ):
                main(["--observation", str(directory), "--camera", name])
            _, actual, instruction = predict.call_args.args
            np.testing.assert_array_equal(np.asarray(actual), image)
            self.assertEqual(instruction, state["instruction"])

    def test_ray_triangulates_known_point_and_reports_invalid_geometry(self):
        def camera(x):
            transform = np.eye(4)
            transform[0, 3] = x
            return {
                "camera_to_environment": transform,
                "intrinsic": [[100, 0, 50], [0, 100, 40], [0, 0, 1]],
                "resolution": [100, 80],
            }

        history = {0: {"camera_calibration": {"a": camera(0), "b": camera(0.1)}}}
        a = {"camera": "a", "step": 0, "pixel_xy": [50, 40]}
        def result(xy):
            return locate({"first": a, "second": {**a, "camera": "b", "pixel_xy": xy} if xy else None}, history)

        ray = result(None)
        self.assertFalse(ray["metric_position_available"])
        np.testing.assert_allclose(ray["ray_direction"], [0, 0, 1])
        # With a 0.1 m baseline and 100 px focal length, a 10 px disparity
        # reconstructs a point exactly one metre from the left camera.
        matched = result([40, 40])
        self.assertTrue(matched["metric_position_available"])
        np.testing.assert_allclose(matched["position"], [0, 0, 1], atol=1e-10)
        self.assertIn("parallax_too_small", result([49, 40])["rejection_reasons"])
        self.assertIn("intersection_behind_camera", result([60, 40])["rejection_reasons"])
        self.assertIn("ray_residual_too_large", result([40, 48])["rejection_reasons"])
