"""Catalog annotations are mutable. Checkpoint weights, reports and benchmark lineage stay independently sealed."""
from contextlib import nullcontext
import hashlib
import json
import logging
import re
import stat

from dozo.data.integrity import IntegrityError
from dozo.data.native import open_native, plain_directory
from dozo.core.research_config import ConfigChanged
from . import registry_index

from .cards import (
    _finish_purge, _vla_weight_files, dependency_message, edit_card, pending_weights,
    purge_receipt, unreadable_checkpoint, vla_guard,
)


def _vla_child(folder, identity):
    """The ID of a run that uses the weights in this folder, or None. A record that cannot be read may name them."""
    from . import vla_runs
    for path in folder.parent.glob("vla-*"):
        if not vla_runs.RUN_ID.fullmatch(path.name) or path.is_symlink() or not (path / "job.json").is_file():
            continue
        try:
            record = vla_runs.read(path / "job.json")
            if record["parent_id"] == identity:
                return record["id"]
        except FileNotFoundError:
            continue  # Removed while the folders were read.
        except (OSError, ValueError, TypeError, KeyError) as exc:
            # The run can belong to another workspace, so only the log names it.
            logging.getLogger(__name__).warning("VLA run %s has an unreadable record (%s) and blocks a purge",
                                                path.name, type(exc).__name__)
            raise ConfigChanged("The record of another run cannot be read, and it may use this checkpoint. The gateway log names "
                                "the run. Restore its job.json from a backup first.") from None
    return None


def _scene_dependencies(root, include=None, *, project=None):
    from dozo.scenes.policy_registry import dependencies
    from dozo.scenes.worlds import matrix_checkpoints
    # Matrix receipts can belong to a different workspace. Do not expose their identity.
    blocked = {key: "A preregistered evaluation matrix requires this checkpoint." for key in matrix_checkpoints(root)}
    blocked.update({key: dependency_message(run) for key, run in dependencies(root, include, project=project).items()})
    return blocked


def update(root, config, identity, body, *, ownership=nullcontext()):
    """Edit the annotations of a checkpoint, or purge the weights of one in the trash.

    ``ownership`` rechecks the author's access inside the lock of the checkpoint, the order in which a launch
    that uses the checkpoint reserves its grant. For a purge it covers the journal and not the removal of the
    files, which can take long.
    """
    from . import vla_runs
    from .queue import TrainingQueue
    if re.fullmatch(r"train-[a-f0-9]{32}", identity):
        return TrainingQueue(root, config).edit_checkpoint(identity, body, ownership=ownership)
    folder = vla_runs.run_path(root, identity)
    if not (folder / "job.json").is_file():
        raise KeyError(identity)
    deleting = body.get("action") == "purge"
    with vla_guard(folder, exclusive=True, defer_legacy=deleting) as current:
        config.require_current()
        if current.get("purge_pending"):
            # Reading the full record would attempt recovery again under this lock.
            record = vla_runs.read(folder / "job.json")
            if record.get("id") != identity or record.get("state") in vla_runs.ACTIVE:
                raise IntegrityError("The saved checkpoint cannot be confirmed for deletion.")
            pending_weights(folder, current, legacy=True)
        else:
            record = vla_runs.record(folder)
            if "checkpoint_card" not in record:
                raise KeyError(identity)
        if deleting:
            child = _vla_child(folder, identity)
            blocked = dependency_message(child) if child else _scene_dependencies(root).get(identity)
            if blocked:
                raise ConfigChanged(blocked)
            if current.get("purged"):
                if not {"revision", "removed_bytes"} <= current.keys() or type(current["revision"]) is not int:
                    raise IntegrityError("The checkpoint purge receipt is incomplete.")
                card = purge_receipt(identity, body, current, record["artifact_digest"], 0, 0, None)
                if not card.get("purge_pending"):
                    return card
            else:
                files = _vla_weight_files(folder, vla_runs.artifact_manifest(folder, record))
                size = sum(path.stat().st_size for path in files)
                card = purge_receipt(identity, body, current, record["artifact_digest"], size, len(files), None)
                card["purge_pending"] = True
            card["purge_source"] = {"id": identity, "digest": record["artifact_digest"]}
            with ownership:
                vla_runs.write(folder / "checkpoint-card.json", card)
            return _finish_purge(folder, card)
        card = edit_card(current, body, record["artifact_digest"], record["state"], config.dataset.max_name_length)
        with ownership:
            vla_runs.write(folder / "checkpoint-card.json", card)
        return card


def _scalar_metrics(values):
    return {k: v for k, v in (values or {}).items() if type(v) in (int, float) or v is None}


def _evidence(project, folder, job, name, parent=None):
    from . import vla_runs
    revision = (job["artifact_digest"], registry_index.stamp(folder / "artifacts.json"),
                registry_index.stamp(folder / name))

    if name == "benchmark.json":
        # The same suite can use different validation data or normalization.
        source = folder.parent / parent["id"]
        revision += ("protocol-v1", job.get("config_digest"), job.get("suite"), parent["artifact_digest"],
                     registry_index.stamp(folder / "config.json"), registry_index.stamp(folder / "actions.jsonl"),
                     registry_index.stamp(source / "artifacts.json"), registry_index.stamp(source / "dataset.json"))

    def build():
        manifest = vla_runs.artifact_manifest(folder, job)
        with open_native(folder / name) as stream:
            raw = stream.read()
        if hashlib.sha256(raw).hexdigest() != manifest.get(name):
            raise IntegrityError("VLA artifact failed verification")
        report = json.loads(raw)
        if name == "benchmark.json":
            from dozo.model_arena import lab
            try:
                protocol, _ = lab.protocol_identity(folder, job, parent, report, manifest[name])
            except lab.READ_ERRORS:
                # A readable score can still be shown without claiming it is comparable.
                protocol = None
            return {"protocol_id": protocol, "kind": report.get("kind"), "episodes": report.get("episodes"), "samples": report.get("samples"),
                    **{key: report[key] for key in ("headline_metric", "config_revision") if isinstance(report.get(key), str)},
                    "metrics": _scalar_metrics(report.get("metrics"))}
        return {"base_model": report.get("model", job.get("policy_id")), "dataset": report.get("dataset_id", report.get("dataset_sha256")),
                "metrics": _scalar_metrics(report.get("metrics") if job["kind"] == "foundation" or job.get("policy_id", "openvla") != "openvla" else
                                           (report.get("evaluation") or {}).get("adapted")),
                "weights": {k: v for k, v in sorted(manifest.items()) if k.startswith("checkpoint/")}}
    return project(name, folder.name, (revision, job["kind"]), build)


def _weight_list(folder, job, weights):
    valid_dirs = {folder: True}

    def contained(directory):
        if directory not in valid_dirs:
            valid_dirs[directory] = contained(directory.parent) and plain_directory(directory)
        return valid_dirs[directory]

    files, blocked = [], None
    for name, sha in weights.items():
        parts = name.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise IntegrityError("Invalid sealed weight file path.")
        path = folder.joinpath(*parts)
        st = None
        if contained(path.parent):
            try:
                st = path.lstat()
            except FileNotFoundError:
                pass
        available = st is not None and stat.S_ISREG(st.st_mode)
        if not blocked:
            if not available:
                blocked = "A sealed weight file is unavailable."
            elif st.st_nlink > 1:
                blocked = "A weight file has external hard links."
        files.append({"name": name.removeprefix("checkpoint/"), "sha256": sha,
                      "bytes": st.st_size if available else None,
                      "url": f"/api/training/vla/runs/{job['id']}/files/{name}" if available and job["has_checkpoint"] else None})
    return files, blocked


def _vla_rows(root, project, visible):
    from . import vla_runs
    records = vla_runs.listed_runs(root, project, (lambda key: visible("vla", key)) if visible else None)
    saved = [r for r in records if "checkpoint_card" in r]
    rows = [unreadable_checkpoint(r["id"], "adapter") for r in records if r["state"] == "unreadable"
            and registry_index.stamp(vla_runs.run_path(root, r["id"]) / "checkpoint-card.json") is not None]
    if not saved:
        return rows
    dependencies = _scene_dependencies(root, (lambda key: visible("scene-run", key)) if visible else None, project=project)
    benchmarks = {}
    for job in records:
        if job.get("parent_id"):
            dependencies[job["parent_id"]] = dependency_message(job["id"])
        if job["kind"] == "benchmark" and job["state"] == "completed":
            benchmarks.setdefault(job["parent_id"], []).append(job)
    suites = vla_runs.catalog()[0]["suites"]
    suite_labels = {suite["id"]: suite.get("label", suite["id"]) for suite in suites}
    for job in saved:
        identity = job["id"]
        try:
            folder = vla_runs.run_path(root, identity)
            # Serialize retention, file availability and the state's download links with purge/restore.
            with vla_guard(folder) as card:
                job = {**job, "checkpoint_card": card, "has_checkpoint": not card["trashed"]}
                evidence = _evidence(project, folder, job, "report.json")
                purged = card.get("purged", False)
                files, blocked = _weight_list(folder, job, {} if purged else evidence["weights"])
            evaluations = []
            unverified = 0
            for child in benchmarks.get(identity, []):
                # Older records identified their parent by run ID alone. Keep these
                # accessible in Benchmarks without attributing a score to specific weights.
                if not child.get("parent_artifact_digest"):
                    unverified += 1
                    continue
                if child["parent_artifact_digest"] != job["artifact_digest"]:
                    raise IntegrityError("A benchmark refers to a different checkpoint digest.")
                archive = vla_runs.run_path(root, child["id"])
                evaluations.append({"id": child["id"], "suite": child["suite"], "label": child["label"],
                                    "suite_label": suite_labels.get(child["suite"], child["suite"]),
                                    "created_at": child["created_at"], "saved_at": child["updated_at"],
                                    **_evidence(project, archive, child, "benchmark.json", job)})
            foundation = job["kind"] == "foundation"
            rows.append({"id": identity, "kind": "foundation" if foundation else "adapter", "recipe": job["recipe"], "label": job["label"],
                         "state": job["state"], "created_at": job["created_at"], "saved_at": job["updated_at"],
                         # A VLA run starts from published weights, never from scratch: the recorded model,
                         # else the foundation model or policy the run was launched for.
                         "parent_id": None, "base_model": evidence["base_model"] or (job.get("model_id") if foundation else job.get("policy_id", "openvla")),
                         "dataset": evidence["dataset"] or job.get("dataset_id"),
                         **({"model_id": job["model_id"], "stage": job["stage"]} if foundation else {"policy_id": job.get("policy_id", "openvla")}),
                         "benchmark_suites": vla_runs.benchmark_suites(job, suites) if job["has_checkpoint"] else [],
                         "scene_input": job.get("scene_input"), "digest": job["artifact_digest"], "files": files,
                         "bytes": 0 if purged else (sum(f["bytes"] for f in files) if files and all(f["bytes"] is not None for f in files) else None),
                         "purge_blocked": dependencies.get(identity, blocked),
                         "card": card, "metrics": evidence["metrics"],
                         **({"unverified_benchmarks": unverified} if unverified else {}),
                         # Newest attempt first. Every listed evaluation names its parent weights, so this is
                         # the vla_runs.newest_first order that Compare and Training use for "latest".
                         "benchmarks": sorted(evaluations, key=lambda e: (e["created_at"], e["id"]), reverse=True)})
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IntegrityError) as exc:
            logging.getLogger(__name__).warning("Checkpoint %s unreadable (%s)", identity, type(exc).__name__)
            rows.append(unreadable_checkpoint(identity, "foundation" if job.get("kind") == "foundation" else "adapter"))
    return rows


def index(root, config, visible=None):
    from dozo.scenes import policy_registry
    from .queue import TrainingQueue
    rows = TrainingQueue(root, config).checkpoint_rows((lambda key: visible("training", key)) if visible else None)
    with registry_index.open_index(root) as project:
        rows.extend(_vla_rows(root, project, visible))
    for row in rows:
        row["scene_policy"] = policy_registry.eligibility(row)
    return sorted(rows, key=lambda row: (row["saved_at"], row["id"]), reverse=True)


def warm_registry(root):
    """Prime historical records outside the first signed-in request on gateway startup."""
    from . import vla_runs
    skipped = 0
    with registry_index.open_index(root) as project:
        for folder in (root / "var/dozo/vla/runs").glob("vla-*"):
            try:
                vla_runs.listed_run(folder, project, historical=True)
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
                skipped += 1
    if skipped:
        logging.warning("Skipped %d unreadable native records while warming the registry", skipped)
