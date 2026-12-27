"""Stream RGB/action/RGB transitions from one finalized native RoboDojo episode."""

import json

import numpy as np

from dozo.data.joint_control import control_command
from dozo.simulation.robodojo import read_camera, read_state


def transitions(sim, camera="cam_high"):
    """Yield (t, rgb_t, action_t, rgb_next) for consecutive native control steps.

    Each decoded camera exposure is uint8[H,W,3]. The applied command is
    float32[14]: six joint targets in radians and a gripper fraction per arm,
    left then right. Row t+1 of actions.jsonl commanded the transition from
    observation t to t+1. Multiple transitions can belong to one policy decision.
    """
    if not (sim / "native_result.json").is_file():
        raise ValueError("Use a finalized native episode")
    # Reset state is step zero. Action log row n is the joint control that
    # advanced state n-1 to n. Never join windows across missing observations.
    result = json.loads((sim / "native_result.json").read_text())
    episode = result.get("episode_id")
    count = result.get("native_control_steps")
    if type(count) is not int or count < 0:
        raise ValueError("Invalid native control count")
    if "episode_id" in result and (not isinstance(episode, str) or not episode):
        raise ValueError("Invalid native episode ID")
    previous_step = 0
    previous_rgb = None

    def frame(index):
        directory = sim / "observations" / f"{index:06d}"
        state = read_state(directory)
        if type(state.get("step_id")) is not int or state["step_id"] != index:
            raise ValueError(f"State step does not match directory {directory}")
        if state.get("episode_id") != episode:
            raise ValueError(f"State belongs to another episode at {index}")
        if "observation_id" in state and (episode is None or state["observation_id"] != f"{episode}:{index}"):
            raise ValueError(f"Misaligned observation at step {index}")
        return read_camera(directory, camera, state)

    actions_path = sim / "actions.jsonl"
    if not actions_path.exists() and count == 0:
        return
    with actions_path.open() as actions:
        for step, line in enumerate(actions, 1):
            if step > count:
                raise ValueError("Action log exceeds the finalized native control count")
            command = control_command(json.loads(line), step, episode)
            action = np.asarray(command, dtype=np.float32)
            if not np.isfinite(action).all():
                raise ValueError(f"Expected finite two-arm control [14] at {step}")

            if previous_rgb is None:
                previous_rgb = frame(previous_step)
            current_rgb = frame(step)
            yield previous_step, previous_rgb, action, current_rgb
            previous_step, previous_rgb = step, current_rgb
    if previous_step != count:
        raise ValueError("Action log ends before the finalized native control count")
