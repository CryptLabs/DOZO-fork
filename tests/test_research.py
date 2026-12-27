"""Small CPU oracles for axis order, contact-free tools and deterministic control flow."""

from copy import deepcopy
from io import BytesIO
import json
import time
import unittest
from unittest.mock import patch
import numpy as np

from dozo.robot_learning.policies.agentic_robotics.agentic_policy_base import run_agentic_policy_episode
from dozo.robot_learning.policies.agentic_robotics.agentic_policy_base import agentic_policy_providers as providers
from dozo.robot_learning.policies.agentic_robotics.agentic_policy_base.agentic_policy_example import PixelTask, TOOL, scripted
from dozo.robot_learning.policies.agentic_robotics.agentic_policy_base.agentic_policy_providers import ToolAPI
from dozo.robot_learning.policies.agentic_robotics.isaac_grasp import GraspEnvironment, SKILLS, skill_schemas
from dozo.core.geometry import locate
from dozo.robot_learning.policies.vla.openvla.openvla_actions import decode_openvla_action


class ResearchContracts(unittest.TestCase):
    def test_feedback_and_budget(self):
        for budget, ending in [(1, "decision_budget"), (2, "target_verified")]:
            events = []
            env = PixelTask()
            result = run_agentic_policy_episode(
                env,
                scripted,
                {"point": TOOL["parameters"]},
                budget,
                lambda *row: events.append(row),
            )
            self.assertEqual(result, (ending, budget))
            self.assertEqual(len(events), 3 * budget)
            self.assertEqual(events[0][2]["rgb_shapes"]["overhead"], [48, 64, 3])

    def test_isaac_skills_require_fresh_observations_and_order(self):
        actions, feedbacks = [], []
        def capture(turn):
            return len(actions) * 10, {"contacting_fingers": int(len(actions) == 2) * 2}, ()

        def dispatch(name, arguments):
            actions.append(name)
            return {"executed": name}

        def decide(obs, feedback, turn):
            if turn:
                feedbacks.append(feedback)
            # Wrong order -> off-image pixel -> valid approach -> stale ID -> valid close and lift.
            selected = [1, 0, 0, 1, 1, 2][turn]
            args = dict(observation_id=obs.state["observation_id"], u=None, v=None)
            if selected == 0:
                args.update(u=640 if turn == 1 else 350, v=180)
            if turn == 3:
                args["observation_id"] = "case:0"
            if turn == 5:
                self.assertEqual(obs.state["contacting_fingers"], 2)
            return dict(name=SKILLS[selected], arguments=args)

        env = GraspEnvironment("case", capture, dispatch, time.monotonic() + 60)
        self.assertEqual(run_agentic_policy_episode(env, decide, skill_schemas(640, 480), 6, lambda *row: None),
                         ("hold_measured", 6))
        self.assertEqual(actions, list(SKILLS))
        self.assertEqual(["tool_rejected" in f for f in feedbacks], [True, True, False, True, False])

    def test_rejections_do_not_advance_environment(self):
        for action in [
            {"name": "point", "arguments": {"observation_id": "old", "u": 2, "v": 3}},
            {"name": "point", "arguments": {"observation_id": "0", "u": 64, "v": 2}},
            {"name": "unknown", "arguments": {}},
        ]:
            env = PixelTask()
            rows = []
            run_agentic_policy_episode(
                env,
                lambda *a: action,
                {"point": TOOL["parameters"]},
                1,
                lambda *row: rows.append(row),
            )
            self.assertIn("tool_rejected", rows[-1][2])
            self.assertEqual(env.step, 0)

    def test_provider_round_trip(self):
        # Exercise the native transport payloads and parsing without credentials or a live model.

        for provider in ["openai", "anthropic"]:
            env = PixelTask()
            api = ToolAPI(
                provider, "fixture", "select one tool", [TOOL], ["demonstration"]
            )
            payloads = []

            def post(url, headers, payload):
                payloads.append(deepcopy(payload))
                args = {
                    "observation_id": str(env.step),
                    "u": 0 if env.step == 0 else 27,
                    "v": 18,
                }
                if provider == "anthropic":
                    return {
                        "content": [
                            {"type": "tool_use", "name": "point", "input": args}
                        ]
                    }
                return {
                    "output": [
                        {
                            "type": "function_call",
                            "name": "point",
                            "arguments": json.dumps(args),
                        }
                    ]
                }

            with patch.dict(
                "os.environ",
                {"OPENAI_API_KEY": "fixture", "ANTHROPIC_API_KEY": "fixture"},
            ), patch.object(api, "post", post):
                self.assertEqual(
                    run_agentic_policy_episode(
                        env, api, {"point": TOOL["parameters"]}, 3, lambda *a: None
                    ),
                    ("target_verified", 2),
                )
            messages = payloads[-1]["messages" if provider == "anthropic" else "input"]
            self.assertEqual(
                [m["role"] for m in messages], ["user", "assistant", "user"]
            )
            self.assertEqual(messages[0]["content"][0]["text"], "demonstration")
            self.assertIn('"hit": false', messages[-1]["content"][0]["text"])

    @patch.dict("os.environ", {"OPENAI_API_KEY": "fixture", "ANTHROPIC_API_KEY": "fixture"})
    def test_provider_uses_current_episode_budget(self):
        for provider, reply in [
            ("openai", {"output": [{"type": "function_call", "name": "point", "arguments": "{}"}]}),
            ("anthropic", {"content": [{"type": "tool_use", "name": "point", "input": {}}]}),
        ]:
            api = ToolAPI(provider, "fixture", "choose", [TOOL], timeout_s=12)
            for turn, (remaining, limit) in enumerate([(0.75, 0.5), (20, 12), (None, 12)]):
                with self.subTest(provider=provider, remaining=remaining):
                    obs = PixelTask().observe()
                    if remaining is not None:
                        obs.state["remaining_wall_time_s"] = remaining
                    response = BytesIO(json.dumps(reply).encode())
                    with (
                        patch.object(providers, "urlopen", return_value=response) as send,
                        patch.object(providers, "monotonic", side_effect=[10, 10.25, 10.5]),
                    ):
                        api(obs, None, turn)
                    send.assert_called_once()
                    self.assertEqual(send.call_args.kwargs["timeout"], limit)

            # A socket can keep receiving data past the episode deadline.
            history = deepcopy(api.messages)
            obs.state["remaining_wall_time_s"] = 1
            with (
                patch.object(providers, "urlopen", return_value=BytesIO(json.dumps(reply).encode())),
                patch.object(providers, "monotonic", side_effect=[10, 10.25, 11]),
                self.assertRaises(TimeoutError),
            ):
                api(obs, None, 3)
            self.assertEqual(api.messages, history)

    @patch.dict("os.environ", {"OPENAI_API_KEY": "fixture", "ANTHROPIC_API_KEY": "fixture"})
    def test_provider_rejects_invalid_or_exhausted_budget_before_send(self):
        for provider in ("openai", "anthropic"):
            for limit in (0, -1, True, float("nan"), float("inf")):
                with self.subTest(provider=provider, limit=limit), self.assertRaises(ValueError):
                    ToolAPI(provider, "fixture", "choose", [TOOL], timeout_s=limit)
            api = ToolAPI(provider, "fixture", "choose", [TOOL])
            for remaining, error in (
                (0, TimeoutError), (-1, TimeoutError), (0.1, TimeoutError),
                (False, ValueError), ("10", ValueError), (None, ValueError),
                (float("nan"), ValueError), (float("inf"), ValueError),
            ):
                with self.subTest(provider=provider, remaining=remaining):
                    obs = PixelTask().observe()
                    obs.state["remaining_wall_time_s"] = remaining
                    with (
                        patch.object(providers, "urlopen") as send,
                        patch.object(providers, "monotonic", side_effect=[10, 10.25]),
                        self.assertRaises(error),
                    ):
                        api(obs, None, 0)
                    send.assert_not_called()
                    self.assertEqual(api.messages, [])

    def test_calibrated_stereo(self):
        # Cameras at x=0 and x=0.1 observe point [0,0,1] at u=50 and u=40.
        def camera(x):
            T = np.eye(4)
            T[0, 3] = x
            return {
                "intrinsic": [[100, 0, 50], [0, 100, 40], [0, 0, 1]],
                "resolution": [100, 80],
                "camera_to_environment": T,
            }

        history = {0: {"camera_calibration": {"a": camera(0), "b": camera(0.1)}}}
        a = {"step": 0, "camera": "a", "pixel_xy": [50, 40]}
        b = {"step": 0, "camera": "b", "pixel_xy": [40, 40]}
        np.testing.assert_allclose(
            locate({"first": a, "second": b}, history)["position"],
            [0, 0, 1],
            atol=1e-12,
        )
        for second in [None, a]:
            self.assertFalse(
                locate({"first": a, "second": second}, history)[
                    "metric_position_available"
                ]
            )

    def test_action_bins_and_mask(self):
        ids = [31999, 31872, 31744]
        stats = {"q01": [0, 10, -1], "q99": [2, 20, 1], "mask": [True, True, False]}
        norm, action = decode_openvla_action(ids, 32000, 256, stats)
        np.testing.assert_allclose(norm, [-254 / 255, 0, 254 / 255], atol=1e-14)
        np.testing.assert_allclose(action, [1 / 255, 15, 254 / 255], atol=1e-14)
        for bad in [[5, 31872, 31744], [31999, 31872]]:
            with self.assertRaises(ValueError):
                decode_openvla_action(bad, 32000, 256, stats)


if __name__ == "__main__":
    unittest.main()
