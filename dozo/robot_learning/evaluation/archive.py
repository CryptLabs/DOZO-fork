"""Summarize the platform's recorded simulation outcomes and measured fields.

One observation is one visible run, addressed by its immutable run ID. The
archive scores trials with a known outcome and reports per-column
population statistics for the named simulator measurements.
"""

import math
from statistics import fmean, pstdev

MEASUREMENTS = (
    "native_control_steps", "decisions", "minimum_hold_lift_mm",
    "bilateral_hold_fraction", "table_contact_steps", "pair_delta_mm",
)
# Trials are comparable only under one protocol, one engine version and one state of the simulator code.
REVISIONS = ("grasp_config_revision", "engine", "simulator_revision")


def _outcome(row, result):
    """Return True, False or None. Only a simulator's native grader can score a trial."""
    if row["state"] != "finished" or result.get("error") or result.get("status") in ("runtime_error", "budget_censored"):
        return None
    if row["simulator"] == "robodojo":
        if row["preset"] == "preview" and row.get("method") != "Fixed-action replay":
            return None
        value = result.get("native_success")
        if result.get("valid_for_success_rate") is True and isinstance(value, bool):
            return value
    if row["simulator"] in {"isaac", "mujoco"} and row["task"] == "yellow_cube_grasp":
        return {"grasp_passed": True, "grasp_failed": False}.get(result.get("status"))
    return None


def _text(value):
    """External policies write their own results. A value that is no text cannot name a group."""
    return value if isinstance(value, str) and value else None


def experiment_record(row, result, method, partial=None):
    """Project native results to one exportable row, with absent measurements omitted.

    `partial` holds what a run without a result recorded about its model and conditions before it stopped.
    """
    partial = partial or {}
    measurements = {}
    for name in MEASUREMENTS:
        value = result.get(name)
        if type(value) in (int, float) and math.isfinite(value):
            measurements[name] = value
    # A run that stopped without a result still belongs to the model that its own files name.
    # Launch metadata may name a requested model even when it never ran.
    model = _text(result.get("model")) or _text(partial.get("model"))
    seed = result.get("seed")
    return dict(id=row["id"], simulator=row["simulator"], task=row["task"], method=method,
                model=model, state=row["state"],
                **{name: _text(result.get(name)) or _text(partial.get(name)) for name in REVISIONS},
                seed=seed if type(seed) is int else None,
                outcome=_outcome(row, result), measurements=measurements)


def _field_profile(name, records):
    values = [row["measurements"][name] for row in records if name in row["measurements"]]
    profile = dict(name=name, dtype="empty", count=len(values), missing=len(records) - len(values))
    if values:
        profile.update(dtype="int" if all(isinstance(value, int) for value in values) else "float",
                       minimum=min(values), maximum=max(values), mean=fmean(values), std=pstdev(values))
        unique = len(set(values))
        if unique <= 64:
            profile["unique"] = unique
    return profile


def _counts(records):
    scored = [row["outcome"] for row in records if row["outcome"] is not None]
    successes = sum(scored)
    return dict(runs=len(records), scored=len(scored), successes=successes,
                success_rate=successes / len(scored) if scored else None)


def _distinct_seeds(records):
    """Scored trials of one seed repeat one scene. None means that no scored trial recorded a seed."""
    return len({row["seed"] for row in records if row["outcome"] is not None and row["seed"] is not None}) or None


def summarize_records(records):
    """Use the same rows for cohort outcomes, column profiles, and CSV export."""
    groups = {}
    for row in records:
        key = (row["simulator"], row["task"], row["method"], row["model"] or "",
               *(row.get(name) or "" for name in REVISIONS))
        groups.setdefault(key, []).append(row)
    by_method = [dict(simulator=sim, task=task, method=method, model=model or None,
                      **{name: value or None for name, value in zip(REVISIONS, revisions)}, **_counts(rows),
                      seeds=_distinct_seeds(rows))
                 for (sim, task, method, model, *revisions), rows in sorted(groups.items())]
    return dict(**_counts(records), by_method=by_method, records=records,
                fields=[_field_profile(name, records) for name in MEASUREMENTS])
