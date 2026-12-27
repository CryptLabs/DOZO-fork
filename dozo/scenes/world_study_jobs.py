"""Supervise a simulation-only policy improvement campaign from a pinned native recording.

web/world_study_api.py lists, starts and cancels campaigns under /api/scenes/worlds/studies/jobs.
Each campaign keeps its job.json, frozen inputs and supervisor.log in
var/dozo/world-study-jobs/campaign-<id>/. Run as a module, this file is the detached worker that
launch() starts with the campaign's worker lock and the simulation GPU lease.
"""
import argparse
import fcntl
import hashlib
import json
import logging
import math
import os
from contextlib import ExitStack, nullcontext
from pathlib import Path
import re
import signal
import subprocess
import threading
import time
import uuid

from dozo.core import run_guard
from dozo.core.records import write_json
from dozo.data.native import open_native, plain_directory
from dozo.core.paths import CONFIG_DIR, PACKAGE_ROOT
from dozo.core.research_config import ConfigChanged
from dozo.scenes import runtime
from dozo.scenes.astra import PROFILE
from dozo.scenes.tasks import GraspYellowCube
from dozo.scenes.world_studies import publish, read_supporting, studies
from dozo.core.records import digest_json as digest
from dozo.training import gpu_devices

ACTIVE = {"starting", "running"}
JOB = re.compile(r"campaign-[a-f0-9]{32}")
STUDY_SOURCES = (("source_run","scene-run"),("scene_id","scene"),("transfer_scene_id","scene"))


def directory(root):
    """Return the folder that holds every campaign under ``root``."""
    return Path(root) / "var/dozo/world-study-jobs"


def status(folder):
    """Return a campaign's job record, marking it interrupted when its worker has exited.

    A live worker holds ``worker.lock``. When an active job's lock can be taken, the worker is
    gone, so the record is rewritten as interrupted and its trial evidence is kept.
    """
    with open_native(folder / "job.json") as stream:
        job = json.load(stream)
    if job["state"] in ACTIVE:
        with (folder / "worker.lock").open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return job
            # Reread under the lock: the worker may have finished between the two reads.
            job = json.loads((folder / "job.json").read_bytes())
            if job["state"] in ACTIVE:
                job.update(state="interrupted", message="The campaign worker stopped. The original trial evidence is retained.")
                write_json(folder / "job.json", job)
    return job


def _sources(item, identity):
    """Keep ownership and visibility inputs independent of the mutable stage record."""
    if item["id"] != identity or not all(isinstance(item[k], str) and item[k]
                                         for k in ("workspace", "recording", "scene_id")):
        raise ValueError("Invalid campaign sources.")
    if "transfer_scene_id" in item and not isinstance(item["transfer_scene_id"], str):
        raise ValueError("Invalid transfer scene.")
    return {k: item[k] for k in ("id", "workspace", "recording", "scene_id", "transfer_scene_id") if k in item}


def jobs(root, workspace, *, include_unowned=False):
    """List one workspace's campaigns. An administrator can inspect unowned rows in legacy.

    Only independent launch records can establish ownership of a damaged job. The caller still
    checks current access to the recording and both scenes, including for damaged rows.
    """
    records = []
    for folder in directory(root).glob("campaign-*"):
        if not JOB.fullmatch(folder.name) or not plain_directory(folder):
            continue
        try:
            item = status(folder)
            _sources(item, folder.name)
            if (type(item["created"]) not in (float, int) or not math.isfinite(item["created"]) or
                    not isinstance(item["state"], str) or not item["state"] or
                    any(k in item and item[k] is not None and not isinstance(item[k], str)
                        for k in ("stage", "message", "study"))):
                raise ValueError("Invalid campaign row.")
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError) as exc:
            logging.getLogger(__name__).warning("Cannot read campaign %s (%s)", folder.name, type(exc).__name__)
            try:
                with open_native(folder / "sources.json") as stream:
                    sources = _sources(json.load(stream), folder.name)
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                if not include_unowned:
                    continue
                sources = dict(id=folder.name, workspace=workspace, recording=None, scene_id=None)
            item = dict(sources, state="unreadable", created=None, stage="Unreadable record", study=None,
                        message="The campaign record cannot be read. Restore job.json from a backup.")
        if item["workspace"] == workspace:
            records.append(item)
    return sorted(records, key=lambda item: item["created"] or 0, reverse=True)


def _worker_running(base):
    """A worker holds its lock across every stage, even if its stage record is damaged."""
    for folder in base.glob("campaign-*"):
        if not JOB.fullmatch(folder.name) or not plain_directory(folder):
            continue
        try:
            with open_native(folder / "worker.lock") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except FileNotFoundError:
            continue
    return False


def _require_sources(scope, item, fields=STUDY_SOURCES):
    """Return the checked inputs so admission can verify their current grants after preflight."""
    sources = [(kind, item[field]) for field, kind in fields if item.get(field)]
    for kind, key in sources:
        scope.require(kind, key)
    return sources


def _control(root, scope, identity, plan, transfer):
    """Return a no-card study's profile and source grants to repeat its layouts and settings.

    ``identity`` names a published study or a finished or running campaign of the active workspace.
    ``world_skills.matched_effect`` compares the two commitments later. A difference that would make
    this comparison impossible is refused here, before the compute is spent.
    """
    if isinstance(identity, str) and JOB.fullmatch(identity):
        folder = directory(root) / identity
        item = status(folder)
        if item["workspace"] != scope.workspace:
            raise FileNotFoundError("Unknown campaign.")
        sources = _require_sources(scope, item, (("recording", "scene-run"), ("scene_id", "scene"),
                                                 ("transfer_scene_id", "scene")))
        if item["state"] not in ACTIVE | {"completed"}:
            raise ValueError("Choose a finished or running control study.")
        # The commit stage pins these inputs. A campaign that has just started has not reached it yet.
        profile = json.loads((folder / "world-learning.json").read_bytes())
        reference = digest(json.loads((folder / "reference-plan.json").read_bytes()))
        frozen = folder / "transfer-input.json"
        transferred = digest(json.loads(frozen.read_bytes())) if frozen.is_file() else None
        carded = (folder / "prior-skill.json").exists()
    elif isinstance(identity, str) and re.fullmatch(r"study-[a-f0-9]{64}", identity):
        study = studies(root, scope.workspace, identity)
        sources = _require_sources(scope, study)
        commitment = read_supporting(root, study, "commitment.json")
        profile, reference = commitment["profile"], commitment["reference_plan_sha256"]
        transferred, carded = commitment.get("transfer_input_sha256"), "prior_skill" in commitment
    else:
        raise ValueError("Choose a control study from this workspace.")
    if carded:
        raise ValueError("Choose a control study without a prior card.")
    if reference != digest(plan):
        raise ValueError("The control study must use the same demonstration recording.")
    if transferred != (digest(json.loads(json.dumps(transfer))) if transfer else None):
        raise ValueError("Use the same reconstructed scene and contact calibration as the control study.")
    return profile, sources


def launch(root, scope, recording, prior=None, transfer=None, control=None, *, ownership=nullcontext()):
    """Start a campaign from a completed MuJoCo yellow-cube demonstration and return its job record.

    ``scope`` is the request's ``workspace_scope.Scope``: the recording, its scene, a transfer
    scene and the prior study's runs and scenes must be visible in the active workspace
    (``scope.require`` raises ``ScopeDenied``). ``prior`` is the ID of a verified skill study in
    the same workspace. ``transfer`` is ``{"scene_id", "calibration_id"}`` naming a reconstructed
    scene and contact calibration to freeze for the integrated stage. ``control`` is the ID of a study
    or campaign without a card on the same recording. The new study then repeats its seed, layouts and
    settings, so that the held-out effect of the ``prior`` card can be compared. ``ownership`` rechecks the
    author's access. It is entered inside the launch lock, directly before the campaign is written.

    Only one campaign runs at a time, and it needs the simulation GPU lease; either conflict
    raises ``ConfigChanged``. Raises ValueError for invalid inputs, missing native environments or
    a vision agent that is not signed in. The wall-time deadline is ``campaign_timeout_s`` from the
    World transfer profile. Without a control, the learning seed derives from the campaign ID.
    """
    if not isinstance(recording, str) or not runtime.RUN_ID.fullmatch(recording):
        raise ValueError("Choose a native demonstration recording.")
    scope.require("scene-run", recording)
    source = runtime.run_folder(root, recording)
    job = runtime.status(source)
    scope.require("scene", job["scene_id"])
    sources = [("scene-run", recording), ("scene", job["scene_id"])]
    with open_native(source / "plan.json") as stream:
        plan = json.load(stream)
    if (job.get("id") != recording or plan.get("engine") != "mujoco" or plan.get("mode") != "demonstrate"
            or plan.get("settings", {}).get("task_id") != GraspYellowCube.id or job["state"] != "completed" or job["mode"] != "demonstrate" or job["task_id"] != GraspYellowCube.id
            or job["engine"] != "mujoco" or digest(plan) != job["plan_digest"]
            or plan["scene"]["id"] != job["scene_id"]):
        raise ValueError("Select a completed MuJoCo yellow-cube demonstration with its original scene plan.")
    frozen_transfer = None
    if transfer is not None:
        if not isinstance(transfer, dict) or set(transfer) != {"scene_id", "calibration_id"} or not all(
                isinstance(value, str) for value in transfer.values()):
            raise ValueError("Choose both a reconstructed scene and contact calibration.")
        from dozo.scenes.world_study_transfer import prepare
        frozen_transfer = prepare(root, scope, transfer["scene_id"], transfer["calibration_id"])
        sources.append(("scene", transfer["scene_id"]))
    card = None
    if prior is not None:
        if not isinstance(prior, str) or not re.fullmatch(r"study-[a-f0-9]{64}", prior):
            raise ValueError("Choose a published skill from this workspace.")
        study = studies(root, scope.workspace, prior)
        sources.extend(_require_sources(scope, study))
        card = study.get("card")
        if not card or card.get("status") != "verified":
            raise ValueError("Select a development-validated skill from this workspace.")
    repeated = None
    if control is not None:
        if card is None:
            raise ValueError("Select a validated skill to compare it with a no-card control study.")
        repeated, control_sources = _control(root, scope, control, plan, frozen_transfer)
        sources.extend(control_sources)
    cfg = json.loads((CONFIG_DIR / PROFILE).read_bytes())
    folder = directory(root)
    folder.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        guard = stack.enter_context((folder / "launch.lock").open("a"))
        fcntl.flock(guard, fcntl.LOCK_EX)
        if _worker_running(folder):
            raise ConfigChanged("A world learning campaign is already running.")
        logs = root / "logs"
        logs.mkdir(exist_ok=True)
        lease = stack.enter_context((logs / "simulation-gpu.lock").open("a"))
        try:
            gpu_devices.acquire_lease(lease)
        except BlockingIOError:
            raise ConfigChanged("The research GPU is reserved by another run.") from None
        index = gpu_devices.simulation_index()
        gpu, = gpu_devices.allocation(gpu_devices.inventory(refresh=True), [index], index, distributed=False)
        python = root / ".mujoco-venv/bin/python"
        if not all(p.is_file() for p in (python, root / ".openvla-venv/bin/python", root / "bin/codex")):
            raise ValueError("Install the native simulator, CUDA learner and vision agent on the Simulation Computer.")
        env = dict(os.environ, PYTHONPATH=str(PACKAGE_ROOT), CUDA_VISIBLE_DEVICES=gpu["uuid"])
        try:
            authenticated = subprocess.run([str(root / "bin/codex"), "login", "status"], env=env,
                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, timeout=10).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            authenticated = False
        if not authenticated:
            raise ValueError("Sign in to the vision agent as the research gateway service user, then retry.")
        stack.enter_context(ownership)
        for kind, key in dict.fromkeys(sources):
            scope.require(kind, key)
        identity = "campaign-" + uuid.uuid4().hex
        target = folder / identity
        target.mkdir(mode=0o700)
        now = time.time()
        item = {"id": identity, "state":"starting", "stage":"commit", "workspace":scope.workspace,
                "recording":recording, "scene_id":job["scene_id"], "created":now, "deadline":now+cfg["campaign_timeout_s"]}
        write_json(target / "reference-plan.json", plan)
        if frozen_transfer:
            item["transfer_scene_id"] = transfer["scene_id"]
            write_json(target / "transfer-input.json", frozen_transfer)
        if card:
            write_json(target / "prior-skill.json", card)
        if repeated:
            item["control_study"] = control
            profile = repeated
        else:
            profile = json.loads((CONFIG_DIR / "robot_learning/policies/agentic_robotics/world_learning/world-learning.json").read_bytes())
            profile["seed"] = int(hashlib.sha256(identity.encode()).hexdigest()[:8], 16)
        write_json(target / "world-learning.json", profile)
        # The worker inherits both locked file descriptions, so the worker lock and the GPU lease
        # stay held after this request closes its own copies.
        with (target / "worker.lock").open("a") as lock, (target / "supervisor.log").open("wb") as log:
            fcntl.flock(lock, fcntl.LOCK_EX)
            write_json(target / "sources.json", _sources(item, identity))
            write_json(target / "job.json", item)
            try:
                child = subprocess.Popen([str(python), "-m", "dozo.scenes.world_study_jobs", str(root), identity,
                                  str(lock.fileno()), str(lease.fileno())], pass_fds=(lock.fileno(), lease.fileno()), cwd=PACKAGE_ROOT,
                                 start_new_session=True, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                 env=env)
                # Reap the detached worker when it exits.
                threading.Thread(target=child.wait, daemon=True).start()
            except OSError:
                write_json(target / "job.json", dict(item, state="failed", message="Could not start the native worker."))
                raise
        return item


def stop(root, identity, scope, *, ownership=nullcontext()):
    """Request cancellation of a campaign in the caller's workspace and return its record.

    Unknown IDs and campaigns of another workspace raise FileNotFoundError; the recording and
    scenes must still be visible (``ScopeDenied``). Cancellation writes a ``cancel`` marker that
    the worker checks every second. ``ownership`` rechecks the author's access around that write.
    """
    if not JOB.fullmatch(identity):
        raise FileNotFoundError("Unknown campaign.")
    folder = directory(root) / identity
    with ownership:
        item = status(folder)
        if item["workspace"] != scope.workspace:
            raise FileNotFoundError("Unknown campaign.")
        scope.require("scene-run", item["recording"])
        scope.require("scene", item["scene_id"])
        if item.get("transfer_scene_id"):
            scope.require("scene", item["transfer_scene_id"])
        if item["state"] in ACTIVE:
            (folder / "cancel").touch()
    return item


def supervise(root, identity, lockfd, leasefd):
    """Run the campaign stages in the detached worker and record the outcome in job.json.

    Stages are commit, develop and heldout, plus integrated when a transfer scene was frozen.
    Each stage gets an independent guard that stops its entire process group on cancellation,
    timeout, stage exit or worker loss. Both leases remain held until cleanup. On success the worker
    publishes the study.
    ``lockfd`` and ``leasefd`` are the inherited worker lock and GPU lease; both are closed when the
    worker finishes.
    """
    folder = directory(root) / identity
    item = json.loads((folder / "job.json").read_bytes())
    try:
        stages = ["commit", "develop", "heldout"]
        if item.get("transfer_scene_id"):
            stages.append("integrated")
        for stage in stages:
            if (folder / "cancel").exists():
                item["state"] = "cancelled"
                raise RuntimeError("Campaign cancelled before the next stage.")
            item.update(state="running", stage=stage)
            write_json(folder / "job.json", item)
            cmd = [str(root/".mujoco-venv/bin/python"), "-m", "dozo.robot_learning.policies.agentic_robotics.world_learning.world_learning_campaign",
                   stage, str(folder), "--root", str(root), "--lease-fd", str(leasefd)]
            if stage == "integrated":
                cmd.extend(["--external-plans", str(folder / "sealed-cousins.json")])
            leases = (lockfd, leasefd)
            guard = run_guard.command_line(cmd, leases=leases, cancel=folder / "cancel", deadline=item["deadline"], grace_s=5)
            code = subprocess.run(guard, stdin=subprocess.DEVNULL, start_new_session=True, pass_fds=leases,
                                  cwd=PACKAGE_ROOT).returncode
            if code == run_guard.STOP_CODES["cancelled"] and (folder / "cancel").exists():
                item["state"] = "cancelled"
                raise RuntimeError("Campaign cancelled.")
            if code == run_guard.STOP_CODES["timeout"] and time.time() >= item["deadline"]:
                raise RuntimeError("The campaign reached its configured wall-time limit.")
            if code:
                # Keep the process-style negative status for a stage killed by a signal.
                if 128 < code < 128 + signal.NSIG:
                    code = 128 - code
                raise RuntimeError(f"The {stage} stage exited with status {code}.")
            if stage == "commit" and item.get("transfer_scene_id"):
                from dozo.scenes.world_study_transfer import write_plans
                write_plans(folder)
        study = publish(root, item["workspace"], folder, "Policy improvement · " + identity[-8:],
                        source_run=item["recording"], scene_id=item["scene_id"], transfer_scene_id=item.get("transfer_scene_id"))
        item.update(state="completed", stage="published", study=study)
    except Exception as exc:
        item.update(state="cancelled" if item["state"] == "cancelled" else "failed", message=str(exc))
    finally:
        write_json(folder / "job.json", item)
        os.close(leasefd)
        os.close(lockfd)


# Worker entry point used by launch(): the launch root, campaign ID and two inherited descriptors.
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("identity")
    parser.add_argument("lockfd", type=int)
    parser.add_argument("leasefd", type=int)
    args = parser.parse_args()
    if not JOB.fullmatch(args.identity):
        raise SystemExit("Invalid campaign ID.")
    supervise(args.root, args.identity, args.lockfd, args.leasefd)
