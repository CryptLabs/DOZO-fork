"""Refuse a grasp rollout whose station step budget is too short for every policy.

The check is a lower bound for steps that keep to the commanded length. It takes a straight path to the
target, the longest step the controller commands and a jaw that closes while the arm approaches. Contacts,
joint limits, collisions and the closing jaw usually need more steps, so a run that passes the check can
still be too short. In a few arm poses the step limit of single joints changes the direction of a step and
the tool moves farther than commanded. The bound leaves this out.
Uses the standard library because the HTTP host has no NumPy.
"""

import math

from .action_schema import POLICY_TCP
from .base_registration import ROOT_FROM_DRIVER_BASE, compose
from .world_geometry import _rotation, _size, _world

# Origins of the five positioning joints in the pinned RoArm-M3 URDF, as xyz in metres and rpy in
# radians. Each joint turns about its own +Z axis.
ARM_JOINTS = (
    ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)),
    ((0.0, 0.0, 0.051959), (-1.5708, -1.5708, 0.0)),
    ((0.236815, 0.030002, 0.0), (0.0, 0.0, 1.5708)),
    ((0.0, -0.144586, 0.0), (0.0, 0.0, 0.0)),
    ((0.015147, -0.053653, 0.0), (1.5708, 1.5708, 0.0)),
)
# Farthest pad surface from the policy grasp site in both native models: 44.0 mm for the moving pad of
# the open jaw, which can drag the target in, and 14.2 mm for the fixed pad, which has to hold it.
OPEN_PAD_REACH_M = 0.045
FIXED_PAD_REACH_M = 0.015


def _link(xyz, rpy=(0.0, 0.0, 0.0)):
    rotation = _rotation({"rotation_deg": [math.degrees(v) for v in rpy]})
    return [[*row, v] for row, v in zip(rotation, xyz)] + [[0, 0, 0, 1]]


def tool_position(robot, joints):
    """Return the grasp site in world metres for a placed robot and its five arm angles in radians."""
    pose = ROOT_FROM_DRIVER_BASE
    for (xyz, rpy), angle in zip(ARM_JOINTS, joints, strict=True):
        pose = compose(compose(pose, _link(xyz, rpy)), _link((0.0, 0.0, 0.0), (0.0, 0.0, angle)))
    return _world(robot, [row[3] for row in compose(pose, _link(POLICY_TCP["translation_m"]))[:3]])


def minimum_steps(plan):
    """Return the lower bound as ``(reach, lift, hold)`` in control steps. Only their sum is rounded."""
    settings, scene = plan["settings"], plan["scene"]
    policy = settings["policy"]
    objects = {obj["id"]: obj for obj in scene["objects"]}
    robot, target = objects[plan["robot_id"]], objects[plan["target_id"]]
    size = _size(scene, target)
    x, y, z = _world(target, [0.0, 0.0, size[2] / 2])
    tool = tool_position(robot, plan["grasp"]["scene"]["home_arm_rad"])
    # The target can only settle downward before the first step, so use the nearest point of its fall.
    distance = math.dist(tool, (x, y, min(max(tool[2], min(0.0, z)), z)))
    # Damped least squares can trade the rotation part of a command for translation.
    lever = policy["orientation_weight_m"]
    stride = math.hypot(policy["max_translation_m"], lever * policy["max_rotation_rad"])
    radius = math.hypot(*size) / 2
    reach = max(0.0, distance - radius - OPEN_PAD_REACH_M) / stride
    # A wrist rotation also raises a target that is held off the grasp site.
    lift = plan["grasp"]["evaluation"]["min_lift_mm"] / 1000 / (stride * math.hypot(1.0, (radius + FIXED_PAD_REACH_M) / lever))
    samples = math.ceil(plan["grasp"]["motion"]["hold_seconds"] * settings["physics_hz"])
    return reach, lift, samples // (settings["physics_hz"] // settings["fps"])


def require_horizon(plan):
    """Raise ValueError when a station-budget grasp cannot fit into the steps of the plan."""
    settings = plan["settings"]
    steps = settings["policy"]["steps"]
    reach, lift, hold = minimum_steps(plan)
    # The tolerance keeps an exact fit from failing on rounding.
    needed = math.ceil(reach + lift - 1e-6) + hold
    if needed <= steps:
        return
    limit = settings["station_budget"]["max_steps"]
    source = ("max_steps in configs/project/physical-transfer.json" if limit <= steps
              else "phase_seconds in configs/simulation/grasp.json")
    raise ValueError(f"This grasp cannot fit into the station budget. It needs at least {needed} control steps "
                     f"({math.ceil(reach)} to reach the target, {math.ceil(lift)} to lift it, {hold} to hold it) and the run "
                     f"has {steps}. Raise {source}, or place the target closer to the home pose.")
