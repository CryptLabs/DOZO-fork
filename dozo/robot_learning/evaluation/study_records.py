"""Read, verify and publish study runs, notes and sweep records.

The native records in var/dozo/studies/runs and sweeps own workspace identity, launch
inputs and evidence hashes. Live-run, sweep and assignment markers are rebuildable
indexes. A status read can close an abandoned local run or a stale remote assignment.
Readers do not need to import the scheduler or launch a supervisor.
"""
import fcntl
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import sys
import time

from dozo.core import notifications
from dozo.core.paths import PACKAGE_ROOT
from dozo.core.records import write_json
from dozo.core.research_config import ConfigChanged
from dozo.data.integrity import IntegrityError, file_hash
from dozo.data.native import native_directory, open_native, plain_directory, regular
from dozo.robot_learning.evaluation import study_registry

RUN_ID = re.compile(r"study-run-[0-9a-f]{32}")
# A run in ACTIVE holds a slot of its study, sweep or owner cap; ENDED states are final.
ACTIVE = {"queued", "running"}
ENDED = {"completed", "failed", "cancelled"}
# Files the platform writes itself. The log can receive output until the process group is gone.
PRIVATE = {"run-scope.json", ".runtime-environment", "job.json", "log.txt", "supervisor.log", "worker.lock", "remote.lock", "cancel", "notes.json"}
WAITING = "waiting"  # Admitted, with its parameters and parents pinned, but not started: it waits for room.
DELETED = "deleted"  # Not a stored state: a sweep names the run, but its record is gone.
SWEEP_ID = re.compile(r"study-sweep-[0-9a-f]{32}")
TAG = re.compile(r"[a-z0-9][a-z0-9_-]{0,23}")  # A run tag: a lowercase word of at most 24 characters.
# A file a recipe may leave: relative path segments that never start with a dot, so ".." and hidden files fail.
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*")
INPUT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")  # An owner's input file: one plain name.
RESERVED = PRIVATE | {"request.json", "progress.json", "report.json"}  # Names the platform or every recipe writes.
MAX_REMOTE_LOG = 64 << 20  # Bytes of log.txt a remote run may deliver (64 MiB).
# Seconds between attempts to write the record that closes a run. A result must not be lost to a full disk
# that somebody is already clearing, so the supervisor keeps the run open for about five minutes.
FINAL_RETRY_S = (1, 5, 15, 30, 60, 60, 60, 60)
INTERPRETER_ENV = "DOZO_STUDY_PYTHON"  # Development override for the recipe interpreter.
SEED_NOTE = "Seeds are study parameters. The platform adds no randomness of its own."


def directory(root):
    """The folder that holds one subfolder per study run under the installation ``root``."""
    return Path(root) / "var/dozo/studies/runs"


def run_folder(root, identity):
    """The folder of run ``identity``, which need not exist yet.

    Raises KeyError for a value that is not a study run ID, so a request path never names another
    directory, and IntegrityError when the run folder is a symbolic link. Applies no workspace rule.
    """
    if not isinstance(identity, str) or not RUN_ID.fullmatch(identity):
        raise KeyError("Unknown study run")
    folder = directory(root) / identity
    if folder.is_symlink():
        raise IntegrityError("Invalid study run directory")
    return folder


def interpreter(root):
    """The Python that runs a recipe on the Simulation Computer.

    In order: the ``DOZO_STUDY_PYTHON`` development override, the installation's simulator venv
    (``.mujoco-venv``), or the interpreter running this module. The path is not checked to be executable.
    """
    override = os.environ.get(INTERPRETER_ENV)
    if override:
        return Path(override)
    native = Path(root) / ".mujoco-venv/bin/python"
    return native if native.is_file() else Path(sys.executable)


def code_revision(module=None):
    """The source revision of the installed ``dozo`` package plus the recipe ``module``'s package, or None.

    Admission records it on the run; a run whose revision changes before it starts fails with ``code_changed``.
    Raises ValueError when the sources of ``module`` cannot be found or pinned.
    """
    from dozo.core.execution_revision import execution_revision
    return execution_revision(PACKAGE_ROOT, module)


def _read(folder):
    """Read ``job.json`` without following a symbolic link. Raises OSError or ValueError when unreadable."""
    with open_native(folder / "job.json") as stream:
        try:
            return json.load(stream)
        except RecursionError as exc:
            raise ValueError("The study run record is nested too deeply.") from exc


def phase_title(job):
    """The display title of the run's phase from its pinned study entry, else the phase ID, else "study"."""
    phases =(job.get("study_entry") or {}).get("phases") or []
    return next((p.get("title") for p in phases if p.get("id") == job.get("phase")), None) or job.get("phase") or "study"


def _save(folder, job):
    """Write a run's record. A run that ends outside a sweep is announced once; its sweep announces the others.

    The live-run marker is published before ``job.json`` while the run is waiting or active, and removed
    after a terminal state is written, so a crash can only leave an extra candidate for the dispatcher.
    The notification goes to the run's workspace and links to the run on the Studies page.
    """
    live = folder.parent.parent / "live-runs-v1" / folder.name
    if job["state"] in ACTIVE or job["state"] == WAITING:
        _mark_candidate(live)
    machine = (job.get("remote") or {}).get("machine")
    if machine and job["state"] == "queued":
        # Publish the hint first. A crash can leave an extra candidate, never a hidden assignment.
        _mark_assignment(folder, machine)
    write_json(folder / "job.json", job)
    if job["state"] in ENDED:
        for marker in (live, _assignment_path(folder, machine)) if machine else (live,):
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                pass  # A committed terminal state is authoritative; readers retry cleanup.
    if job["state"] not in ENDED or job.get("sweep"):
        return
    # An older record can lack the study's title or entry; the run ID always names it.
    state, title = job["state"], job.get("title") or job.get("study_id") or job["id"]
    where = (job.get("remote") or {}).get("machine") or "the Simulation Computer"
    detail = (f"{title} · {len(job.get('artifact_sha256') or {})} files pinned · {where}" if state == "completed"
              else f"{job.get('message') or job.get('reason') or state} · {title}")
    # folder is ROOT/var/dozo/studies/runs/<id>, so parents[4] is the installation root.
    notifications.emit(folder.parents[4],"study-run:" + job["id"], "finished" if state == "completed" else "failed",
                       {"completed": "success", "failed": "danger"}.get(state, "neutral"),
                       f"Run {state} · {phase_title(job)}", detail, job.get("workspace"), f"?run={job['id']}#studies",
                       {"type": "study-run", "id": job["id"]}, job.get("finished_at"))


def _save_sweep(root, path, sweep):
    """Write a sweep. A sweep that just ended is announced once with how its runs ended."""
    marker = path.parent.parent / "live-sweeps-v1" / path.stem
    if sweep["state"] in ("preparing", "running", "paused"):
        _mark_candidate(marker)
    write_json(path, sweep)
    if sweep["state"] not in ("completed", "stopped", "cancelled"):
        return
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass  # A later dispatch will recheck the native terminal state and retry.
    jobs = []
    for run_id in sweep["runs"]:
        try:
            jobs.append(status(run_folder(Path(root), run_id)))
        except (OSError, ValueError, KeyError, IntegrityError):
            continue
    states = [job["state"] for job in jobs]
    done, failed = states.count("completed"), states.count("failed")
    phase = phase_title(jobs[0]) if jobs else sweep["phase"]
    title = {"completed": "Sweep finished", "stopped": "Sweep stopped", "cancelled": "Sweep cancelled"}[sweep["state"]]
    tone = ("success" if not failed else "warn") if sweep["state"] == "completed" else "danger" if sweep["state"] == "stopped" else "neutral"
    detail = f"{done} completed, {failed} failed · {sweep['title']}" + (f" · {sweep['message']}" if sweep.get("message") else "")
    notifications.emit(root, "study-sweep:" + sweep["id"], "finished" if sweep["state"] == "completed" else "failed", tone,
                       f"{title} · {phase} × {len(sweep['runs'])}", detail, sweep["workspace"],
                       f"?study={sweep['study_id']}#studies", {"type": "study-sweep", "id": sweep["id"]}, sweep.get("ended_at"))


def status(folder):
    """Read a run. A run whose supervisor died is closed with that reason.

    A local active run is live while its supervisor holds ``worker.lock``; a free lock means the supervisor
    is gone and the run is closed as failed with ``supervisor_lost``. A remote run is checked by
    ``_remote_liveness`` instead. Applies no workspace rule; raises OSError or
    ValueError when ``job.json`` is unreadable.
    """
    job = _read(folder)
    if job["state"] in ACTIVE and job.get("remote"):
        return _remote_liveness(folder)
    if job["state"] in ACTIVE:
        with (folder / "worker.lock").open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return job
            # Reread under the lock: the supervisor may have closed the run before releasing it.
            job = _read(folder)
            if job["state"] in ACTIVE:
                report = read_report(folder, job)[0] if job.get("limits") else None
                job.update(state="failed", reason="supervisor_lost", finished_at=time.time(),
                           message="The study supervisor stopped before the run was closed. Its files are retained"
                                   + (", among them a valid report." if report else "."))
                _save(folder, job)
    return job


def _run_entries(folder, include_linked_root=False):
    """Yield plain run directories only, never symlinks or partial staging folders."""
    if not include_linked_root and not plain_directory(folder):
        return
    try:
        entries = os.scandir(folder)
    except FileNotFoundError:
        if folder.is_symlink():
            raise  # Missing linked storage is not an empty installation.
        return
    with entries:
        for entry in entries:
            if not RUN_ID.fullmatch(entry.name):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    yield entry
            except OSError:
                continue  # The directory disappeared during the scan.


def run_records(root, *, include_linked_root=False, owner_kind=None, poll=True, skip=None):
    """Yield ``(folder, job)`` for every readable run of every workspace; callers apply the workspace rule.

    The runs directory is read only when it is a plain directory, unless ``include_linked_root`` is set:
    Compute also counts jobs on a linked storage volume, and then a missing link target raises
    FileNotFoundError instead of reading as an empty installation. A run folder that is itself a link is
    never followed. ``owner_kind`` keeps only runs a research component of that kind owns. With ``poll``
    each record goes through ``status``, which may close a run whose supervisor died; without it the
    record is read as stored. A folder for which ``skip`` is true is passed over unread. Unreadable or
    half-created runs are skipped.
    """
    for entry in _run_entries(directory(root), include_linked_root):
        try:
            path = run_folder(root, entry.name)
            if skip is not None and skip(path):
                continue
            if owner_kind is None or (_read(path).get("owner") or {}).get("kind") == owner_kind:
                yield path, status(path) if poll else _read(path)
        except (OSError, ValueError, KeyError, IntegrityError):
            continue  # A run being created or removed may have no readable record.


def has_records(root, workspace):
    """Check ownership without polling supervisors or changing the state of any run.

    True when any run or sweep record belongs to ``workspace``. The resource catalog uses it to tell
    whether a workspace still holds study records. Raises ValueError when the linked study volume is
    missing or a record names no workspace, so an unreadable store never reads as empty.
    """
    for base, ids in((sweep_directory(root), SWEEP_ID), (directory(root), RUN_ID)):
        try:
            entries = os.scandir(base)
        except FileNotFoundError as error:
            if base.is_symlink():
                raise ValueError("The linked study volume is unavailable.") from error
            continue
        with entries:
            for entry in entries:
                path = Path(entry.path)
                if ids is RUN_ID:
                    if not ids.fullmatch(entry.name) or not entry.is_dir(follow_symlinks=False):
                        continue
                    path /= "job.json"
                elif path.suffix != ".json" or not ids.fullmatch(path.stem):
                    continue
                try:
                    with open_native(path) as stream:
                        record = json.load(stream)
                except FileNotFoundError:
                    continue  # A refused launch may have withdrawn its waiting record.
                if not isinstance(record, dict) or not isinstance(record.get("workspace"), str):
                    raise ValueError("The study record has no workspace.")
                if record["workspace"] == workspace:
                    return True
    return False


# Per installation, ended records and note tags keyed by run ID. A scan replaces its entire map,
# so deleted records fall out and concurrent readers never observe a partially refreshed cache.
_ended = {}


def _stamp(path):
    stat = os.stat(path, follow_symlinks=False)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def runs(root, workspace, study_id=None, *, poll=True):
    """Run records of ``workspace`` (every workspace when None), optionally of one study, newest first.

    With ``poll`` each live row is checked through ``status`` and each matching row carries its note's tags.
    Check the file identity before reading the record. A concurrent replacement invalidates the next scan.
    """
    base = directory(root)
    known, ended, rows = _ended.get(base, {}), {}, []
    for entry in _run_entries(base):
        row = None
        try:
            stamp = _stamp(entry.path + "/job.json")
            previous = known.get(entry.name)
            if previous is not None and previous[0] == stamp:
                _, row, notes = previous
            else:
                folder = run_folder(root, entry.name)
                row, notes = (status(folder) if poll else _read(folder)), None
                if (row["id"] != entry.name or type(row["created_at"]) not in (int, float)
                        or not math.isfinite(row["created_at"]) or not isinstance(row["state"], str)):
                    raise ValueError("Invalid study run identity, timestamp or state.")
            if workspace in (None, row["workspace"]) and study_id in (None, row["study_id"]):
                if poll:
                    try:
                        revision = _stamp(entry.path + "/notes.json")
                    except OSError:
                        notes = None
                    else:
                        if notes is None or notes[0] != revision:
                            note = read_notes(Path(entry.path))
                            notes = (revision, note["tags"]) if "tags" in note else None
                    rows.append(dict(row, tags=list(notes[1]) if notes else []))
                else:
                    rows.append(dict(row))
            if row["state"] in ENDED:
                ended[entry.name] = stamp, row, notes
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IntegrityError, OverflowError) as exc:
            if not regular(Path(entry.path) / "job.json"):
                continue
            logging.getLogger(__name__).warning("Study run %s unreadable (%s)", entry.name, type(exc).__name__)
            if not poll:
                continue  # Scheduling and reconciliation require complete records.
            if not isinstance(row, dict) or row.get("id") != entry.name:
                try:
                    with open_native(Path(entry.path) / "run-scope.json") as stream:
                        row = json.load(stream)
                except (OSError, ValueError, IntegrityError, RecursionError):
                    row = {}
            if not isinstance(row, dict) or row.get("id") != entry.name:
                row = {}
            if workspace not in (None, row.get("workspace")) or study_id not in (None, row.get("study_id")):
                continue
            rows.append(dict(id=entry.name, workspace=row.get("workspace"), study_id=row.get("study_id"),
                             title="Unreadable record", phase="", created_at=0, state="unreadable", tags=[],
                             error="The study run could not be read."))
    _ended[base] = ended
    return sorted(rows, key=lambda row: row["created_at"], reverse=True)


def get(root, workspace, identity):
    """Return ``(folder, job)`` for a run of ``workspace``, polled through ``status``.

    Raises KeyError for a malformed ID, a missing record or a run of another workspace alike, so the
    response never reveals that another workspace's run exists.
    """
    folder = run_folder(root, identity)
    if not regular(folder / "job.json"):
        raise KeyError("Unknown study run")
    job = status(folder)
    if job["workspace"] != workspace:
        raise KeyError("Unknown study run")
    return folder, job


def verify(folder, job):
    """Rehash every pinned file of a completed run and return its ``{name: sha256}`` map.

    Raises ValueError unless the run completed with a pinned ``report.json``, and IntegrityError when a
    pinned file is missing, unreadable or no longer has its recorded digest.
    """
    pinned = job.get("artifact_sha256")
    if job["state"] != "completed" or not isinstance(pinned, dict) or "report.json" not in pinned:
        raise ValueError("Choose a completed run of the required phase.")
    for name, expected in pinned.items():
        path = folder / name
        try:
            with open_native(path) as stream:
                actual = file_hash_stream(stream)
        except (OSError, ValueError) as exc:
            raise IntegrityError(f"Study run {job['id']} is missing {name}.") from exc
        if actual != expected:
            raise IntegrityError(f"Study run {job['id']} changed after completion: {name}.")
    return pinned


def file_hash_stream(stream):
    """The hex SHA-256 of a binary stream, read to its end in 8 MiB blocks."""
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(8 << 20), b""):
        digest.update(block)
    return digest.hexdigest()


def seal(folder, limit):
    """Pin every regular file the recipe left in its folder: ``{relative POSIX name: sha256}``.

    Platform files in PRIVATE are skipped; ``request.json`` and ``progress.json`` are pinned with the rest.
    Raises IntegrityError for a symbolic link, a special file, a name outside NAME, or more than ``limit``
    files, so a run with such output never completes.
    """
    pinned = {}
    for path in sorted(folder.rglob("*")):
        name = path.relative_to(folder).as_posix()
        if path.is_symlink():
            raise IntegrityError(f"The recipe left a symbolic link: {name}.")
        if path.is_dir() or name in PRIVATE:
            continue
        if not regular(path) or not NAME.fullmatch(name):
            raise IntegrityError(f"The recipe left an unsupported file name: {name}.")
        if len(pinned) >= limit:
            raise IntegrityError(f"The recipe left more than {limit} files.")
        pinned[name] = file_hash(path)
    return pinned


def read_report(folder, job):
    """The validated report of a run, or the reason it cannot be shown.

    Returns ``(report, None)`` for a valid report, ``(None, problem)`` for one that is too large, has a
    non-finite number or fails the study's report schema, and ``(None, None)`` when there is none yet.
    The size limit is the one the run was admitted under.
    """
    path = folder / "report.json"
    if not regular(path):
        return None, None
    limit = job["limits"]["max_report_bytes"]
    try:
        with open_native(path) as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("The report exceeds the configured size limit.")

        def constant(_):
            raise ValueError("Report numbers must be finite.")

        report = json.loads(raw, parse_constant=constant)
        return study_registry.validate_report(report, job["study_id"], job["phase"]), None
    except (OSError, ValueError, RecursionError) as exc:
        return None, str(exc) or "The report is unreadable."


def read_progress(folder):
    """The recipe's ``progress.json`` as ``{"stage", "done", "total"}`` with ``0 <= done <= total``, or None.

    Reads at most 4 KiB; a missing, partial or malformed file reads as None.
    """
    try:
        with open_native(folder / "progress.json") as stream:
            value = json.loads(stream.read(4096))
        if (isinstance(value, dict) and isinstance(value.get("stage"), str) and len(value["stage"]) <= 200
                and type(value.get("done")) is int and type(value.get("total")) is int
                and 0 <= value["done"] <= value["total"]):
            return {"stage": value["stage"], "done": value["done"], "total": value["total"]}
    except (OSError, ValueError):
        pass  # The recipe may be replacing the file, or has not reported yet.
    return None


def log_tail(folder, size):
    """The last ``size`` bytes of ``log.txt`` decoded as UTF-8 with replacement, or "" when unreadable."""
    try:
        with open_native(folder / "log.txt") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - size))
            return stream.read(size).decode("utf-8", "replace")
    except (OSError, ValueError):
        return ""


def detail(root, workspace, identity):
    """One run of ``workspace`` for ``GET /api/studies/runs/<run>``.

    Adds ``progress``, the validated ``report`` or ``report_error``, ``files`` (name, sha256 and current
    size in bytes, None when the file is gone), ``log_available``, ``log_tail`` and ``notes`` to the record.
    Raises KeyError for a run of another workspace.
    """
    folder, job = get(root, workspace, identity)
    report, problem = read_report(folder, job)
    files = []
    for name, digest in sorted((job.get("artifact_sha256") or {}).items()):
        try:
            files.append({"name": name, "sha256": digest, "bytes": (folder / name).stat().st_size})
        except OSError:
            files.append({"name": name, "sha256": digest, "bytes": None})
    tail_size = job["limits"]["log_tail_bytes"]
    capture = (job.get("remote") or {}).get("log_capture")
    if capture and capture["truncated"]:
        # A truncated remote log ends with the agent's reserved tail; show no more than that tail.
        tail_size = min(tail_size, capture["tail_bytes"])
    return {**job, "progress": read_progress(folder), "report": report, "report_error": problem,
            "log_available": regular(folder / "log.txt"),
            "log_tail": log_tail(folder, tail_size), "files": files, "notes": read_notes(folder)}


def read_notes(folder):
    """The run's note: ``{"note", "tags", "updated_by", "updated_at", "revision"}``.

    Returns {} when no note was saved and ``{"error": ...}`` when ``notes.json`` is malformed, so an
    editor is told to restore it rather than silently overwriting it.
    """
    try:
        with open_native(folder / "notes.json") as stream:
            notes = json.load(stream)
        if (isinstance(notes, dict) and isinstance(notes.get("note"), str)
                and isinstance(notes.get("tags"), list) and all(isinstance(t, str) for t in notes["tags"])
                and type(notes.get("revision", 0)) is int and notes.get("revision", 0) >= 0
                and isinstance(notes.get("updated_by", ""), str)
                and isinstance(notes.get("updated_at", 0), (int, float))):
            return notes
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        pass
    return {"error": "The saved note is unreadable. Restore it before editing."}


def save_notes(root, workspace, identity, actor, body):
    """An editor's note and tags on a run. They describe the run; they are not part of its pinned files.

    ``body`` is ``{"note", "tags", "base_revision"}``. The note is at most 2000 characters and
    is stored stripped; tags are deduplicated in order. Each save increments ``revision``. Returns the saved
    note. Raises KeyError for a run of another workspace, ValueError for a malformed body, IntegrityError
    when the stored note is unreadable, and ConfigChanged when ``base_revision`` is not the current
    revision. The HTTP caller checks editor access and refuses runs RSI owns.
    """
    folder, _ = get(root, workspace, identity)
    if not isinstance(body, dict) or set(body) != {"note", "tags", "base_revision"}:
        raise ValueError("Send a note, a list of tags and the note revision.")
    base = body["base_revision"]
    if type(base) is not int or base < 0:
        raise ValueError("A note revision must be a nonnegative integer.")
    note, tags = body["note"], body["tags"]
    if not isinstance(note, str) or len(note) > 2000:
        raise ValueError("A note is text of at most 2000 characters.")
    if not isinstance(tags, list) or len(tags) > 8 or any(not isinstance(t, str) or not TAG.fullmatch(t) for t in tags):
        raise ValueError("Tags are up to 8 lowercase words of at most 24 characters.")
    with native_directory(folder) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = read_notes(folder)
        if current.get("error"):
            raise IntegrityError(current["error"])
        revision = current.get("revision", 0)
        note, tags = note.strip(), list(dict.fromkeys(tags))
        # A retry of the same author's save is answered with the stored note before the revision check.
        if (current.get("updated_by"), current.get("note"), current.get("tags")) == (actor, note, tags):
            return current
        if base != revision:
            raise ConfigChanged("Another editor saved this note. Copy your draft, then cancel and reopen the note.")
        notes = {"note": note, "tags": tags, "updated_by": actor, "updated_at": time.time(), "revision": revision + 1}
        # Stage outside the run so neither local sealing nor remote delivery counts the temporary file.
        write_json(folder / "notes.json", notes, staging_dir=folder.parent)
        return notes


def sweep_directory(root):
    """The folder that holds one ``<sweep ID>.json`` per sweep under the installation ``root``."""
    return Path(root) / "var/dozo/studies/sweeps"


def _sweep_path(root, identity):
    """The record path of sweep ``identity``; KeyError for a value that is not a sweep ID."""
    if not isinstance(identity, str) or not SWEEP_ID.fullmatch(identity):
        raise KeyError("Unknown sweep")
    return sweep_directory(root) / f"{identity}.json"


def _read_sweep(root, identity):
    """Read a sweep record of any workspace; KeyError when it is missing or not a regular file."""
    path = _sweep_path(root, identity)
    if not regular(path):
        raise KeyError("Unknown sweep")
    return json.loads(path.read_bytes())


def sweep_detail(root, workspace, identity):
    """A sweep of ``workspace`` with ``counts`` per run state and ``run_rows``, one summary per readable run.

    Raises KeyError for an unknown sweep or one of another workspace.
    """
    sweep = _read_sweep(root, identity)
    if sweep["workspace"] != workspace:
        raise KeyError("Unknown sweep")
    rows = []
    for run_id in sweep["runs"]:
        try:
            job = status(run_folder(Path(root), run_id))
        except (OSError, ValueError, KeyError, IntegrityError):
            continue
        rows.append({k: job.get(k) for k in ("id", "position", "params", "state", "reason", "message", "remote",
                                               "started_at", "finished_at")})
    counts = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    return {**sweep, "counts": counts, "run_rows": rows}


def sweeps(root, workspace, study_id=None):
    """Sweeps of ``workspace``, optionally of one study, newest first, each as ``sweep_detail`` returns it."""
    folder = sweep_directory(root)
    out = []
    for path in sorted(folder.glob("study-sweep-*.json")) if folder.is_dir() else []:
        try:
            sweep = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        if sweep["workspace"] == workspace and study_id in (None, sweep["study_id"]):
            out.append(sweep_detail(root, workspace, sweep["id"]))
    return sorted(out, key=lambda s: s["created_at"], reverse=True)


def _remote_liveness(folder, machine=None):
    """Read a remote run under ``remote.lock`` and close it when its deadline passed or its machine went silent.

    A running run whose agent delivers from an outbox (``delivery_claim``) stays open past its deadline and
    through silence, because the agent may still hold finished results. Silence marks it offline, and closes
    it as cancelled when a cancellation was requested. With ``machine``, a run placed elsewhere is returned
    unchanged. Silence is measured from the last report against ``silence_s`` (seconds, 120 for an older
    record without it).
    """
    with (folder / "remote.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        job = _read(folder)
        remote, now = job.get("remote") or {}, time.time()
        if job["state"] not in ACTIVE or (machine is not None and remote.get("machine") != machine):
            return job
        if job["state"] == "running" and remote.get("delivery_claim"):
            # An offline worker may already hold finished results. Keep its slot until it
            # acknowledges cancellation/timeout or the operator explicitly abandons the run.
            if now - remote["reported_at"] > remote["silence_s"]:
                if (folder / "cancel").exists():
                    job.update(state="cancelled", reason="cancelled", finished_at=now,
                               message="Cancelled while disconnected. Remote execution and delivery were not confirmed.")
                    _save(folder, job)
                elif remote.get("connection") != "offline":
                    remote["connection"] = "offline"
                    job["message"] = "Waiting for the machine to reconnect and reconcile this run."
                    _save(folder, job)
            return job
        if now >= job["deadline"]:
            job.update(state="failed", reason="timeout", finished_at=now, message="The run reached the configured wall-time limit.")
        elif job["state"] == "running" and now - (remote.get("reported_at") or job["started_at"] or now) > remote.get("silence_s", 120):
            job.update(state="failed", reason="supervisor_lost", finished_at=now,
                       message=f"Machine {remote.get('machine')} stopped reporting. Files received so far are retained.")
        else:
            return job
        _save(folder, job)
        return job


def _assignment_path(folder, machine):
    # Opaque registry IDs and legacy names must never become filesystem path components.
    digest = hashlib.sha256(machine.encode()).hexdigest()
    return folder.parent.parent / "machine-assignments-v1" / digest / folder.name


def _index_directory(path):
    """Create an index directory and fsync its parent so the new entry survives a crash."""
    try:
        path.mkdir()
    except FileExistsError:
        return
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _mark_candidate(path):
    """Publish an empty index marker; its name is the record ID and its content carries nothing."""
    if not path.is_file():
        _index_directory(path.parent)
        write_json(path, {})


def _mark_assignment(folder, machine):
    """Mark the run as a candidate in ``machine``'s assignment index, creating the index levels it needs."""
    path = _assignment_path(folder, machine)
    if not path.is_file():
        _index_directory(path.parent.parent)
        _mark_candidate(path)
