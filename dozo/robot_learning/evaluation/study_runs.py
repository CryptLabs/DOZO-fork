"""Admit, schedule and supervise runs of a registered study.

One run is one phase of one study. Its folder under ``var/dozo/studies/runs`` holds the
admitted request, the recipe's files, the captured log and ``job.json``. A detached
supervisor owns the run through a file lock, so a reader can tell a live run from one whose
process died. A completed run pins the SHA-256 of every file it produced. A later phase may
only consume a completed parent run of the same study and workspace, after rehashing it.

A run is ``waiting`` (admitted and pinned, not started), ``queued`` (handed to a supervisor
or a registered machine), ``running``, then ``completed``, ``failed`` or ``cancelled``.
Sweeps live as one JSON file each under ``var/dozo/studies/sweeps``. The ``live-runs-v1``,
``live-sweeps-v1`` and ``machine-assignments-v1`` directories beside them are rebuildable
indexes of candidate records; the native ``job.json`` or sweep file is always authoritative.
All times are seconds since the epoch.

Callers: ``web/study_api.py`` (``/api/studies/...``, which resolves the workspace and
requires editor access for writes), ``web/compute_api.py`` (the machine agent routes under
``/api/compute/agent/jobs``, the Jobs list and machine removal),
``study_cli`` and the RSI driver and line store. See ``study_records`` for run reads and writes. Functions that
take a workspace scope every read and write to it and answer ``KeyError`` for a run of
another workspace, so a caller cannot tell it from a missing one. Run as a module, this file
is the detached supervisor of one local run (see ``supervise``).
"""

import argparse
import base64
from collections import Counter
from contextlib import ExitStack, contextmanager, nullcontext
import fcntl
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from dozo.core.child_process import child_exit_code, signal_child_group, stop_child_group
from dozo.core.paths import PACKAGE_ROOT
from dozo.core.records import sync_directory, write_json
from dozo.core.research_config import ConfigChanged, settings_revision
from dozo.data.integrity import IntegrityError, check_object, file_hash
from dozo.data.native import open_native, regular
from dozo.robot_learning.evaluation import study_records, study_registry

logger = logging.getLogger(__name__)


def _prepare(root, workspace, body, *, owner=None, request_revision=None):
    """Check a launch request against the workspace's catalog. Returns what admission needs.

    A study a research component starts (``managed_by``) is admitted only through ``launch_managed``.
    Returns ``(entry, limits, catalog_revision, phase, resolved_params, chosen_parents, placement)``.
    Raises KeyError for an unknown study, ValueError for a malformed request, and ConfigChanged (from
    the catalog) when ``request_revision`` is not the current catalog revision.
    """
    studies, limits, revision = study_registry.catalog(root, workspace, expected_revision=request_revision)
    keys = {"study_id", "phase", "params", "parents", "placement", "queue"}
    if not isinstance(body, dict) or not {"study_id", "phase"} <= set(body) <= keys:
        raise ValueError("Send a study, a phase, and optionally parameters and parent runs.")
    entry = studies.get(body["study_id"]) if isinstance(body["study_id"], str) else None
    if entry is None:
        raise KeyError("Unknown study")
    if entry.get("managed_by") != (owner or {}).get("kind"):
        raise ValueError("This study is started by RSI." if "managed_by" in entry
                         else "Only a study a research component starts is launched for an owner.")
    phase = body["phase"]
    params = study_registry.resolve(entry, phase, body.get("params", {}), limits)
    needs = next(p for p in entry["phases"] if p["id"] == phase)["requires"]
    chosen = body.get("parents", {})
    if not isinstance(chosen, dict) or set(chosen) != set(needs):
        raise ValueError("Choose one completed run for each required phase: " + (", ".join(needs) or "none") + ".")
    placement = body.get("placement", "local")
    if not isinstance(placement, str) or not 1 <= len(placement) <= 64:
        raise ValueError("Choose where the run goes.")
    if type(body.get("queue", False)) is not bool:
        raise ValueError("Send queue as true or false.")
    return entry, limits, revision, phase, params, chosen, placement


def _revision_inputs(root, workspace, entry, phase, params, placement):
    """Pin each RSI revision this phase takes: ``({file name: bytes}, {parameter: {"revision", "sha256", "line"}})``.

    Each revision is read from the workspace's RSI store and becomes a read-only input file of the run.
    Raises ValueError when RSI is not installed, the run would leave the Simulation Computer, or a
    revision parameter is empty.
    """
    names = [p["name"] for p in study_registry.applicable(entry, phase) if p["type"] == study_registry.REVISION_TYPE]
    if not names:
        return {}, {}
    from dozo.core import research_components
    from dozo.robot_learning.rsi import store
    if not research_components.enabled(root, "rsi"):
        raise ValueError("RSI is not installed.")
    if placement != "local":
        raise ValueError("RSI inputs run on the Simulation Computer.")
    files, pinned = {}, {}
    for name in names:
        if params[name] == "":
            raise ValueError(f"Choose a revision for {name}.")
        content, digest, line = store.pin_revision(root, workspace, params[name])
        files[f"rsi-revision-{name}.json"] = content
        pinned[name] = {"revision": params[name], "sha256": digest, "line": line}
    return files, pinned


def _parents(root, workspace, entry, chosen):
    """Verify each chosen parent run and return ``(pins, folders)`` keyed by the required phase.

    A parent must be a completed run of the same study, phase and workspace whose pinned files still
    hash to their digests. ``pins`` goes into ``job.json``; ``folders`` (absolute paths) goes into the
    recipe's ``request.json``. Raises ValueError or IntegrityError otherwise.
    """
    parents, folders = {}, {}
    for needed, identity in chosen.items():
        try:
            folder, parent = study_records.get(root, workspace, identity)
        except KeyError:
            raise ValueError(f"The selected {needed} run is unavailable in this workspace.") from None
        if parent["study_id"] != entry["id"] or parent["phase"] != needed:
            raise ValueError(f"The selected run is not a {needed} run of this study.")
        parents[needed] = {"run_id": identity, "artifact_sha256": study_records.verify(folder, parent)}
        folders[needed] = str(folder.resolve())
    return parents, folders


def _create(root, workspace, actor, entry, limits, revision, phase, params, parents, parent_folders, placement,
            *, admitted_code, sweep=None, position=None, identity=None, owner=None, files=None, rsi_inputs=None):
    """Write a run that is admitted and pinned but not started. Pinned input files are in place before job.json.

    The folder is staged under a temporary name and renamed into place, so the run appears whole or not
    at all. Returns ``(folder, job)`` with the job in the ``waiting`` state. Raises FileExistsError when
    the identity is already taken.
    """
    identity = identity or "study-run-" + uuid.uuid4().hex
    target = study_records.run_folder(root, identity)
    pinned = study_registry.pure(entry)
    job = {"id": identity, "study_id": entry["id"], "title": entry["title"], "phase": phase, "params": params,
           "parents": parents, "workspace": workspace, "actor": actor, "state": study_records.WAITING, "reason": None,
           "message": "Waiting to start.", "exit_code": None, "created_at": time.time(), "started_at": None,
           "finished_at": None, "deadline": None, "registry_revision": revision,
           "entry_digest": study_registry.entry_digest(entry), "module": entry["module"],
           "needs_gpu": entry["needs_gpu"], "python": None, "code_revision": admitted_code,
           # Saved settings can change while a run waits. Both revisions are recorded; neither ends the run.
           "settings_revision": {"admitted": settings_revision(), "started": None},
           # The study as it was when the run was admitted: a later revision of a workspace study
           # changes neither this run nor what a rerun of it means.
           "study_source": entry.get("source", "release"), "study_revision": entry.get("revision"), "study_entry": pinned,
           "placement": placement, "sweep": sweep, "position": position,
           # The supervisor and later readers use the limits this run was admitted under.
           "limits": {key: limits[key] for key in ("max_report_bytes", "max_artifact_files", "log_tail_bytes")},
           "run_timeout_s": limits["run_timeout_s"], "artifact_sha256": None}
    if owner:
        job["owner"] = dict(owner)
    if owner or files:
        job["inputs_sha256"] = {name: hashlib.sha256(data).hexdigest() for name, data in (files or {}).items()}
    if rsi_inputs:
        job["rsi_inputs"] = rsi_inputs
    # Publish the inputs and waiting record together. An interrupted write must leave
    # the reserved name free for a retry with the same request ID.
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".admit-") as tmp:
        staged = Path(tmp)
        for name, data in sorted((files or {}).items()):
            fd = os.open(staged / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o444)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(fd)
        write_json(staged / "request.json", {"study_id": entry["id"], "phase": phase, "params": params,
                                            "parents": parent_folders, "seed_note": study_records.SEED_NOTE})
        job["request_sha256"] = file_hash(staged / "request.json")
        write_json(staged / "run-scope.json", {key: job[key] for key in ("id", "workspace", "study_id")})
        write_json(staged / "job.json", job)
        study_records._mark_candidate(target.parent.parent / "live-runs-v1" / identity)
        staged.rename(target)
        sync_directory(target.parent)
    return target, job


def _start(root, folder, job, place):
    """Start a waiting run where its placement allows, or raise ConfigChanged/ValueError and leave it waiting.

    Placement "local" runs on the Simulation Computer, a machine ID on that machine, and "spread" on the
    least busy registered machine that can take it, else on the Simulation Computer. The caller holds the
    launch lock. A run whose recipe sources changed since admission is closed as failed and returned.
    A remote run is marked ``queued`` with a deadline and waits for its machine's agent; a local run gets
    a detached supervisor process that inherits the run's ``worker.lock`` and, for a GPU study, the
    simulation GPU lease. Returns the updated job.
    """
    entry = job["study_entry"]
    expected = job.get("code_revision") or {}
    if expected.get("source") in ("checkout-runtime", "installed-runtime"):
        problem = ""
        try:
            observed = study_records.code_revision(job["module"]) or {}
        except ValueError as error:  # The recipe was removed, or its folder can no longer be pinned.
            observed, problem = {}, f" {error}"
        if expected["revision"] != observed.get("revision"):
            job.update(state="failed", reason="code_changed", execution_code_revision=observed, finished_at=time.time(),
                       message=f"The recipe sources changed after admission. Submit a new experiment.{problem}")
            study_records._save(folder, job)
            return job
    placement, remote = job.get("placement") or "local", None
    if placement != "local":
        try:
            if place is None:
                raise ValueError("Registered machines are unavailable on this Simulation Computer.")
            remote = place(entry, "auto" if placement == "spread" else placement)
        except ValueError:
            if placement != "spread":
                raise
    now = time.time()
    if remote is not None:
        job.update(state="queued", message=None, started_at=None, deadline=now + job["run_timeout_s"], python=None,
                   remote={"machine": remote["machine"], "silence_s": remote["silence_s"], "assigned_at": now, "reported_at": None})
        study_records._save(folder, job)
        return job
    python = study_records.interpreter(root)
    if not os.access(python, os.X_OK):
        raise ValueError("The study interpreter is not installed on this Simulation Computer.")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        filter(None, (str(PACKAGE_ROOT), os.environ.get("PYTHONPATH")))), PYTHONUNBUFFERED="1")
    with ExitStack() as stack:
        lease = None
        if entry["needs_gpu"]:
            # Simulation runs and other GPU work share this lease on the simulation card. The supervisor
            # and the recipe inherit the descriptor, so the lease lasts until the recipe's process group ends.
            from dozo.training import gpu_devices
            (root / "logs").mkdir(exist_ok=True)
            lease = stack.enter_context((root / "logs/simulation-gpu.lock").open("a"))
            try:
                gpu_devices.acquire_lease(lease)
            except BlockingIOError:
                raise ConfigChanged("The research GPU is reserved by another run.") from None
            index = gpu_devices.simulation_index()
            gpu, = gpu_devices.allocation(gpu_devices.inventory(refresh=True), [index], index, distributed=False)
            env["CUDA_VISIBLE_DEVICES"] = gpu["uuid"]
        else:
            # A CPU study must not wait for, or disturb, a card another job is using.
            env["CUDA_VISIBLE_DEVICES"] = ""
        job.update(state="queued", message=None, deadline=now + job["run_timeout_s"], python=str(python))
        with (folder / "worker.lock").open("a") as lock, (folder / "supervisor.log").open("wb") as log:
            # Take worker.lock before writing "queued", so status() never sees an active run with a free lock.
            fcntl.flock(lock, fcntl.LOCK_EX)
            study_records._save(folder, job)
            fds = (lock.fileno(),) + ((lease.fileno(),) if lease else ())
            try:
                child = subprocess.Popen(
                    [sys.executable, "-m", "dozo.robot_learning.evaluation.study_runs", str(root), job["id"],
                     *map(str, fds)], pass_fds=fds, cwd=PACKAGE_ROOT, start_new_session=True,
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env)
                # Reap the detached supervisor when it exits so it does not linger as a zombie.
                threading.Thread(target=child.wait, daemon=True).start()
            except OSError:
                job.update(state="failed", reason="launch_failed", finished_at=time.time(),
                           message="Could not start the study supervisor.")
                study_records._save(folder, job)
                raise
    return job


def _start_problem(error):
    """What a waiting run says about an error that is no ordinary refusal."""
    return f"Waiting: could not start ({type(error).__name__})."


def _keep_waiting(folder, message):
    """State on a waiting run why it did not start. Returns whether the reason is new.

    The record is read again, because a start that failed halfway has already changed its own copy.
    """
    job = study_records._read(folder)
    if job["state"] != study_records.WAITING or job.get("message") == message:
        return False
    job["message"] = message
    study_records._save(folder, job)
    return True


@contextmanager
def _launch_lock(root, stop=None):
    """Hold ``launch.lock``, which serializes admission, dispatch, sweep control and cancellation.

    Yields True once held. With a ``stop`` event the lock is polled every 0.1 s and the context yields
    False without the lock if ``stop`` is set first, so a stopping dispatcher never blocks.
    """
    base = study_records.directory(root)
    base.mkdir(parents=True, exist_ok=True)
    with (base / "launch.lock").open("a") as guard:
        if stop is None:
            fcntl.flock(guard, fcntl.LOCK_EX)
        else:
            while not stop.is_set():
                try:
                    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    stop.wait(0.1)
            else:
                yield False
                return
        yield True


def _standalone_active(root, workspace, study_id):
    """Active runs of a study in a workspace that count toward ``max_active_runs_per_study``.

    Runs of a sweep or of an owning component have their own limits and are not counted.
    """
    return sum(1 for _, row in _live_records(root)
               if row["workspace"] == workspace and row["study_id"] == study_id
               and row["state"] in study_records.ACTIVE and not row.get("sweep") and not row.get("owner"))


def _owner_active(root, workspace, kind):
    """Active runs a research component of ``kind`` owns in a workspace, checked against its cap."""
    return sum(1 for _, row in _live_records(root, owner_kind=kind)
               if row["workspace"] == workspace and row["state"] in study_records.ACTIVE)


def launch(root, workspace, actor, body, place=None, *, request_revision=None, ownership=nullcontext()):
    """Admit one phase of a study for ``POST /api/studies/runs`` and ``study_cli launch``.

    ``body`` holds ``study_id``, ``phase`` and optional ``params``, ``parents`` (``{phase: run ID}``),
    ``placement``, ``queue`` and ``request_id``. A repeated ``request_id`` from the same workspace and
    actor with the same request returns the run it already admitted; with a different request it raises
    ConfigChanged. ``request_revision`` is the catalog revision the client reviewed (None from the CLI).
    ``ownership`` is the gateway's workspace write grant, held while the run is first published. The
    caller has already checked editor access. Returns the run record (see ``_launch``).
    """
    from dozo.core.submissions import submit
    if not isinstance(body, dict):
        raise ValueError("Send a study request object.")
    body = dict(body)
    key = body.pop("request_id", None)
    return submit(root, "study-run-", workspace, actor, key, [body, request_revision], lambda i: study_records.run_folder(root, i),
                  study_records.status, lambda i: _launch(root, workspace, actor, body, place, i, ownership=ownership,
                                            request_revision=request_revision))


class ExecutionChanged(ConfigChanged):
    """A managed run no longer has the source revision accepted by its owner."""


def recover_managed(root, workspace, actor, key, study_id, phase, kind, line, generation):
    """Look up the exact RSI attempt, including a publication interrupted before the handoff.

    Returns the run admitted under request ID ``key``, or None when no run was published for it.
    Raises IntegrityError when the reserved run belongs to another line or generation, and
    ConfigChanged when it does not match its reservation.
    """
    from dozo.core.submissions import published

    def original_request(folder):
        job = study_records._read(folder)
        params = {"line": line, "generation": generation, "input_sha256": job["inputs_sha256"]["input.json"]}
        owner = {"kind": kind, "line": line}
        if (job["study_id"] != study_id or job["phase"] != phase or job["params"] != params
                or any(job["owner"].get(k) != v for k, v in owner.items())):
            raise IntegrityError("The reserved study run belongs to a different generation.")
        body = {"study_id": study_id, "phase": phase, "params": params, "placement": "local"}
        return job, [body, None, owner, job["inputs_sha256"]]

    return published(root, "study-run-", workspace, actor, key, lambda i: study_records.run_folder(root, i), original_request)


def launch_managed(root, workspace, actor, body, owner, files, place=None, *, request_revision=None,
                   expected_code=None, ownership=nullcontext()):
    """Admit a run of a study a research component starts. Internal: no HTTP route reaches it.

    `owner = {"kind", "line", "cap"}`: `kind` is the study's `managed_by`, and at most `cap` runs of that kind
    are active per workspace. A run beyond the cap, or one that cannot start now, waits for the dispatcher.
    Owned runs never count toward `max_active_runs_per_study`, nor standalone runs toward a cap. `files` maps
    plain names to bytes; each is written read-only into the run folder before the run can start and pinned
    in `inputs_sha256`, and a run whose input changed before it closed fails with `input_changed`. The run
    is placed on the Simulation Computer. `body["request_id"]` is required: a repeated ID with the same request returns
    the same run, so an owner that crashes between admitting a run and recording it finds that run again.
    The ownership context validates and holds the owner under the launch lock through publication.
    """
    from dozo.core.submissions import submit
    if not isinstance(body, dict):
        raise ValueError("Send a study request object.")
    if (not isinstance(owner, dict) or set(owner) != {"kind", "line", "cap"} or not isinstance(owner["kind"], str)
            or not isinstance(owner["line"], str) or not 0 < len(owner["line"]) <= 128
            or type(owner["cap"]) is not int or owner["cap"] < 1):
        raise ValueError("An owned run needs its owner's kind, line and a cap of at least 1.")
    if not isinstance(files, dict) or any(not isinstance(name, str) or not study_records.INPUT_NAME.fullmatch(name) or name in study_records.RESERVED
                                          or not isinstance(data, bytes) for name, data in files.items()):
        raise ValueError("Input files are bytes under plain names that the platform and recipes do not write.")
    if not isinstance(body.get("request_id"), str):
        raise ValueError("An owned run needs a request ID, so a repeated admission returns the same run.")
    body = {**body, "placement": "local"}
    key = body.pop("request_id", None)
    # The cap schedules the run; it is not part of what the request asks for.
    request = [body, request_revision, {"kind": owner["kind"], "line": owner["line"]},
               {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}]
    return submit(root, "study-run-", workspace, actor, key, request, lambda i: study_records.run_folder(root, i), study_records.status,
                  lambda i: _launch(root, workspace, actor, body, place, i, dict(owner), dict(files),
                                    request_revision=request_revision, expected_code=expected_code, ownership=ownership))


def _launch(root, workspace, actor, body, place, identity, owner=None, files=None, *, ownership=nullcontext(),
            request_revision=None, expected_code=None):
    """Admit one phase. Returns the run; a started run's supervisor runs detached.

    `body["placement"]` is "local" (default), "spread" or a registered machine's ID, resolved by
    `place(entry, choice)`. With `body["queue"]` true a run that cannot start now waits instead of being
    refused, and the dispatcher starts it when its study and placement have room. An owned run always waits.
    Without `queue`, a busy study raises ConfigChanged, and a run that `_start` could not start for any
    reason is removed before that error is raised. Raises ExecutionChanged when `expected_code` no
    longer matches the recipe sources.
    """
    root = Path(root)
    entry, limits, revision, phase, params, chosen, placement = _prepare(
        root, workspace, body, owner=owner, request_revision=request_revision)
    pinned_files, rsi_inputs = _revision_inputs(root, workspace, entry, phase, params, placement)
    files = {**(files or {}), **pinned_files}
    queue = body.get("queue", False) or owner is not None
    with _launch_lock(root):
        parents, parent_folders = _parents(root, workspace, entry, chosen)
        busy = (_owner_active(root, workspace, owner["kind"]) >= owner["cap"] if owner
                else _standalone_active(root, workspace, entry["id"]) >= limits["max_active_runs_per_study"])
        if busy and not queue:
            raise ConfigChanged("This study already has an active run in the workspace. Wait for it, cancel it, or queue this run.")
        admitted_code = study_records.code_revision(entry["module"])
        if expected_code is not None and expected_code.get("revision") != (admitted_code or {}).get("revision"):
            raise ExecutionChanged("The study code changed during admission.")
        with ownership, study_registry.admission(root, workspace, request_revision):
            folder, job = _create(root, workspace, actor, entry, limits, revision, phase, params, parents, parent_folders,
                                  placement, admitted_code=admitted_code, identity=identity, owner=owner, files=files, rsi_inputs=rsi_inputs)
        if busy:
            job["message"] = (f"Waiting for another {owner['kind'].upper()} run in this workspace to end." if owner
                              else "Waiting for the active run of this study to end.")
            study_records._save(folder, job)
            return job
        try:
            return _start(root, folder, job, place)
        except BaseException as error:
            if queue and isinstance(error, (ConfigChanged, ValueError)):
                job["message"] = f"Waiting: {error}"
                study_records._save(folder, job)
                return job
            if queue and isinstance(error, Exception) and _keep_waiting(folder, _start_problem(error)):
                logger.exception("Study run %s could not start", job["id"])
                return study_records._read(folder)
            if not queue and (job["state"] == study_records.WAITING or study_records._read(folder)["state"] == study_records.WAITING):
                # Never started, and the caller sees the error: the dispatcher must not start it later.
                shutil.rmtree(folder, ignore_errors=True)
            raise


# Run by the study interpreter with the module, the package root and the revision the gateway found.
SAME_SOURCES = """
import sys
from dozo.core.execution_revision import execution_revision
try:
    found = (execution_revision(sys.argv[2], sys.argv[1]) or {}).get("revision")
except ValueError as error:
    sys.exit(str(error))
if found != sys.argv[3]:
    sys.exit("The gateway and the study interpreter find different files for this module, so every run would end as "
             "code_changed. Install the module in one folder that both have on their Python path.")
"""


def check_module(root, module, timeout=30):
    """Checks for registering a recipe: it imports with the Simulation Computer's study interpreter, its entry
    point accepts the platform's arguments, and the gateway finds the same source files, so a run can pin them.
    The module is code an administrator installed; nothing new is fetched.

    Each check runs the interpreter with the GPU hidden and stops after ``timeout`` seconds. Returns
    ``{"module", "interpreter", "ok", "checks": [{"label", "ok", "detail"}]}`` where ``detail`` holds up to
    the last 600 characters of output from a failed check. Raises ValueError for a name that is not a
    dotted Python identifier. Serves the registry's ``check`` action, which requires editor access."""
    if not isinstance(module, str) or not module or len(module) > 200 or not all(part.isidentifier() for part in module.split(".")):
        raise ValueError("Name an importable module, for example my_package.my_study.")
    python = study_records.interpreter(root)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, (str(PACKAGE_ROOT), os.environ.get("PYTHONPATH")))),
               CUDA_VISIBLE_DEVICES="", PYTHONDONTWRITEBYTECODE="1")
    def run(args):
        try:
            done = subprocess.run([str(python), *args], capture_output=True, text=True, timeout=timeout, env=env,
                                  cwd=PACKAGE_ROOT, stdin=subprocess.DEVNULL)
            return done.returncode, (done.stdout + done.stderr)[-600:]
        except subprocess.TimeoutExpired:
            return None, f"No answer within {timeout} s."
        except OSError as error:
            return None, str(error)
    imported, output = run(["-c", "import importlib, sys; importlib.import_module(sys.argv[1])", module])
    checks = [{"label": "Module imports on the Simulation Computer", "ok": imported == 0, "detail": None if imported == 0 else output.strip()}]
    if imported == 0:
        code, output = run(["-m", module, "--help"])
        accepts = code == 0 and all(flag in output for flag in ("--phase", "--out", "--request"))
        checks.append({"label": "Entry point accepts --phase --out --request", "ok": accepts,
                       "detail": None if accepts else (output.strip() or "The help text names none of the three arguments.")})
        try:
            revision = (study_records.code_revision(module) or {}).get("revision")
            code, output = run(["-c", SAME_SOURCES, module, str(PACKAGE_ROOT), str(revision)])
            pinned, problem = code == 0, output.strip()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            pinned, problem = False, str(error)
        checks.append({"label": "Gateway and study interpreter find the same source files", "ok": pinned,
                       "detail": None if pinned else problem})
    return {"module": module, "interpreter": str(python), "ok": all(c["ok"] for c in checks), "checks": checks}


# Sweeps --------------------------------------------------------------------------------------------------
# A sweep admits one waiting run per combination of the values to vary. Each run is ordinary: its own
# parameters, parents, placement and pinned files. The dispatcher starts them in order, at most
# `max_parallel` at a time, and stops the sweep after `stop_after_failures` failed runs.

def create_sweep(root, workspace, actor, body, place=None, *, request_revision=None, ownership=nullcontext()):
    """Admit a sweep for ``POST /api/studies/sweeps``. Returns its detail (see ``sweep_detail``).

    ``body`` is a launch request plus ``vary`` (``{parameter: [values]}``), ``max_parallel`` (1 to 16)
    and ``stop_after_failures`` (0 means never), and an optional ``request_id``. A repeated request ID
    with the same request returns the existing sweep unless its admission was interrupted, which raises
    ConfigChanged. The caller has already checked editor access and the catalog revision.
    """
    from dozo.core.submissions import submit
    if not isinstance(body, dict):
        raise ValueError("Send a sweep request object.")
    body = dict(body)
    key = body.pop("request_id", None)

    def replay(path):
        sweep = study_records.sweep_detail(root, workspace, path.stem)
        if sweep["state"] == "preparing" or sweep.get("admission_interrupted"):
            raise ConfigChanged("Sweep admission was interrupted. Start a new sweep.")
        return sweep

    return submit(root, "study-sweep-", workspace, actor, key, [body, request_revision],
                  lambda i: study_records._sweep_path(root, i), replay,
                  lambda i: _create_sweep(root, workspace, actor, body, place, i, ownership, request_revision), record_name="")


def _create_sweep(root, workspace, actor, body, place, identity, ownership, request_revision):
    """Admit every combination of `vary` as a waiting run, then let the dispatcher start what fits."""
    root = Path(root)
    extra = {"vary", "max_parallel", "stop_after_failures"}
    base = {k: v for k, v in body.items() if k not in extra}
    entry, limits, revision, phase, _, chosen, placement = _prepare(
        root, workspace, base, request_revision=request_revision)
    vary, parallel, stop = body.get("vary"), body.get("max_parallel", 1), body.get("stop_after_failures", 0)
    declared = {p["name"]: p for p in study_registry.applicable(entry, phase)}
    if any(p["type"] == study_registry.REVISION_TYPE for p in declared.values()):
        raise ValueError("A sweep cannot take an RSI revision. Launch each run on its own.")
    if not isinstance(vary, dict) or not vary or any(name not in declared for name in vary):
        raise ValueError("Choose at least one parameter of this phase to vary.")
    if any(not isinstance(values, list) or not values or len(set(map(json.dumps, values))) != len(values) for values in vary.values()):
        raise ValueError("Give each varied parameter a list of distinct values.")
    if type(parallel) is not int or not 1 <= parallel <= 16 or type(stop) is not int or not 0 <= stop <= limits["max_sweep_runs"]:
        raise ValueError("Runs at once is 1 to 16; stop after 0 (never) or more failures.")
    count = math.prod(len(values) for values in vary.values())
    if count > limits["max_sweep_runs"]:
        raise ValueError(f"A sweep starts at most {limits['max_sweep_runs']} runs; this one would start {count}.")
    combos = [{}]
    for name, values in vary.items():
        combos = [{**c, name: v} for c in combos for v in values]
    fixed = body.get("params", {})
    if not isinstance(fixed, dict) or set(fixed) & set(vary):
        raise ValueError("A parameter is either fixed or varied.")
    resolved = [study_registry.resolve(entry, phase, {**fixed, **combo}, limits) for combo in combos]
    identity = identity or "study-sweep-" + uuid.uuid4().hex
    with _launch_lock(root):
        parents, parent_folders = _parents(root, workspace, entry, chosen)
        admitted_code = study_records.code_revision(entry["module"])
        ids = ["study-run-" + uuid.uuid4().hex for _ in resolved]
        sweep = {"id": identity, "workspace": workspace, "actor": actor, "study_id": entry["id"], "title": entry["title"],
                 "phase": phase, "fixed": fixed, "vary": vary, "placement": placement, "max_parallel": parallel,
                 "stop_after_failures": stop, "state": "preparing", "created_at": time.time(), "runs": ids,
                 "message": None}
        study_records.sweep_directory(root).mkdir(parents=True, exist_ok=True)
        path = study_records._sweep_path(root, identity)
        # The preparing record protects the workspace while we pin the individual runs.
        with ownership, study_registry.admission(root, workspace, request_revision):
            study_records._save_sweep(root, path, sweep)
        for position, (run_id, params) in enumerate(zip(ids, resolved), 1):
            _create(root, workspace, actor, entry, limits, revision, phase, params, parents, parent_folders,
                    placement, admitted_code=admitted_code, sweep=identity, position=position, identity=run_id)
        sweep["state"] = "running"
        study_records._save_sweep(root, path, sweep)
    dispatch(root, lambda _workspace: place, workspace=workspace)
    return study_records.sweep_detail(root, workspace, identity)


def control_sweep(root, workspace, identity, action, *, ownership=nullcontext()):
    """pause · resume · cancel (the runs that have not started) · stop (also cancel the running ones).

    Pause keeps waiting runs from starting; runs already active continue. Both cancel and stop end the
    sweep as ``cancelled``. ``ownership`` rechecks the operator's access inside the launch lock, as in
    ``launch``. Returns the sweep detail. Raises KeyError for a sweep of another workspace and
    ConfigChanged while admission is unfinished or after the sweep has ended.
    """
    if action not in ("pause", "resume", "cancel", "stop"):
        raise ValueError("Pause, resume, cancel or stop a sweep.")
    with _launch_lock(root), ownership:
        sweep = study_records._read_sweep(root, identity)
        if sweep["workspace"] != workspace:
            raise KeyError("Unknown sweep")
        if sweep["state"] == "preparing":
            raise ConfigChanged("Sweep admission was interrupted. Wait for the dispatcher to close it.")
        if sweep["state"] in ("completed", "cancelled", "stopped"):
            raise ConfigChanged("This sweep has ended.")
        if action in ("pause", "resume"):
            sweep["state"] = "paused" if action == "pause" else "running"
        else:
            _end_sweep(root, sweep, "cancelled", "Cancelled by an operator.", stop_running=action == "stop")
        study_records._save_sweep(root, study_records._sweep_path(root, identity), sweep)
    return study_records.sweep_detail(root, workspace, identity)


def _end_sweep(root, sweep, state, message, stop_running=False):
    """Cancel the sweep's waiting runs (and active ones with ``stop_running``) and mark it ended in memory.

    The caller holds the launch lock and saves the sweep record.
    """
    for run_id in sweep["runs"]:
        try:
            folder = study_records.run_folder(Path(root), run_id)
            job = study_records.status(folder)
        except (OSError, ValueError, KeyError, IntegrityError):
            continue
        if job["state"] == study_records.WAITING or stop_running and job["state"] in study_records.ACTIVE:
            _cancel_run(folder, job, message)
    sweep.update(state=state, message=message, ended_at=time.time())


def dispatch(root, placer=None, *, reconcile=False, stop=None, owner_kind=None, workspace=None):
    """Start waiting runs, oldest first, while their sweep or study has room. Returns the started run IDs.

    `placer(workspace)` returns that workspace's `place(entry, choice)`, or None without registered machines.
    With `owner_kind`, only waiting runs that owner kind started are considered, sweeps are left as they are,
    and no other run is started or rewritten: a component's shell command can start its own runs on a host
    whose gateway places the others.

    The gateway's dispatcher thread calls this when the live-run index changes, when woken by a write and
    on a short retry cadence, with ``reconcile`` set periodically to rebuild the indexes from the native
    records. ``stop`` makes a shutting-down dispatcher return early without the lock. ``workspace`` limits
    the pass to one workspace's waiting runs, as when a sweep has just been admitted. A run that cannot
    start keeps waiting with the reason in its message, and the runs behind it are still tried. Sweeps that
    reach their failure limit or finish are settled in the same pass.
    """
    root, started = Path(root), []
    with _launch_lock(root, stop) as locked:
        if not locked:
            return started
        active_sweeps = {} if owner_kind else _live_sweeps(root, reconcile, stop)
        if stop is not None and stop.is_set():
            return started
        waiting = []
        standalone, sweep_counts, owned = Counter(), Counter(), Counter()
        for source, row in _live_records(root, reconcile=reconcile, stop=stop, owner_kind=owner_kind):
            # Older native writers and a restored run directory may predate the assignment index.
            if row["state"] in study_records.ACTIVE and (row.get("remote") or {}).get("machine"):
                study_records._mark_assignment(source, row["remote"]["machine"])
            if row["state"] == study_records.WAITING:
                waiting.append(row)
            elif row["state"] in study_records.ACTIVE:
                if row.get("sweep"):
                    sweep_counts[row["sweep"]] += 1
                elif row.get("owner"):
                    owned[row["workspace"], row["owner"]["kind"]] += 1
                else:
                    standalone[row["workspace"], row["study_id"]] += 1
        # A failure observed during the scan can free a slot and reach the stop limit together.
        _settle_sweeps(root, active_sweeps, stop_only=True)
        waiting.sort(key=lambda row: (row["created_at"], row.get("position") or 0))
        limits = study_registry.registry()[1]
        # What refuses one run of a study at a placement refuses the others of this pass too. Asking again for
        # each run hashes all sources and reads every record while launches and cancels wait for the lock.
        refused = {}
        for job in waiting:
            # Immediate sweep admission supplies only the submitting workspace's placement rules.
            if workspace is not None and job["workspace"] != workspace:
                continue
            if stop is not None and stop.is_set():
                return started
            folder, sweep_id, owner = study_records.run_folder(root, job["id"]), job.get("sweep"), job.get("owner")
            if sweep_id:
                sweep = active_sweeps.get(sweep_id)
                if not sweep or sweep["state"] != "running" or sweep_counts[sweep_id] >= sweep["max_parallel"]:
                    continue
            elif owner:
                if not study_registry.listed(root, job.get("study_entry") or {}):
                    # The component that owns the run is switched off: a queued generation must not start.
                    message = "Waiting: the research component that starts this study is switched off."
                    if job.get("message") != message:
                        job["message"] = message
                        study_records._save(folder, job)
                    continue
                if owned[job["workspace"], owner["kind"]] >= owner["cap"]:
                    continue
            elif standalone[job["workspace"], job["study_id"]] >= limits["max_active_runs_per_study"]:
                continue
            choice = job["workspace"], job["study_id"], job.get("entry_digest"), job.get("placement")
            try:
                if choice in refused:
                    raise ConfigChanged(refused[choice])
                updated = _start(root, folder, job, placer(job["workspace"]) if placer else None)
                if updated["state"] in study_records.ACTIVE:
                    started.append(job["id"])
                    if sweep_id:
                        sweep_counts[sweep_id] += 1
                    elif owner:
                        owned[job["workspace"], owner["kind"]] += 1
                    else:
                        standalone[job["workspace"], job["study_id"]] += 1
                elif sweep_id and updated["state"] == "failed":
                    _settle_sweeps(root, {sweep_id: sweep}, stop_only=True)
            except Exception as error:  # One run must not hold up the runs behind it, whichever workspace they are of.
                refusal = isinstance(error, (ConfigChanged, ValueError))
                if refusal or isinstance(error, subprocess.SubprocessError):  # A slow git call is slow for each run.
                    refused[choice] = str(error) if refusal else _start_problem(error).removeprefix("Waiting: ")
                try:
                    told = _keep_waiting(folder, f"Waiting: {error}" if refusal else _start_problem(error)) and not refusal
                except (OSError, ValueError):
                    told = True
                if told or job["state"] == "failed":
                    logger.exception("Study run %s could not start", job["id"])
                if job["state"] == "failed":
                    break  # This computer cannot start a supervisor now. Do not spend the other waiting runs on it.
        if stop is None or not stop.is_set():
            _settle_sweeps(root, active_sweeps)
    return started


def _live_sweeps(root, reconcile, stop):
    """Read each current sweep once under launch.lock. Periodically recover legacy and restored files."""
    folder = study_records.sweep_directory(root)
    base = folder.parent / "live-sweeps-v1"
    ready = base / "initialized"
    rebuild = reconcile or not ready.is_file()
    if rebuild:
        study_records._index_directory(base)
    files = folder.glob("study-sweep-*.json") if rebuild else base.glob("study-sweep-*")
    active = {}
    for file in files:
        if stop is not None and stop.is_set():
            return active
        identity = file.stem if rebuild else file.name
        if not study_records.SWEEP_ID.fullmatch(identity):
            continue
        marker = base / identity
        try:
            sweep = study_records._read_sweep(root, identity)
        except KeyError:
            marker.unlink(missing_ok=True)
            continue
        except (OSError, ValueError):
            continue
        # Admission and dispatch share launch.lock. A preparing sweep here lost its writer.
        if sweep.get("state") == "preparing":
            sweep["admission_interrupted"] = True
            _end_sweep(root, sweep, "cancelled", "Sweep admission was interrupted before any run started.")
            study_records._save_sweep(root, study_records._sweep_path(root, identity), sweep)
        elif sweep.get("state") in ("running", "paused"):
            if rebuild:
                study_records._mark_candidate(marker)
            active[identity] = sweep
        elif not rebuild or marker.exists():
            marker.unlink(missing_ok=True)
    if rebuild and not ready.is_file():
        write_json(ready, {"version": 1})
    return active


def _settle_sweeps(root, active, stop_only=False):
    """Settle active sweeps under launch.lock, reusing the sweep records from this dispatch.

    A sweep ends only when each of its runs has ended or was deleted. A run whose record cannot be read now
    may still be waiting, so its sweep stays open and says so.
    """
    for identity, sweep in active.items():
        if sweep["state"] not in ("running", "paused") or stop_only and not sweep["stop_after_failures"]:
            continue
        states = [_state(root, r) for r in sweep["runs"]]
        failed = states.count("failed")
        if sweep["stop_after_failures"] and failed >= sweep["stop_after_failures"] and study_records.WAITING in states:
            _end_sweep(root, sweep, "stopped", f"Stopped after {failed} failed run{'s' if failed != 1 else ''}.")
        elif stop_only:
            continue
        elif all(s in study_records.ENDED or s == study_records.DELETED for s in states):
            sweep.update(state="completed", message=None, ended_at=time.time())
        else:
            unread = [run_id for run_id, s in zip(sweep["runs"], states) if s is None]
            message = f"Waiting for the record of {unread[0]}, which cannot be read." if unread else None
            if sweep.get("message") == message:
                continue
            if unread:
                logger.warning("Sweep %s stays open: cannot read %s", identity, ", ".join(unread))
            sweep["message"] = message
        study_records._save_sweep(root, study_records._sweep_path(root, identity), sweep)


def _state(root, run_id):
    """The polled state of a run, DELETED when it has no record, or None when its record is unreadable."""
    try:
        return study_records.status(study_records.run_folder(Path(root), run_id))["state"]
    except FileNotFoundError:
        return study_records.DELETED
    except (OSError, ValueError, KeyError, IntegrityError):
        return None


def live_managed_ids(root, workspace, kind, line):
    """Find an owner's live runs under the launch lock held by cancellation."""
    return {job["id"] for _, job in _live_records(root, owner_kind=kind)
            if job["workspace"] == workspace and job["owner"]["line"] == line}


@contextmanager
def cancellation(root, workspace):
    """Reserve dispatch before a cancellation takes workspace authority or an owning line lock.

    Yields ``stop(identity)``, which cancels a run of ``workspace`` (KeyError for another workspace's run)
    while the launch lock keeps the dispatcher from starting it in between.
    """
    def stop(identity):
        folder, job = study_records.get(root, workspace, identity)
        return _cancel_run(folder, job, "Cancelled before the recipe started.")

    with _launch_lock(root):
        yield stop


def cancel(root, workspace, identity):
    """Cancel one run of ``workspace`` for ``POST /api/studies/runs/<run>/cancel`` and ``study_cli cancel``.

    Returns the run record. A waiting run, or a remote run its machine has not taken, closes at once; an
    active run gets a ``cancel`` request that its supervisor or machine acts on. Raises KeyError for a run
    of another workspace. The HTTP caller checks editor access and refuses runs RSI owns.
    """
    with cancellation(root, workspace) as stop:
        return stop(identity)


def _cancel_run(folder, job, message):
    """Request cancellation through the ``cancel`` file and close the run here when nothing else would."""
    if job["state"] in study_records.ACTIVE:
        (folder / "cancel").touch()
    if job["state"] == study_records.WAITING or job["state"] == "queued" and job.get("remote"):
        # No supervisor watches a run that has not started or still waits for its machine: close it here.
        with (folder / "remote.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            job = study_records._read(folder)
            if job["state"] in ("queued", study_records.WAITING):
                job.update(state="cancelled", reason="cancelled", finished_at=time.time(), message=message)
                study_records._save(folder, job)
    return job


def _close(folder, job, returncode):
    """Record how a finished recipe ended: its exit status, then its report, then its pinned files.

    Updates ``job`` in memory; the caller saves it. Only a zero exit with a valid report, sealable files
    and unchanged pinned inputs completes the run. Raises IntegrityError from ``seal``.
    """
    job["exit_code"] = returncode
    if returncode:
        job.update(state="failed", reason="exit_code", message=f"The recipe exited with status {returncode}.")
        return
    report, problem = study_records.read_report(folder, job)
    if report is None:
        job.update(state="failed", reason="invalid_report", message=problem or "The recipe exited without writing report.json.")
        return
    pinned = study_records.seal(folder, job["limits"]["max_artifact_files"])
    changed = sorted(name for name, digest in (job.get("inputs_sha256") or {}).items() if pinned.get(name) != digest)
    if changed:
        job.update(state="failed", reason="input_changed", message=f"A pinned input changed before the run closed: {changed[0]}.")
        return
    job.update(state="completed", reason="completed", artifact_sha256=pinned)


# Remote runs ---------------------------------------------------------------------------------------------
# A run placed on a registered machine has no local supervisor. Its machine's agent starts it, reports
# progress and log, uploads every file it produced with its digest and states the exit status. The
# gateway then closes it with the same report validation and file pinning as a local run.

def _owned(root, machine, identity):
    """``(folder, job)`` of a run placed on ``machine``; KeyError for any other run, so an agent reaches only its own."""
    folder = study_records.run_folder(Path(root), identity)
    if not regular(folder / "job.json"):
        raise KeyError("Unknown study run")
    job = study_records._read(folder)
    if (job.get("remote") or {}).get("machine") != machine:
        raise KeyError("Unknown study run")
    return folder, job


def _live_records(root, *, reconcile=False, stop=None, owner_kind=None):
    """Under the launch lock, repair from native records once and then verify only live candidates.

    Yields ``(folder, job)`` for waiting and active runs. A rebuild (``reconcile`` or a missing
    ``initialized`` marker) scans every run; afterward only the markers in ``live-runs-v1`` are read, and
    a marker whose run has ended or vanished is removed. A filtered rebuild (``owner_kind``) never marks the
    index ready, because it did not visit every run.
    """
    base = study_records.directory(root).parent / "live-runs-v1"
    ready = base / "initialized"
    if reconcile or not ready.is_file():
        study_records._index_directory(base)
        for folder, job in study_records.run_records(root, owner_kind=owner_kind):
            if stop is not None and stop.is_set():
                return  # The incomplete rebuild cannot publish its ready record.
            marker = base / folder.name
            if job["state"] == study_records.WAITING or job["state"] in study_records.ACTIVE:
                study_records._mark_candidate(marker)
                yield folder, job
            elif marker.exists():
                marker.unlink(missing_ok=True)
        if owner_kind is None and not ready.is_file():
            write_json(ready, {"version": 1})
        return
    for marker in base.glob("study-run-*"):
        if stop is not None and stop.is_set():
            return
        if not study_records.RUN_ID.fullmatch(marker.name):
            continue
        try:
            folder = study_records.run_folder(root, marker.name)
            if owner_kind is not None and (study_records._read(folder).get("owner") or {}).get("kind") != owner_kind:
                continue
            job = study_records.status(folder)
        except FileNotFoundError:
            marker.unlink(missing_ok=True)
            continue
        except (OSError, ValueError, KeyError, IntegrityError):
            continue
        if job["state"] == study_records.WAITING or job["state"] in study_records.ACTIVE:
            yield folder, job
        else:
            marker.unlink(missing_ok=True)


def _initialize_assignments(root):
    """Build the per-machine assignment index from the native records once, under the launch lock.

    Returns the index directory. Later writers keep it current through ``_save``.
    """
    base = study_records.directory(root).parent / "machine-assignments-v1"
    ready = base / "initialized"
    if not ready.is_file():
        with _launch_lock(root):
            if not ready.is_file():
                study_records._index_directory(base)
                for folder, job in study_records.run_records(root):
                    machine = (job.get("remote") or {}).get("machine")
                    if machine and job["state"] in study_records.ACTIVE:
                        study_records._mark_assignment(folder, machine)
                write_json(ready, {"version": 1})
    return base


def _discard_stale_assignment(folder, machine, marker):
    """Remove ``machine``'s marker for a run that is gone, ended or placed elsewhere."""
    # A queued writer publishes the hint while holding launch.lock. Do not drop its in-flight hint.
    with (folder.parent / "launch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        try:
            job = study_records._read(folder)
        except FileNotFoundError:
            marker.unlink(missing_ok=True)
            return
        if job["state"] not in study_records.ACTIVE or (job.get("remote") or {}).get("machine") != machine:
            marker.unlink(missing_ok=True)


def remote_assignments(root, machine):
    """Read this machine's candidates; the native run, deadline, cancellation and owner remain authoritative.

    Returns the IDs of queued runs placed on ``machine`` that no one has asked to cancel, in ID order.
    The agent's heartbeat (``POST /api/compute/agent/heartbeat``) lists them; ``machine`` is the ID its key
    authenticated. Each candidate is checked for timeout and silence first, and stale markers are removed.
    """
    base = _initialize_assignments(root) / hashlib.sha256(machine.encode()).hexdigest()
    out = []
    for marker in sorted(base.glob("study-run-*")):
        if not study_records.RUN_ID.fullmatch(marker.name):
            continue
        try:
            folder = study_records.run_folder(root, marker.name)
            if not regular(folder / "job.json"):
                _discard_stale_assignment(folder, machine, marker)
                continue
            job = study_records._remote_liveness(folder, machine)
            if (job.get("remote") or {}).get("machine") != machine or job["state"] not in study_records.ACTIVE:
                _discard_stale_assignment(folder, machine, marker)
            elif job["state"] == "queued" and not (folder / "cancel").exists():
                out.append(job["id"])
        except (OSError, ValueError, KeyError, IntegrityError):
            continue
    return out


def remote_removed(root, machine):
    """Revoked credentials can never deliver again. Release the removed machine's active reservations.

    Called by Compute after an administrator removes a machine. Every active run placed on it, in any
    workspace, fails with ``machine_removed``, also one whose launch chose the machine just before.
    """
    with _launch_lock(root):
        pass  # A launch chooses its machine and saves the run under this lock. Later ones no longer find the machine.
    for row in study_records.runs(root, None):
        if row["state"] not in study_records.ACTIVE or (row.get("remote") or {}).get("machine") != machine:
            continue
        folder, _ = _owned(root, machine, row["id"])
        with (folder / "remote.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            job = study_records._read(folder)
            if job["state"] in study_records.ACTIVE:
                job.update(state="failed", reason="machine_removed", finished_at=time.time(),
                           message="The machine was removed. Remote execution and any undelivered files are unconfirmed.")
                study_records._save(folder, job)


def _tail_reserve(job):
    """Bytes at the end of a remote log the agent keeps when the log exceeds MAX_REMOTE_LOG."""
    return min(job["limits"]["log_tail_bytes"], study_records.MAX_REMOTE_LOG // 2)


def remote_start(root, machine, identity, claim=None, gpu_timing=False):
    """The agent takes a queued run. Returns what it needs to run the registered recipe.

    Serves ``POST /api/compute/agent/jobs/<run>/start``. ``claim`` (32 hex digits) opts into outbox
    delivery: a later start with the same claim on a running run is a replay and returns the same spec,
    so an agent that restarted can resume delivery. The spec names the module, phase, parameters,
    deadline (seconds since the epoch) and remaining ``timeout_s``, the parent runs' pinned files and the
    log limits. Raises KeyError for a run not placed on ``machine``, ValueError for a malformed claim,
    and ConfigChanged when the run is no longer queued or was cancelled (which closes it).
    """
    folder, _ = _owned(root, machine, identity)
    with (folder / "remote.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        job = study_records._read(folder)
        if claim is not None and (not isinstance(claim, str) or not re.fullmatch(r"[0-9a-f]{32}", claim)):
            raise ValueError("Invalid delivery claim.")
        replay = claim and job["state"] == "running" and claim == job["remote"].get("delivery_claim")
        if job["state"] != "queued" and not replay:
            raise ConfigChanged("This run is no longer waiting for a machine.")
        if (folder / "cancel").exists():
            job.update(state="cancelled", reason="cancelled", finished_at=time.time(), message="Cancelled before the recipe started.")
            study_records._save(folder, job)
            raise ConfigChanged("This run was cancelled before it started.")
        now = time.time()
        if not replay:
            job.update(state="running", started_at=now)
            if claim and gpu_timing is True and job["needs_gpu"]:
                # An empty receipt means the agent is preparing inputs or waiting for a card.
                job["remote"]["gpu_lease"] = {}
        if claim:
            job["remote"]["delivery_claim"] = claim
        job["remote"]["reported_at"] = now
        study_records._save(folder, job)
    return {"id": identity, "delivery": "outbox-v1" if claim else None, "gpu_timing": "gpu_lease" in job["remote"],
            "max_log_bytes": study_records.MAX_REMOTE_LOG,
            "log_tail_reserve": _tail_reserve(job), "module": job["module"], "phase": job["phase"], "params": job["params"], "needs_gpu": job["needs_gpu"],
            "gpu_memory_gb": (job.get("study_entry") or {}).get("gpu_memory_gb"),
            "deadline": job["deadline"], "timeout_s": max(0.0, job["deadline"] - now), "seed_note": study_records.SEED_NOTE, "study_id": job["study_id"],
            "admitted_code": job.get("code_revision"), "pinned_bundle": job["remote"].get("code_sha256"),
            "parents": {phase: {"run_id": p["run_id"], "files": p["artifact_sha256"]} for phase, p in job["parents"].items()}}


def remote_code(root, machine, identity, sha, settings=None):
    """Bind dispatch to the archive before any recipe receives it; replay must use that same archive.

    ``sha`` is the SHA-256 of the code bundle Compute built for the run. Returns the bound digest, which
    is the first one recorded when a digest was already bound. ``settings`` is the revision of the research
    settings in that bundle, which the recipe reads on the machine.
    """
    folder, _ = _owned(root, machine, identity)
    with (folder / "remote.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        job = study_records._read(folder)
        previous = job["remote"].get("code_sha256")
        if previous:
            return previous
        job["remote"]["code_sha256"] = sha
        if job.get("settings_revision"):
            job["settings_revision"]["started"] = settings
        study_records._save(folder, job)
        return sha


def remote_parent_file(root, machine, identity, phase, name):
    """A pinned file of one of the run's parents, rehashed before it is sent.

    Returns ``(path, sha256)``; the HTTP caller streams the file through a verified copy that checks the
    digest. Raises KeyError unless the run is placed on ``machine`` and ``name`` is pinned by its parent
    for ``phase``.
    """
    folder, job = _owned(root, machine, identity)
    parent = job["parents"].get(phase)
    if not parent or name not in parent["artifact_sha256"]:
        raise KeyError(name)
    parent_folder = study_records.run_folder(Path(root), parent["run_id"])
    return parent_folder / name, parent["artifact_sha256"][name]


def _record_gpu_lease(job, timing, now):
    """Translate the agent's monotonic measurements into gateway time without sharing wall clocks."""
    prior = job["remote"].get("gpu_lease")
    if (prior is None or not isinstance(timing, dict) or "remaining_s" not in timing
            or set(timing) - {"remaining_s", "held_s"}
            or any(type(t) not in (int, float) or not 0 <= t <= now for t in timing.values())):
        raise ValueError("Invalid GPU reservation timing.")
    start = job["deadline"] - timing["remaining_s"]
    if start < job["started_at"] - .001 or start > now + .001:
        raise ValueError("GPU reservation starts outside the assignment.")
    lease = {"start": start}
    if "held_s" in timing:
        lease["end"] = start + timing["held_s"]
        if lease["end"] > now + .001:
            raise ValueError("GPU reservation ends in the future.")
    if any(lease.get(key) != value for key, value in prior.items()):
        raise ConfigChanged("GPU reservation timing differs from the previous report.")
    job["remote"]["gpu_lease"] = lease


def remote_report(root, machine, identity, progress=None, log=None, offset=None, log_b64=None, gpu_lease=None):
    """Append or confirm the same log bytes at their native byte offset.

    Serves ``POST /api/compute/agent/jobs/<run>/report``. Either ``offset`` with ``log_b64`` (at most
    1 MiB per block; bytes already stored at that offset must match, so a retried block is idempotent) or
    a legacy ``log`` string appended as UTF-8. ``progress`` replaces ``progress.json``. Each report renews
    the machine's liveness. Returns ``{"stop": bool, "reason"?, "log_offset"?}``: ``stop`` asks the agent to
    end the recipe because of cancellation, the deadline or a run that already ended. Raises ValueError
    for a malformed or oversized block and ConfigChanged when the bytes disagree with the stored log.
    """
    folder, _ = _owned(root, machine, identity)
    with (folder / "remote.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        job = study_records._read(folder)
        if job["state"] != "running":
            return {"stop": True, "reason": job.get("reason") or job["state"]}
        if gpu_lease is not None:
            _record_gpu_lease(job, gpu_lease, time.time())
        if offset is not None or log_b64 is not None:
            if type(offset) is not int or not 0 <= offset <= study_records.MAX_REMOTE_LOG or not isinstance(log_b64, str) or log is not None:
                raise ValueError("Send a byte offset and base64 log bytes.")
            data = base64.b64decode(log_b64, validate=True)
            if len(data) > 1 << 20 or offset + len(data) > study_records.MAX_REMOTE_LOG:
                raise ValueError("Log block exceeds its limit.")
            with (folder / "log.txt").open("a+b") as stream:
                # Compare any bytes already stored at offset, then append only the new suffix. A gap
                # (offset past the end) is refused, so the stored log never has holes.
                end = stream.tell()
                stream.seek(offset)
                overlap = min(len(data), end - offset)
                if overlap < 0 or stream.read(overlap) != data[:overlap]:
                    raise ConfigChanged("Remote log offset or bytes disagree.")
                if overlap < len(data):
                    stream.write(data[overlap:])
                    stream.flush()
                    os.fsync(stream.fileno())
        elif isinstance(log, str) and log:
            with (folder / "log.txt").open("ab") as stream:
                stream.write(log.encode("utf-8", "replace")[:max(0, min(1 << 20, study_records.MAX_REMOTE_LOG - stream.tell()))])
        if isinstance(progress, dict):
            write_json(folder / "progress.json", progress)
        job["remote"]["reported_at"] = time.time()
        # A report from a machine marked offline clears the "waiting to reconnect" message.
        if job["remote"].pop("connection", None) == "offline":
            job["message"] = ""
        study_records._save(folder, job)
        reason = "cancelled" if (folder / "cancel").exists() else "timeout" if time.time() >= job["deadline"] else None
        reply = {"stop": bool(reason), **({"reason": reason} if reason else {})}
        if offset is not None:
            reply["log_offset"] = offset + len(data)
        return reply


def remote_file(root, machine, identity, name, stream, length, expected, max_bytes):
    """Verify the body before publishing once or acknowledging an identical retry.

    Serves ``PUT /api/compute/agent/jobs/<run>/files/<name>``. Reads exactly ``length`` bytes (at most
    ``max_bytes``) from ``stream`` and requires their SHA-256 to equal ``expected``. ``name`` is a relative
    path that stays inside the run folder and is not a platform file. A repeat upload with the same
    contents succeeds without writing; different contents raise ConfigChanged. Raises IntegrityError for a
    short or corrupted body or when the run would exceed its file limit, and ConfigChanged unless the run
    is running.
    """
    folder, job = _owned(root, machine, identity)
    if job["state"] != "running":
        raise ConfigChanged("This run is not running.")
    if not isinstance(name, str) or not study_records.NAME.fullmatch(name) or name in study_records.PRIVATE or name == "request.json" or ".." in name.split("/"):
        raise ValueError("Use a plain relative file name.")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected) or not 0 <= length <= max_bytes:
        raise ValueError("Send the file's SHA-256 and a size within the limit.")
    target = folder / name
    if target.parent.resolve() != folder.resolve() and folder.resolve() not in target.parent.resolve().parents:
        raise ValueError("Use a plain relative file name.")
    # Keep an incomplete upload outside the evidence directory so finish can never seal a partial file.
    with tempfile.NamedTemporaryFile(dir=folder.parent) as partial:
        digest, remaining = hashlib.sha256(), length
        while remaining:
            block = stream.read(min(remaining, 1 << 20))
            if not block:
                break
            digest.update(block)
            partial.write(block)
            remaining -= len(block)
        if remaining or digest.hexdigest() != expected:
            raise IntegrityError(f"{name} did not arrive intact.")
        partial.flush()
        os.fsync(partial.fileno())
        # Recheck the state under remote.lock: the run may have closed while the body was streaming.
        with (folder / "remote.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            job = study_records._read(folder)
            if job["state"] != "running":
                raise ConfigChanged("This run is not running.")
            if target.exists() or target.is_symlink():
                if not regular(target) or target.stat().st_size != length or file_hash(target) != expected:
                    raise ConfigChanged(f"{name} already has different contents.")
                return
            if sum(1 for p in folder.rglob("*") if p.is_file() and p.name not in study_records.PRIVATE) >= job["limits"]["max_artifact_files"]:
                raise IntegrityError(f"The recipe left more than {job['limits']['max_artifact_files']} files.")
            target.parent.mkdir(parents=True, exist_ok=True)
            # A hard link publishes the verified bytes under their final name in one step.
            os.link(partial.name, target)
            parent = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)


def remote_finish(root, machine, identity, exit_code, stopped=None, problem=None, artifacts=None, runtime=None, log_bytes=None):
    """Close once after verifying all expected outputs. Replays return the same receipt.

    Serves ``POST /api/compute/agent/jobs/<run>/finish`` and closes a run whose code bundle could not be
    built. ``stopped`` is "cancelled" or "timeout" when the agent stopped the recipe on request, or when the
    time limit passed before the recipe started. ``problem`` is the agent's own failure. With ``artifacts``
    (``{name: sha256}``) the uploaded files must match the manifest exactly, ``log_bytes`` (the original log
    size) must match what was stored up to MAX_REMOTE_LOG, and ``runtime`` must name the dispatched code
    bundle; the receipt is the SHA-256 of this request. A run that is no longer running is returned as is,
    unless a different manifest is sent, which raises ConfigChanged. Otherwise the run is closed like a local
    one and the job is returned.
    """
    folder, _ = _owned(root, machine, identity)
    if log_bytes is not None and (artifacts is None or type(log_bytes) is not int or not 0 <= log_bytes < 2**53):
        raise ValueError("Send the original log byte count with the delivery manifest.")
    if artifacts is not None:
        if not isinstance(artifacts, dict) or any(not isinstance(h, str) or not re.fullmatch(r"[0-9a-f]{64}", h)
                                                  for h in artifacts.values()):
            raise ValueError("Send an artifact digest map.")
        if runtime is not None:
            if (not isinstance(runtime, dict) or set(runtime) != {"code_sha256", "python", "os", "kernel", "architecture", "dependencies"}
                    or not re.fullmatch(r"[0-9a-f]{64}", str(runtime["code_sha256"]))
                    or any(not isinstance(runtime[k], str) or len(runtime[k]) > 128 for k in ("python", "os", "kernel", "architecture"))
                    or not isinstance(runtime["dependencies"], dict) or len(runtime["dependencies"]) > 32
                    or any(not isinstance(v, str) or len(k) > 80 or len(v) > 128 for k, v in runtime["dependencies"].items())):
                raise ValueError("Invalid remote runtime record.")
        payload = dict(run_id=identity, exit_code=exit_code, stopped=stopped, problem=problem, artifacts=artifacts, runtime=runtime)
        if log_bytes is not None:
            payload["log_bytes"] = log_bytes
        receipt = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with (folder / "remote.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        job = study_records._read(folder)
        if job["state"] != "running":
            if artifacts is not None and job["remote"].get("delivery_receipt") != receipt:
                raise ConfigChanged("A different result already closed this run.")
            return job
        if artifacts is not None:
            if log_bytes is not None:
                path = folder / "log.txt"
                stored = path.stat().st_size if regular(path) else 0
                if stored != min(log_bytes, study_records.MAX_REMOTE_LOG):
                    raise ConfigChanged("Received log length does not match the delivery manifest.")
                job["remote"]["log_capture"] = {"original_bytes": log_bytes, "stored_bytes": stored,
                                               "truncated": stored < log_bytes,
                                               "tail_bytes": _tail_reserve(job) if stored < log_bytes else 0}
            actual = study_records.seal(folder, job["limits"]["max_artifact_files"])
            for platform_file in ("request.json", "progress.json"):
                actual.pop(platform_file, None)
            if actual != artifacts:
                raise ConfigChanged("Received files do not match the delivery manifest.")
            if runtime is not None:
                if runtime["code_sha256"] != job["remote"].get("code_sha256"):
                    raise ConfigChanged("The executed code bundle differs from the dispatched one.")
                job["remote"]["runtime"] = runtime
            job["remote"]["delivery_receipt"] = receipt
        try:
            if stopped == "cancelled" or (folder / "cancel").exists():
                job.update(state="cancelled", reason="cancelled", message="Cancelled by an operator.")
            elif stopped == "timeout":
                limit = "The run reached the configured wall-time limit."
                job.update(state="failed", reason="timeout", message=f"{limit} {problem}" if problem else limit)
            elif problem or type(exit_code) is not int:
                job.update(state="failed", reason="supervisor_error", message=problem or "The machine did not report an exit status.")
            else:
                _close(folder, job, exit_code)
        except Exception as exc:
            job.update(state="failed", reason="supervisor_error", message=str(exc) or type(exc).__name__)
        job["finished_at"] = time.time()
        study_records._save(folder, job)
        return job


def _save_final(folder, job):
    """Write the record that closes a run, again after each pause in FINAL_RETRY_S while the write fails."""
    for pause in (*study_records.FINAL_RETRY_S, None):
        try:
            return study_records._save(folder, job)
        except OSError as error:
            if pause is None or isinstance(error, FileNotFoundError):  # A run whose folder was removed has no record.
                raise
            logger.warning("Study run %s: cannot write its final record (%s). Trying again in %g s.", job["id"], error, pause)
            time.sleep(pause)


def _changed_input(root, folder, job):
    """Say which input of a run differs from admission, or None. A run can wait for days before it starts.

    Covers the pinned input files, ``request.json`` (runs admitted before its digest was kept are not
    checked) and every pinned file of each parent run.
    """
    pinned = sorted((job.get("inputs_sha256") or {}).items())
    if job.get("request_sha256"):
        pinned.append(("request.json", job["request_sha256"]))
    for name, digest in pinned:
        try:
            check_object(folder / name, digest, 8 << 20)
        except IntegrityError:
            return f"A pinned input changed before the recipe started: {name}."
    for phase, parent in (job.get("parents") or {}).items():
        try:
            study_records.verify(study_records.run_folder(Path(root), parent["run_id"]), {**parent, "id": parent["run_id"], "state": "completed"})
        except IntegrityError as error:
            return f"The {phase} parent changed before the recipe started. {error}"
    return None


def supervise(root, identity, lockfd, leasefd=None):
    """Run the recipe of an admitted job and close the job with what actually happened.

    Runs in the detached supervisor process ``_start`` launches. ``lockfd`` is the inherited descriptor
    that holds the run's ``worker.lock`` and ``leasefd`` the simulation GPU lease, if any; both pass on to
    the recipe guard and are closed when the run is recorded. Pinned inputs and parent files are rehashed before
    the recipe starts. The recipe runs under ``recipe_guard`` in its own process group with ``--phase``, ``--out``
    (the run folder) and ``--request``. Every outcome, including an exception here, ends in a terminal
    record with ``finished_at``.
    """
    folder = study_records.run_folder(Path(root), identity)
    job = json.loads((folder / "job.json").read_bytes())
    child = None
    try:
        if (folder / "cancel").exists():
            job.update(state="cancelled", reason="cancelled", message="Cancelled before the recipe started.")
            return
        changed = _changed_input(root, folder, job)
        if changed:
            job.update(state="failed", reason="input_changed", message=changed)
            return
        if time.time() >= job["deadline"]:  # Large parent files take a while to verify.
            job.update(state="failed", reason="timeout",
                       message="The run reached the configured wall-time limit before its recipe started.")
            return
        job.update(state="running", started_at=time.time(), supervisor_pid=os.getpid())
        study_records._save(folder, job)
        with (folder / "log.txt").open("ab") as log:
            child = subprocess.Popen(
                [job["python"], "-m", "dozo.robot_learning.evaluation.recipe_guard", str(os.getpid()), str(folder),
                 "-m", job["module"], "--phase", job["phase"], "--out", str(folder),
                 "--request", str(folder / "request.json")],
                cwd=PACKAGE_ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True, pass_fds=(lockfd, leasefd) if leasefd is not None else (lockfd,))
            # Poll every 0.2 s for an operator's cancel request and the admitted wall-time deadline.
            while child_exit_code(child.pid, block=False) is None:
                if (folder / "cancel").exists():
                    stop_child_group(child)
                    job.update(state="cancelled", reason="cancelled", message="Cancelled by an operator.")
                    return
                if time.time() >= job["deadline"]:
                    stop_child_group(child)
                    job.update(state="failed", reason="timeout",
                               message="The run reached the configured wall-time limit.")
                    return
                time.sleep(0.2)
        # Keep the leader unreaped until its whole process group has received cleanup.
        signal_child_group(child.pid, signal.SIGKILL)
        _close(folder, job, child.wait())
    except Exception as exc:  # The job record must always state why a run ended.
        if child is not None and child.returncode is None:
            stop_child_group(child)
        job.update(state="failed", reason="supervisor_error", message=str(exc) or type(exc).__name__)
    finally:
        # The recipe guard records the interpreter and resolved sources; a source change overrides any result.
        environment = folder / ".runtime-environment"
        if regular(environment):
            with open_native(environment) as stream:
                job["runtime_environment"] = json.load(stream)
            if job.get("settings_revision"):
                job["settings_revision"]["started"] = job["runtime_environment"].get("settings_revision")
            if job["runtime_environment"].get("code_changed"):
                job.update(state="failed", reason="code_changed", message="The executing interpreter resolved different recipe sources.")
        job["finished_at"] = time.time()
        _save_final(folder, job)
        if leasefd is not None:
            os.close(leasefd)
        os.close(lockfd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("identity")
    parser.add_argument("lockfd", type=int)
    parser.add_argument("leasefd", type=int, nargs="?")
    args = parser.parse_args()
    if not study_records.RUN_ID.fullmatch(args.identity):
        raise SystemExit("Invalid study run ID.")
    supervise(args.root, args.identity, args.lockfd, args.leasefd)
