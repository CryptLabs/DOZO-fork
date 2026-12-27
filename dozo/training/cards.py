"""Checkpoint card operations shared by numerical training, VLA runs and the registry."""
from contextlib import contextmanager
import fcntl
import json
import math
import os
import time

from dozo.core.records import IntegrityError, digest_json, file_hash, write_json
from dozo.core.research_config import ConfigChanged
from dozo.data.native import open_native

GUARD_WAIT_S = 1  # How long a purge or card change waits for the short holders of a checkpoint.


def default_card():
    return {"revision": 0, "tags": [], "starred": False, "trashed": False}


def unreadable_checkpoint(identity, kind):
    """A non-actionable row with no download or unverified metric."""
    return dict(id=identity, kind=kind, state="unreadable", label="Unreadable checkpoint", recipe="",
                error="The saved checkpoint could not be read.", created_at=0, saved_at=0, digest=None,
                parent_id=None, base_model=None, dataset=None, files=[], bytes=None, card=default_card(),
                metrics={}, benchmarks=[], benchmark_suites=[], inference_available=False,
                purge_blocked="Restore the checkpoint record first.")


def edit_card(current, request, digest, state, tag_length):
    """Compare both annotation revision and the artifact shown in the editor (CPU epochs can advance)."""
    if not isinstance(request, dict) or set(request) != {"digest", "revision", "changes"}:
        raise ValueError("Submit the loaded checkpoint digest, revision and changes.")
    if type(request["revision"]) is not int or not isinstance(request["digest"], str):
        raise ValueError("Invalid checkpoint revision.")
    if request["digest"] != digest or request["revision"] != current["revision"]:
        raise ConfigChanged("This checkpoint changed. Reload its details before saving.")
    if current.get("purged"):
        raise ConfigChanged("The checkpoint weights were permanently deleted.")
    changes = request["changes"]
    if not isinstance(changes, dict) or not changes or set(changes) - {"tags", "starred", "trashed"}:
        raise ValueError("Choose tags, favorite or Trash.")
    result = dict(current)
    for key, val in changes.items():
        if key == "tags":
            if (not isinstance(val, list) or
                    any(not isinstance(t, str) or not t.strip() or len(t.strip()) > tag_length or
                        any(ord(c) < 32 or c == "," for c in t) for t in val)):
                raise ValueError(f"Use tags of 1–{tag_length} characters without commas or control characters.")
            # Preserve the author's spelling and first-seen order.
            seen, tags = set(), []
            for raw in val:
                tag = raw.strip()
                if tag.casefold() not in seen:
                    seen.add(tag.casefold())
                    tags.append(tag)
            result[key] = tags
        elif type(val) is bool:
            result[key] = val
        else:
            raise ValueError("Favorite and Trash take true or false.")
    if result["trashed"] and state in {"running", "starting", "queued"}:
        raise ConfigChanged("This checkpoint is being written. Wait for the training run to finish.")
    if result != current:
        result["revision"] += 1
    return result


def purge_receipt(identity, request, current, digest, size, count, blocked):
    required = {"action", "confirmation", "bytes", "digest", "revision"}
    if set(request) != required or request["action"] != "purge" or request["confirmation"] != identity:
        raise ValueError("Type the exact checkpoint ID to permanently delete its weights.")
    if current.get("purged"):
        if (type(request["revision"]) is int and request["revision"] == current["revision"] - 1 and
                type(request["bytes"]) is int and request["bytes"] == current["removed_bytes"] and
                request["digest"] == digest):
            return current  # A lost HTTP response can be retried safely.
        raise ConfigChanged("The weights were deleted by a different request.")
    if not current["trashed"]:
        raise ConfigChanged("Only a checkpoint in Trash can be permanently deleted.")
    if (type(request["bytes"]) is not int or request["bytes"] != size or
            request["digest"] != digest or type(request["revision"]) is not int or
            request["revision"] != current["revision"]):
        raise ConfigChanged("The checkpoint version or file size changed. Reload before deleting.")
    if blocked:
        raise ConfigChanged(blocked)
    return {**current, "revision": current["revision"] + 1, "purged": True,
            "purged_at": time.time(), "removed_bytes": size, "removed_files": count}


def _vla_weight_files(folder, manifest, *, resume=False):
    """Return only sealed weight package files. Never traverse links or remove extra contents."""
    package = folder / "checkpoint"
    expected = {name.removeprefix("checkpoint/"): sha for name, sha in manifest.items() if name.startswith("checkpoint/")}
    if not expected or any(any(part in ("", ".", "..") for part in name.split("/")) for name in expected):
        raise IntegrityError("Checkpoint package contains unsupported entries.")
    if package.is_symlink():
        raise IntegrityError("The checkpoint package was replaced with a link.")
    if not package.exists():
        if resume:
            return []
        raise IntegrityError("The sealed checkpoint directory is unavailable.")
    files = []
    for path in package.rglob("*"):
        name = path.relative_to(package).as_posix()
        if path.is_symlink():
            raise IntegrityError("The checkpoint contains an unregistered symbolic link.")
        if path.is_dir():
            if not any(key.startswith(name + "/") for key in expected) and any(path.iterdir()):
                raise IntegrityError("The checkpoint contains an unregistered directory.")
            continue
        if name not in expected or not path.is_file():
            raise IntegrityError("The checkpoint contains unregistered files.")
        if path.stat().st_nlink != 1:
            raise ConfigChanged("A checkpoint file is shared by a hard link. Its storage cannot be reclaimed here.")
        if file_hash(path) != expected[name]:
            raise IntegrityError("A weight package file failed its SHA-256 check.")
        files.append(path)
    if not resume and len(files) != len(expected):
        raise IntegrityError("Checkpoint files differ from the sealed manifest; inspect the package before deleting.")
    return files


def _vla_card_raw(folder):
    path = folder / "checkpoint-card.json"
    try:
        with open_native(path) as stream:
            card = json.load(stream)
            if not isinstance(card, dict) or type(card.get("trashed")) is not bool:
                raise IntegrityError("Invalid checkpoint-card.json. Restore the saved record.")
            if (type(card.get("purge_pending", False)) is not bool or type(card.get("purged", False)) is not bool
                    or (card.get("purged") and not card["trashed"])
                    or (card.get("purge_pending") and (not card.get("purged") or os.fstat(stream.fileno()).st_nlink != 1))):
                raise IntegrityError("Invalid checkpoint-card.json purge journal. Restore the saved record.")
            return card
    except FileNotFoundError:
        return default_card()


def pending_weights(folder, card, *, legacy=False):
    """Verify the journal and every remaining sealed file before removing any of them."""
    job = json.loads((folder / "job.json").read_bytes())
    manifest = artifact_manifest(folder, job)
    source = {"id": folder.name, "digest": job.get("artifact_digest")}
    if (job.get("id") != folder.name or job.get("has_checkpoint") is not True
            or ("purge_source" in card and card["purge_source"] != source)):
        raise IntegrityError("The purge journal belongs to a different checkpoint.")
    files = _vla_weight_files(folder, manifest, resume=True)
    remaining = sum(p.stat().st_size for p in files)
    count = sum(name.startswith("checkpoint/") for name in manifest)
    if (type(card.get("revision")) is not int or card["revision"] < 2
            or type(card.get("purged_at")) not in (int, float) or not 0 < card["purged_at"] < math.inf
            or type(card.get("removed_files")) is not int or card["removed_files"] != count
            or type(card.get("removed_bytes")) is not int or card["removed_bytes"] < remaining
            or (len(files) == count and card["removed_bytes"] != remaining)):
        raise IntegrityError("The checkpoint purge receipt is incomplete. Restore the saved record.")
    if "purge_source" not in card and not legacy:
        raise IntegrityError("Resubmit the original confirmed deletion for this legacy checkpoint.")
    return files


def _finish_purge(folder, card):
    # The journal was fsynced after confirmation, integrity and dependency checks.
    for path in pending_weights(folder, card):
        path.unlink()
    package = folder / "checkpoint"
    if package.exists():
        for child in sorted((p for p in package.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
            child.rmdir()
        package.rmdir()
    updated = dict(card)
    del updated["purge_pending"]
    updated.pop("purge_source", None)
    write_json(folder / "checkpoint-card.json", updated)
    return updated


def _lock_exclusive(lock):
    """Lock out every consumer. A session holds its share for many steps, so the wait covers only a catalog read."""
    deadline = time.monotonic() + GUARD_WAIT_S
    while True:
        try:
            return fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise ConfigChanged("This checkpoint is in use by a physical session or another operation. "
                                    "Try again when it has ended.") from None
            time.sleep(.02)


@contextmanager
def vla_guard(folder, *, exclusive=False, defer_legacy=False):
    """The same lock serializes purge/restore with publication of a new benchmark dependency.

    Consumers that only need the weights to stay share it: launches, the catalog and physical sessions. A purge
    or card change takes it ``exclusive`` and raises ConfigChanged while a consumer holds it.
    """
    # Network storage grants a shared lock only on a file that is open for reading.
    with (folder / "checkpoint-card.lock").open("a+") as lock:
        if exclusive:
            _lock_exclusive(lock)
        else:
            fcntl.flock(lock, fcntl.LOCK_SH)
            if _vla_card_raw(folder).get("purge_pending"):
                # Finish an interrupted purge first. No session can hold the lock here, because it did the same.
                fcntl.flock(lock, fcntl.LOCK_UN)
                fcntl.flock(lock, fcntl.LOCK_EX)
        card = _vla_card_raw(folder)
        # A legacy receipt can be copied between runs. Defer it only for an
        # explicit purge under the writer lock, where ownership is checked again.
        if card.get("purge_pending") and not (exclusive and defer_legacy and "purge_source" not in card):
            card = _finish_purge(folder, card)
        yield card


def vla_card(folder):
    card = _vla_card_raw(folder)
    if card.get("purge_pending"):
        with vla_guard(folder) as recovered:
            return recovered
    return card


def dependency_message(identity):
    return f"Run {identity} references this checkpoint. Its weights are required for reproducibility."


def artifact_manifest(folder, job):
    """The sealed ``artifacts.json``; raises IntegrityError when it no longer matches ``artifact_digest``."""
    manifest = json.loads((folder / "artifacts.json").read_bytes())
    if digest_json(manifest) != job.get("artifact_digest"):
        raise IntegrityError("VLA artifact inventory failed its digest check")
    return manifest
