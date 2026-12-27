"""Process durable Hugging Face import requests in one bounded downloader on the Simulation Computer.

Requests are rows of ``var/dozo/hub/imports.sqlite3`` written by ``dozo.hub.imports.Imports``.
``web/hub_api.ensure_worker`` starts one ``Worker`` thread per gateway process when the gateway
starts with an existing catalog and after each accepted submission, and wakes it. A file lock
lets only one worker across processes download at a time. Each transfer resolves the revision,
downloads into ``var/dozo/hub/staging``, verifies every file against its pinned identity and
then moves the snapshot to ``var/dozo/hub/snapshots/<workspace>/<cache key>``.

Row states move ``queued`` -> ``downloading`` -> ``ready`` or ``failed``; an operator can set
``cancelled`` while a row is queued or downloading, and the worker then abandons it.
"""

import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
import threading
import time

from . import provider
from .imports import CORRUPT


def _snapshot_key(row, commit, files):
    return hashlib.sha256(
        json.dumps([row["kind"], row["repository"], commit, sorted(files)]).encode()
    ).hexdigest()


class Interrupted(Exception):
    """Cancellation or graceful shutdown; neither is a provider failure."""


class Worker(threading.Thread):
    """Daemon thread that downloads queued imports one at a time, oldest first.

    Args:
        store: The ``dozo.hub.imports.Imports`` catalog of this installation.
        authority: The gateway account directory (``server.accounts``). Its ``ownership_write``
            confirms that the owner of an import is still an editor of its workspace and
            serializes the guarded catalog writes with account and workspace changes.
    """

    def __init__(self, store, authority):
        super().__init__(name="dozo-hub-import", daemon=True)
        self.store = store
        self.authority = authority
        self.wake = threading.Event()
        self.stopping = threading.Event()

    def stop(self):
        """Ask the worker to exit at its next check, without waiting for it.

        A transfer in progress stops at its next check and stays ``downloading``;
        ``recover`` requeues it the next time a worker starts.
        """
        self.stopping.set()
        self.wake.set()

    def recover(self):
        """Requeue interrupted transfers and remove leftovers of an earlier worker.

        Runs once after the worker takes the process lock. Rows left ``downloading`` go back to
        ``queued`` with verified files retained. Orphan staging and detached directories are removed, and snapshot
        directories that no row references are dropped. The resolved commit of a requeued row
        is kept, so the retry downloads the same commit.
        """
        # The process lock guarantees that no live worker owns these partial writes.
        with self.store.db(True) as db:
            db.execute(
                """UPDATE imports SET state='queued', updated=?
                          WHERE state='downloading'""",
                (time.time(),),
            )
            # Older workers could commit a retry while the original failed row still
            # referenced links to the published files. A ready selection supersedes both.
            retained, published = set(), set()
            for row in db.execute("SELECT * FROM imports WHERE commit_sha IS NOT NULL AND state IN ('queued','failed','ready')"):
                (published if row["state"] == "ready" else retained).add(self.store.staging(row))
            retained.difference_update(published)
        for path in (self.store.base / "staging").glob("*"):
            if path not in retained:
                self.store.discard(path)
        for path in self.store.base.glob("removed-*"):
            shutil.rmtree(path, ignore_errors=True)
        for folder in (self.store.base / "snapshots").glob("*/*"):
            self._reconcile_snapshot(folder.parent.name, folder.name)

    def _reconcile_snapshot(self, workspace, key):
        """Return a renamed but uncommitted snapshot to its pinned selection before removing it.

        Publication may have unlinked some or all staging names before SQLite rolled back.
        Keep the snapshot intact until every missing name is linked so recovery itself can
        be interrupted. The next transfer verifies every candidate against its publisher plan.
        """
        store = self.store
        folder = store.base / "snapshots" / workspace / key
        if folder.parent.is_symlink() or folder.is_symlink():
            return
        if folder.is_dir():
            with store.db() as db:
                references = list(db.execute("SELECT state,error FROM imports WHERE workspace=? AND cache=?",
                                             (workspace, key)))
                if any(ref["state"] != "failed" or ref["error"] != CORRUPT for ref in references):
                    return
                candidates = list(db.execute("""SELECT * FROM imports WHERE workspace=? AND cache IS NULL
                    AND commit_sha IS NOT NULL AND state IN ('queued','downloading','failed')
                    ORDER BY updated DESC""", (workspace,)))
            # Only the worker can publish a snapshot. Rebuild the pinned names outside the write lock.
            files = {path.relative_to(folder).as_posix(): path for path in folder.rglob("*")
                     if stat.S_ISREG(path.lstat().st_mode)}
            for row in candidates:
                if row["file_count"] != len(files) or _snapshot_key(row, row["commit_sha"], files) != key:
                    continue
                resume = store.staging(row)
                # The old manifest may itself be damaged. Treat recovered files as untrusted
                # staging inputs, bounded by this selection and rechecked by resume_file.
                if references and sum(p.lstat().st_size for p in files.values()) != row["total_bytes"]:
                    return
                if resume.is_symlink():
                    return
                resume.parent.mkdir(exist_ok=True)
                with tempfile.TemporaryDirectory(dir=resume.parent) as temp:
                    recovered = Path(temp) / "recovered"
                    recovered.mkdir(mode=0o700)
                    for name, path in files.items():
                        digest = hashlib.sha256(name.encode()).hexdigest()
                        if references:
                            # A quarantined original must not replace newer partial downloads.
                            # Links to this very snapshot survive an interrupted staging cleanup.
                            try:
                                staged = (resume / digest).lstat()
                            except FileNotFoundError:
                                pass
                            else:
                                if not os.path.samestat(staged, path.lstat()):
                                    return
                        os.link(path, recovered / digest, follow_symlinks=False)
                    with store.db(True) as db:
                        # The operator may have deleted the last failed import while the links were built.
                        if not db.execute("""SELECT 1 FROM imports WHERE id=? AND workspace=? AND commit_sha=?
                                AND cache IS NULL AND state IN ('queued','downloading','failed')""",
                                          (row["id"], workspace, row["commit_sha"])).fetchone():
                            continue
                        if db.execute("SELECT 1 FROM imports WHERE workspace=? AND cache=? AND state='ready'",
                                      (workspace, key)).fetchone():
                            return
                        if resume.exists() or resume.is_symlink():
                            os.rename(resume, Path(temp) / "old")
                        os.rename(recovered, resume)
                        # Failed references retain their manifest for the eventual repair. Detach
                        # the unpublished bytes here so every resume name has a single link.
                        os.rename(folder, Path(temp) / "unpublished")
                break
        store.drop_unused(workspace, key)

    def run(self):
        """Take the process lock, recover, then process the queue until ``stop`` is called.

        A worker that cannot take the lock polls for it every ``worker_poll_s`` seconds. After
        a transfer the next row starts immediately; an empty queue or a storage error waits for
        a wake-up or ``worker_poll_s`` seconds. Storage errors are logged and retried.
        """
        with (self.store.base / "worker.lock").open("a") as lock:
            while not self.stopping.is_set():
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    self.stopping.wait(self.store.limits["worker_poll_s"])
            else:
                return
            recovered = False
            while not self.stopping.is_set():
                self.wake.clear()
                try:
                    if not recovered:
                        self.recover()
                        recovered = True
                    if self.run_one():
                        continue
                except (sqlite3.Error, OSError):
                    logging.exception("Hub worker could not process its queue")
                self.wake.wait(self.store.limits["worker_poll_s"])

    def run_one(self):
        """Claim the oldest queued row and transfer it.

        Returns:
            bool: True when a row was claimed, whatever the outcome; False when the queue is
            empty.

        Validation failures and access denials are shown to the operator, cut to 400 characters.
        Storage and network exceptions are reported only by their type name.
        """
        with self.store.db(True) as db:
            row = db.execute("SELECT * FROM imports WHERE state='queued' ORDER BY created LIMIT 1").fetchone()
            if row is None:
                return False
            db.execute(
                "UPDATE imports SET state='downloading', updated=? WHERE id=?", (time.time(), row["id"])
            )
        try:
            self.transfer(row)
        except Interrupted:
            pass
        except Exception as error:
            # Network exceptions may contain private signed CDN URLs. Keep provider details local.
            if isinstance(error, ValueError) or (isinstance(error, PermissionError) and error.errno is None):
                message = str(error)[:400]
            else:
                message = (
                    f"Hugging Face transfer failed ({type(error).__name__}). Check connectivity and available storage."
                )
            # The state guard keeps a cancellation that landed during the transfer.
            with self.store.db(True) as db:
                db.execute(
                    "UPDATE imports SET state='failed', error=?, updated=? WHERE id=? AND state='downloading'",
                    (message, time.time(), row["id"]),
                )
        return True

    def active(self, db, identity):
        """Raise ``Interrupted`` when the worker is stopping or the row has left ``downloading``.

        An operator cancellation sets the row to ``cancelled``, so the next check abandons the
        transfer. Call it inside the transaction that performs the following write.
        """
        if (
            self.stopping.is_set()
            or not db.execute(
                "SELECT 1 FROM imports WHERE id=? AND state='downloading'", (identity,)
            ).fetchone()
        ):
            raise Interrupted()

    def transfer(self, row):
        """Download, verify and publish one claimed import row.

        The checks before planning, before the commit and size are recorded and at publication
        run under ``authority.ownership_write`` for the row's owner, so a transfer stops with
        ``PermissionError`` when the owner lost editor access to the workspace. A ready, intact
        snapshot with the same cache key is reused without a download.

        Raises:
            Interrupted: The worker is stopping or the operator cancelled the row.
            ValueError: Planning or verification failed, or the workspace quota or the free
                disk reserve would be exceeded. The message is shown to the operator.
            PermissionError: The owner lacks editor access to the workspace.
        """
        store, identity = self.store, row["id"]
        workspace, owner = row["workspace"], row["owner"]
        with self.authority.ownership_write(workspace, owner, owner), store.db() as db:
            self.active(db, identity)
        record = store.view(row)
        commit, files = provider.plan(record, json.loads(row["selection"]), store.limits)
        record["commit"] = commit
        total = sum(size for size, _ in files.values())
        # The snapshot directory is keyed by its content identity, so identical requests in one
        # workspace share a single verified copy.
        cache_key = _snapshot_key(row, commit, files)
        self._reconcile_snapshot(workspace, cache_key)
        destination = store.base / "snapshots" / workspace / cache_key
        with self.authority.ownership_write(workspace, owner, owner), store.db(True) as db:
            self.active(db, identity)
            db.execute(
                "UPDATE imports SET commit_sha=?, total_bytes=?, file_count=?, updated=? WHERE id=?",
                (commit, total, len(files), time.time(), identity),
            )
            cached = db.execute(
                "SELECT 1 FROM imports WHERE state='ready' AND workspace=? AND cache=? LIMIT 1",
                (workspace, cache_key),
            ).fetchone()
            # Storage already used by the workspace's other ready snapshots. A snapshot shared
            # by several rows counts once.
            used = db.execute(
                """SELECT COALESCE(SUM(bytes),0) FROM
                (SELECT MAX(total_bytes) AS bytes FROM imports WHERE workspace=? AND state='ready' AND cache<>? GROUP BY cache)""",
                (workspace, cache_key),
            ).fetchone()[0]
        if cached and store.intact(workspace, cache_key, len(files)):
            with self.authority.ownership_write(workspace, owner, owner), store.db(True) as db:
                self.active(db, identity)
                if db.execute("SELECT 1 FROM imports WHERE workspace=? AND cache=? AND state='ready'",
                              (workspace, cache_key)).fetchone():
                    self.publish(db, identity, cache_key, total)
                    return
        resume = store.staging(row, commit)
        # This transfer's final size already includes its own retained files.
        used += store.retained_bytes(workspace, resume)
        if used + total > store.limits["workspace_storage_bytes"]:
            raise ValueError("The import would exceed the workspace storage quota. Delete unused snapshots or failed imports.")
        resume.parent.mkdir(exist_ok=True)
        if resume.is_symlink():
            raise ValueError("Invalid import staging directory.")
        resume.mkdir(exist_ok=True, mode=0o700)
        try:
            self._stage(row, record, files, total, destination, cache_key, resume)
        except Exception:
            # Account for retained bytes immediately, even if the next transfer imports another repository.
            self._reconcile_snapshot(workspace, cache_key)
            raise
        finally:
            with store.db() as db:
                final = db.execute("SELECT state FROM imports WHERE id=?", (identity,)).fetchone()
            if resume.exists() and (not final or final["state"] == "cancelled" or not any(resume.iterdir())):
                store.discard(resume)

    def _stage(self, row, record, files, total, destination, cache_key, resume):
        store, identity = self.store, row["id"]
        workspace, owner = row["workspace"], row["owner"]
        with tempfile.TemporaryDirectory(dir=resume.parent) as temp:
            stage = Path(temp) / "snapshot"
            stage.mkdir()
            completed, last_report, manifest = 0, 0.0, []

            def progress(current):
                # Called with the bytes of the current file received so far. Stopping is checked
                # on every call; cancellation, the free-space reserve and the progress shown to
                # the operator are checked at most once per progress_interval_s seconds.
                nonlocal last_report
                now = time.monotonic()
                if self.stopping.is_set():
                    raise Interrupted()
                if now - last_report >= store.limits["progress_interval_s"]:
                    with store.db(True) as db:
                        self.active(db, identity)
                        if shutil.disk_usage(store.base).free < store.limits["min_free_disk_bytes"]:
                            raise ValueError("Free space fell below the configured reserve during import.")
                        db.execute(
                            "UPDATE imports SET downloaded_bytes=?, updated=? WHERE id=?",
                            (completed + current, time.time(), identity),
                        )
                    last_report = now

            # Only freshly verified files can reduce the free space needed for this transfer.
            # The snapshot uses hard links, so reusing one of these files costs no extra data bytes.
            verified = {}
            for name, spec in files.items():
                progress(0)
                cached = resume / hashlib.sha256(name.encode()).hexdigest()
                info = provider.resume_file(cached, name, spec, progress)
                if info is not None:
                    verified[name] = info
                    completed += spec[0]
            missing = total - completed
            if shutil.disk_usage(store.base).free < missing + store.limits["min_free_disk_bytes"]:
                raise ValueError("There is insufficient disk space for this import and the configured free-space reserve.")

            for name, spec in sorted(files.items()):
                progress(0)
                cached = resume / hashlib.sha256(name.encode()).hexdigest()
                info = verified.get(name)
                if info is None:
                    partial = Path(temp) / "download"
                    info = provider.download_file(record, name, spec, partial, store.limits["network_timeout_s"], progress)
                    partial.replace(cached)
                    completed += spec[0]
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                os.link(cached, target)
                manifest.append(info)
            with self.authority.ownership_write(workspace, owner, owner), store.db(True) as db:
                self.active(db, identity)
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.is_symlink():
                    raise ValueError("Invalid snapshot destination.")
                if destination.exists():
                    # No reader can open a failed snapshot. Detach it only after all new bytes are verified.
                    os.rename(destination, Path(temp) / "replaced-snapshot")
                os.rename(stage, destination)
                # An operator can restore a missing content directory by re-importing its revision.
                # The immutable key identifies the same files for all earlier ready records.
                db.execute("DELETE FROM snapshot_files WHERE workspace=? AND cache=?", (workspace, cache_key))
                store.index_files(db, workspace, cache_key, manifest)
                # Unlinking the staging names changes the snapshot files' ctime. Do it
                # before any reader can open the new snapshot, and fail closed on error.
                shutil.rmtree(resume)
                # Rows marked damaged for this snapshot become ready again: the verified bytes repair them.
                db.execute("UPDATE imports SET state='ready',error=NULL,updated=? "
                           "WHERE workspace=? AND cache=? AND state='failed' AND error=?",
                           (time.time(), workspace, cache_key, CORRUPT))
                self.publish(db, identity, cache_key, total)

    @staticmethod
    def publish(db, identity, cache_key, total):
        """Mark a still-downloading row ready and point it at its snapshot.

        Args:
            db: An open write transaction on the import catalog.
            identity: The import ID.
            cache_key: The snapshot directory name under the workspace.
            total: Size of the snapshot in bytes, recorded as the downloaded size.
        """
        db.execute(
            """UPDATE imports SET state='ready', cache=?, downloaded_bytes=?, updated=?
                      WHERE id=? AND state='downloading'""",
            (cache_key, total, time.time(), identity),
        )
