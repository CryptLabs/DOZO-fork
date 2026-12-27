"""Race, restart and artifact-integrity checks for the managed GPU workflow."""
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
import os
import sqlite3
import fcntl
import json
import multiprocessing
from pathlib import Path
import signal
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from dozo.core.records import file_hash
from dozo.data.integrity import IntegrityError
from dozo.core.research_config import ConfigChanged, research_config
from dozo.training import vla_runs as registry


def _hold(folder, operation, ready, release):
    """Keep the lock file of a checkpoint in another process until ``release``. None takes a shared guard."""
    from dozo.training.cards import vla_guard
    if operation is None:
        with vla_guard(folder):
            ready.set()
            release.wait(60)
    else:
        with (folder / "checkpoint-card.lock").open("a") as lock:
            fcntl.flock(lock, operation)
            ready.set()
            release.wait(60)


def _killed_while_copying(runs):
    with registry._staging(runs) as folder:
        (folder / "inputs").mkdir()
        (folder / "inputs/episode.npz").write_bytes(b"partial")
        os.kill(os.getpid(), signal.SIGKILL)


class VlaRunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = research_config()
        self.native = {"checkpoint": "/unused", "dataset_root": "/unused", "tasks": ["one"]}
        settings = {"recipes": [{"id": "lora", "label": "LoRA"}], "suites": [{"id":"task","label":"Task"}],
                    "execution": {"default_wall_time_s": 3600, "max_wall_time_s": 86400}, "metrics": [], "python": sys.executable, "gpu_index": 0}
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.rev = registry.digest([settings, {"lora": self.native, "task": {}}])
        stack.enter_context(patch.object(registry, "catalog", return_value=(settings, {"lora": self.native, "task": {}}, self.rev)))
        stack.enter_context(patch.object(registry, "readiness", return_value={"ready": True}))
        stack.enter_context(patch.object(registry.gpu_devices, "inventory", return_value=[dict(index=i, uuid=f"GPU-test-{i}", ready=True) for i in (0, 2)]))
        stack.enter_context(patch.object(registry.gpu_devices, "supports_ddp", return_value=True))
        self.process = stack.enter_context(patch.object(registry.subprocess, "Popen"))

    def submit(self, body=None, revision=None):
        return registry.launch(self.root, {"kind":"finetune", "recipe":"lora"} if body is None else body,
                               revision or self.rev, self.config, lambda refresh: {"ready": True})

    def test_final_metrics_validate_the_last_optimizer_observation(self):
        path = self.root / "metrics.jsonl"
        path.write_bytes(b'{"step":1,"loss":0.25}\n{"step":2,')
        self.assertEqual(len(registry.metric_history(path)), 1)
        with self.assertRaises(IntegrityError):
            registry.metric_history(path, finalized=True)
        path.write_bytes(b'{"step":1}\n{"step":2,"loss":0.0}')
        self.assertEqual([row["step"] for row in registry.metric_history(path, finalized=True)], [1, 2])
        for invalid in [b'[]', b'{"step":1,"loss":NaN}', b'{"step":2,"metrics":[1e999]}', b'{"step":0}']:
            path.write_bytes(b'{"step":1}\n' + invalid)
            with self.assertRaises(IntegrityError):
                registry.metric_history(path, finalized=True)

    def test_incomplete_trace_fails_publication_but_preserves_previous_steps(self):
        job = self.submit()
        folder = registry.run_path(self.root, job["id"])
        def incomplete(args, directory, env, leases, grace, wall_time):
            (directory / "metrics.jsonl").write_bytes(b'{"step":1,"loss":0.5}\n{"step":2')
            registry.write(directory / "report.json", {"steps":2})
            return True
        with patch.object(registry, "run_command", side_effect=incomplete):
            self.assertFalse(registry.execute(self.root, job["id"], sys.executable, []))
        detail = registry.detail(self.root, job["id"])
        self.assertEqual((detail["state"], detail["has_checkpoint"]), ("failed", False))
        self.assertIsNotNone(detail["metrics_warning"])
        self.assertEqual(detail["history"], [{"step":1, "loss":0.5}])
        self.assertFalse((folder / "artifacts.json").exists())
        (folder / "report.json").write_bytes(b'{"steps":')
        failed = registry.detail(self.root, job["id"])
        self.assertEqual(failed["output_warnings"], ["The report file is incomplete."])
        self.assertEqual(failed["history"], detail["history"])

    def test_worker_command_environment_and_leases_for_each_kind(self):
        parent = self.completed_fit()
        profile, configs, _ = registry.catalog()
        profile = {**profile, "python": "/fixture/openvla/python"}
        stage = dict(sample_settings={"steps": 10})
        model = dict(id="native", label="Foundation", stages={"pretrain": stage})
        configs = {**configs, "native.pretrain": dict(model=model, stage="pretrain", home=str(self.root))}
        revision = registry.digest([profile, configs])
        ready = dict(ready=True, min_gpus=1, max_gpus=1, min_total_memory_gib=0, min_memory_gib=0)
        binding = dict(id="examples", digest="c" * 64)
        cards = [dict(index=i, uuid=f"GPU-test-{i}", ready=True, memory_mib=1000) for i in (0, 2)]
        with (patch.object(registry, "catalog", return_value=(profile, configs, revision)),
              patch.object(registry.gpu_devices, "inventory", return_value=cards),
              patch.object(registry.foundation, "preflight", return_value=ready),
              patch.object(registry.foundation, "read_binding", return_value=binding),
              patch.object(registry.foundation, "with_parameters", return_value={"settings":{"steps": 20}}),
              patch.object(registry.foundation, "context"), patch.object(registry.foundation, "adapter")):
            cases = (
                (dict(kind="finetune", recipe="lora", gpu_indices=[0, 2]), "LoRA", profile["python"]),
                (dict(kind="benchmark", suite="task", parent_id=parent, gpu_indices=[2]), "Task", profile["python"]),
                (dict(kind="foundation", recipe="native.pretrain", dataset_id="examples", gpu_indices=[0]),
                 "Foundation · Pre-training", sys.executable),
            )
            for body, label, interpreter in cases:
                with self.subTest(kind=body["kind"]):
                    submitted = self.submit(body, revision)
                    self.assertEqual(submitted["label"], label)
                    self.assertEqual(submitted["gpu_indices"], body["gpu_indices"])
                    self.assertEqual(submitted["gpu_uuids"], [f"GPU-test-{i}" for i in body["gpu_indices"]])
                    if body["kind"] == "foundation":
                        self.assertEqual((submitted["requested_steps"], submitted["dataset_sha256"]), (20, binding["digest"]))
                    argv, options = self.process.call_args.args[0], self.process.call_args.kwargs
                    fds = options["pass_fds"]
                    self.assertEqual(len(fds), 2 + len(body["gpu_indices"]))  # Global, per-device and run leases.
                    self.assertEqual(argv, [sys.executable, "-m", "dozo.training.vla_runs", "--root", str(self.root),
                                            "--run", submitted["id"], "--python", interpreter, "--leases", *map(str, fds)])
                    self.assertEqual(options["env"], {**os.environ, "PYTHONPATH": str(registry.PACKAGE)})
                    self.assertEqual(options["cwd"], registry.PACKAGE)
                    self.assertTrue(options["start_new_session"])

    def test_admission_and_interruption(self):
        with self.assertRaises(ConfigChanged):
            self.submit(revision="old")
        for body in ({"kind": "program"}, {"kind": "finetune", "recipe": "../evil"},
                     {"kind": "benchmark", "suite": "task", "parent_id": "../job"}):
            with self.assertRaises((ValueError, KeyError)):
                self.submit(body)
        with (self.root / "logs/simulation-gpu.lock").open("a") as simulation:
            fcntl.flock(simulation, fcntl.LOCK_EX)
            with self.assertRaises(ConfigChanged):
                self.submit()
        self.process.assert_not_called()
        job = self.submit()
        self.assertEqual(registry.overview(self.root, True)["runs"][0]["state"], "interrupted")
        with self.assertRaises(KeyError):
            registry.detail(self.root, "../../secrets")
        (registry.run_path(self.root, job["id"]) / "config.json").write_text("{}")
        with self.assertRaises(IntegrityError):
            registry.detail(self.root, job["id"])

    def test_completed_run_reusable_and_tamper_rejected(self):
        job = self.submit()
        folder = registry.run_path(self.root, job["id"])
        def fake(args, directory, env, leases, grace, wall_time_s):
            c = directory / "checkpoint"
            c.mkdir()
            (c / "adapter_model.safetensors").write_bytes(b"fixed weights")
            (directory / "metrics.jsonl").write_text('{"step":1,"train_loss":2}\n')
            registry.write(directory / "report.json", {"steps":1})
            return True
        with patch.object(registry, "run_command", side_effect=fake):
            self.assertTrue(registry.execute(self.root, job["id"], sys.executable, []))
        result = registry.detail(self.root, job["id"])
        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["history"][0]["step"], 1)
        body = {"kind": "benchmark", "suite": "task", "parent_id": job["id"]}
        self.assertEqual(self.submit(body)["parent_artifact_digest"], result["artifact_digest"])
        (folder / "checkpoint/adapter_model.safetensors").write_bytes(b"changed")
        with self.assertRaises(IntegrityError):
            self.submit(body)
        (folder / "metrics.jsonl").write_text('{"step":99}\n')
        with self.assertRaises(IntegrityError):
            registry.detail(self.root, job["id"])

    def completed_fit(self):
        job = self.submit()
        def fake(args, directory, env, leases, grace, wall_time_s):
            package = directory / "checkpoint"
            package.mkdir()
            (package / "adapter_model.safetensors").write_bytes(b"fixture weights")
            (package / "README.md").write_bytes(b"notes")
            (directory / "metrics.jsonl").write_text('{"step":1,"train_loss":1}\n')
            registry.write(directory / "report.json", {"model":"fixture", "evaluation":{"adapted":{"action_mae":0.25}}})
            return True
        with patch.object(registry, "run_command", side_effect=fake):
            self.assertTrue(registry.execute(self.root, job["id"], sys.executable, []))
        return job["id"]

    def test_checkpoint_metadata_cas_download_visibility_and_completed_benchmark(self):
        from dozo.training import checkpoints
        identity = self.completed_fit()
        entry, = checkpoints.index(self.root, self.config)
        folder = registry.run_path(self.root, identity)
        self.assertEqual(entry["bytes"], 20)
        self.assertEqual(entry["metrics"]["action_mae"], 0.25)
        body = dict(digest=entry["digest"], revision=0, changes={"tags":["Try","try"], "starred":True})
        def edit(_):
            try:
                return checkpoints.update(self.root,self.config,identity,body)["revision"]
            except ConfigChanged:
                return 0
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(edit, range(2))), [0,1])
        child = self.submit({"kind":"benchmark", "suite":"task", "parent_id":identity})
        trashed = checkpoints.update(self.root,self.config,identity,{**body, "revision":1,"changes":{"trashed":True}})
        self.assertEqual(trashed["tags"],["Try"])
        self.assertFalse(registry.detail(self.root,identity)["has_checkpoint"])
        with self.assertRaises(KeyError):
            registry.resource(folder, registry.record(folder), "checkpoint/adapter_model.safetensors")
        with self.assertRaises(ValueError):
            self.submit({"kind":"benchmark", "suite":"task", "parent_id":identity})
        def score(args, directory, *_):
            registry.write(directory/"benchmark.json", {"kind":"offline","samples":3,"metrics":{"token_accuracy":0.0}})
            return True
        with patch.object(registry, "run_command", side_effect=score):
            self.assertTrue(registry.execute(self.root,child["id"],sys.executable,[]))
        entry, = checkpoints.index(self.root,self.config)
        self.assertEqual(entry["benchmarks"][0]["metrics"]["token_accuracy"],0.0)
        report = registry.detail(self.root, child["id"])["benchmark"]
        self.assertEqual(report, {"kind":"offline", "samples":3, "metrics":{"token_accuracy":0.0}, "tasks":[]})
        raw = registry.run_path(self.root, child["id"]) / "benchmark.json"
        self.assertNotIn("tasks", json.loads(raw.read_bytes()))
        with self.assertRaisesRegex(ConfigChanged,child["id"]):
            checkpoints.update(self.root,self.config,identity,dict(action="purge",revision=2,confirmation=identity,
                                                                  digest=entry["digest"],bytes=entry["bytes"]))
        checkpoints.update(self.root,self.config,identity,{**body, "revision":2,"changes":{"trashed":False}})
        self.assertEqual(registry.checkpoint(folder)["artifact_digest"],entry["digest"])

    def test_checkpoint_catalog_preserves_sealed_headline_and_protocol(self):
        from dozo.training import checkpoints
        parent = self.completed_fit()
        child = self.submit({"kind": "benchmark", "suite": "task", "parent_id": parent})
        report = {"kind": "offline", "samples": 3, "headline_metric": "translation_rmse",
                  "config_revision": "a" * 64, "metrics": {"translation_rmse": 0.0}}

        def score(args, directory, *_):
            registry.write(directory / "benchmark.json", report)
            return True

        with patch.object(registry, "run_command", side_effect=score):
            self.assertTrue(registry.execute(self.root, child["id"], sys.executable, []))
        for _ in range(2):
            entry, = checkpoints.index(self.root, self.config)
            benchmark, = entry["benchmarks"]
            self.assertEqual({key: benchmark[key] for key in report}, report)
            self.assertIsNone(benchmark["protocol_id"])

    def test_latest_attempt_is_the_same_record_in_the_registry_and_the_checkpoint(self):
        from dozo.training import checkpoints
        parent = self.completed_fit()
        entry, = checkpoints.index(self.root, self.config)
        # The fixture report names a model; a report without one still starts from published weights.
        self.assertEqual(entry["base_model"], "fixture")
        children = [self.submit({"kind": "benchmark", "suite": "task", "parent_id": parent}) for _ in range(2)]
        def score(args, directory, *_):
            registry.write(directory / "benchmark.json", {"kind": "offline", "samples": 3, "metrics": {"token_accuracy": 0.5}})
            return True
        with patch.object(registry, "run_command", side_effect=score):
            for child in children:
                self.assertTrue(registry.execute(self.root, child["id"], sys.executable, []))
        # A legacy record without the parent's weight digest, created at the same moment.
        legacy = "vla-" + "f" * 32
        folder = registry.run_path(self.root, legacy)
        folder.mkdir()
        registry.write(folder / "job.json", {**registry.record(registry.run_path(self.root, children[0]["id"])),
                                             "id": legacy, "parent_artifact_digest": None})
        for child in children:
            path = registry.run_path(self.root, child["id"]) / "job.json"
            registry.write(path, {**registry.record(path.parent), "created_at": 1000.0})
        registry.write(folder / "job.json", {**registry.record(folder), "created_at": 1000.0})
        runs = registry.registry_view(self.root)["runs"]
        latest = next(r for r in runs if r["kind"] == "benchmark")
        verified = sorted(c["id"] for c in children)[-1]
        self.assertEqual(latest["id"], verified)
        entry, = checkpoints.index(self.root, self.config)
        self.assertEqual([b["id"] for b in entry["benchmarks"]], sorted((c["id"] for c in children), reverse=True))
        self.assertEqual(entry["benchmarks"][0]["suite_label"], "Task")
        self.assertEqual(entry["unverified_benchmarks"], 1)

    def test_persisted_projections_preserve_scope_files_and_seals(self):
        from dozo.training import checkpoints
        first = self.completed_fit()
        other = self.completed_fit()
        with ThreadPoolExecutor(3) as pool:
            snapshots = list(pool.map(lambda _: checkpoints.index(self.root, self.config), range(3)))
        self.assertEqual(snapshots, [snapshots[0]] * 3)
        self.assertEqual({r["id"] for r in snapshots[0]}, {first, other})
        only_first = lambda kind, key: key == first
        saved = registry.detail(self.root, first)
        with (patch.object(registry, "artifact_manifest", side_effect=AssertionError("reopened inventory")),
              patch.object(registry, "metric_rows", side_effect=AssertionError("rescanned metrics")),
              patch.object(registry, "record", wraps=registry.record) as record):
            view = registry.registry_view(self.root, lambda key: key == first)
            row, = checkpoints.index(self.root, self.config, only_first)
            self.assertEqual([r["id"] for r in view["runs"]], [first])
            self.assertEqual(row["id"], first)
            record.assert_not_called()
            self.assertEqual(registry.detail(self.root, first), saved)
        folder = registry.run_path(self.root, first)
        (folder / "checkpoint/adapter_model.safetensors").unlink()
        row, = checkpoints.index(self.root, self.config, only_first)
        self.assertIsNone(row["bytes"])
        self.assertTrue(any(f["url"] is None for f in row["files"]))
        report = folder / "report.json"
        report.write_bytes(report.read_bytes().replace(b"0.25", b"0.15"))
        with self.assertLogs(level="WARNING"):
            damaged, = checkpoints.index(self.root, self.config, only_first)
        self.assertEqual((damaged["state"], damaged["files"]), ("unreadable", []))
        with self.assertRaises(IntegrityError):
            registry.detail(self.root, first)
        self.assertEqual([r["id"] for r in checkpoints.index(self.root, self.config, lambda kind, key: key == other)], [other])

    def test_a_damaged_record_is_a_row_of_its_own_and_hides_no_other_run(self):
        from dozo.assistant import tools
        from dozo.training import checkpoints
        kept, *damaged = (self.completed_fit() for _ in range(4))
        for identity, content in zip(damaged, (b"", b"[]", json.dumps({"id": damaged[2], "state": "completed"}).encode())):
            (registry.run_path(self.root, identity) / "job.json").write_bytes(content)
        with self.assertLogs(level="WARNING") as log:
            for view in (registry.registry_view(self.root), registry.overview(self.root, True)):
                self.assertEqual([row["id"] for row in view["runs"]][0], kept)  # Rows without a time come last.
                rows = {row["id"]: row for row in view["runs"][1:]}
                self.assertEqual(rows.keys(), set(damaged))
                for row in rows.values():
                    self.assertEqual((row["state"], row["created_at"], row["has_checkpoint"]), ("unreadable", None, False))
                    self.assertIn("job.json", row["error"])
            self.assertEqual([row["id"] for row in checkpoints.index(self.root, self.config)], [kept])
        self.assertEqual(len(log.output), 3)  # Once per record, not once per poll.
        self.assertEqual([row["id"] for row in registry.registry_view(self.root, lambda key: key == kept)["runs"]], [kept])
        listed = tools.runs_list(SimpleNamespace(root=self.root, include=None))
        self.assertEqual({row["id"] for row in json.loads(listed["text"])}, {kept, *damaged})
        for identity in damaged:
            with self.subTest(content=(registry.run_path(self.root, identity) / "job.json").read_bytes()):
                with self.assertRaisesRegex(IntegrityError, "Restore its job.json"):
                    registry.detail(self.root, identity)
                with self.assertRaisesRegex(tools.ToolError, "Restore its job.json"):
                    tools.run_detail(SimpleNamespace(root=self.root, include=None), identity)
        with self.assertRaises(KeyError):
            registry.detail(self.root, "vla-" + "0" * 32)

    def test_damaged_card_keeps_other_checkpoints_visible(self):
        from dozo.training import checkpoints
        runs = [self.completed_fit() for _ in range(5)]
        (registry.run_path(self.root, runs[2]) / "checkpoint-card.json").write_bytes(b"{")
        with self.assertLogs(level="WARNING"):
            rows = checkpoints.index(self.root, self.config)
        self.assertEqual({r["id"] for r in rows}, set(runs))
        self.assertEqual([r["id"] for r in rows if r["state"] == "unreadable"], [runs[2]])

    def test_a_row_names_the_card_or_the_failed_purge_that_makes_a_run_unreadable(self):
        kept, card, purge = (self.completed_fit() for _ in range(3))
        (registry.run_path(self.root, card) / "checkpoint-card.json").write_bytes(b"")
        folder = registry.run_path(self.root, purge)
        registry.write(folder / "checkpoint-card.json", {"revision": 2, "tags": [], "starred": False, "trashed": True,
                                                         "purged": True, "purge_pending": True})
        (folder / "checkpoint/adapter_model.safetensors").write_bytes(b"changed")
        with self.assertLogs(level="WARNING"):
            rows = {row["id"]: row for row in registry.registry_view(self.root)["runs"]}
        self.assertEqual({key: row["state"] for key, row in rows.items()}, {kept: "completed", card: "unreadable", purge: "unreadable"})
        self.assertIn("checkpoint-card.json", rows[card]["error"])
        self.assertEqual(rows[purge]["error"], "A weight package file failed its SHA-256 check.")

    def test_notification_reads_skip_finished_folders_and_files_and_check_scope_live(self):
        index = registry.NoticeRegistry()
        parent = self.completed_fit()
        other = self.completed_fit()
        child = "vla-" + "d"*32
        folder = registry.run_path(self.root, child)
        folder.mkdir()
        registry.write(folder / "job.json", {"id":child, "kind":"benchmark","parent_id":parent,
                                            "state":"completed","suite":"held-out","has_checkpoint":False,"label":"Test"})
        with patch.object(registry, "open_native", wraps=registry.open_native) as reads:
            self.assertEqual({r["id"] for r in index.read(self.root, None, 300)["runs"]}, {parent, other, child})
            self.assertEqual([call.args[0].name for call in reads.call_args_list], ["job.json"]*3)
            reads.reset_mock()
            only = index.read(self.root, lambda identity: identity != parent, 300)
            self.assertEqual([row["id"] for row in only["runs"]], [other])
            reads.assert_not_called()
            active = self.submit()
            with (registry.run_path(self.root, active["id"]) / "owner.lock").open("a") as owner:
                fcntl.flock(owner, fcntl.LOCK_EX)
                rows = index.read(self.root, None, 300)["runs"]
                self.assertEqual([r["state"] for r in rows if r["id"] == active["id"]], ["starting"])
                self.assertTrue(all(call.args[0].parent.name == active["id"] for call in reads.call_args_list
                                    if call.args[0].name == "job.json" and call.args[0].parent.name != parent))
            self.assertEqual(next(r["state"] for r in index.read(self.root,None,300)["runs"] if r["id"]==active["id"]), "interrupted")
            invalid = registry.run_path(self.root, "vla-" + "e"*32)
            invalid.mkdir()
            (invalid / "job.json").symlink_to(folder / "job.json")
            self.assertEqual({r["id"] for r in index.read(self.root, None, 300)["runs"]},
                             {parent, other, child, active["id"]})

    def test_warmup_never_claims_a_lease_or_recovers_a_pending_purge(self):
        from dozo.training import checkpoints
        self.completed_fit()
        saved = self.completed_fit()
        active = self.submit()
        folder = registry.run_path(self.root, saved)
        pending = {"revision": 2, "tags": [], "starred": False, "trashed": True, "purged": True, "purge_pending": True}
        registry.write(folder / "checkpoint-card.json", pending)
        with (patch.object(checkpoints, "_evidence", side_effect=AssertionError("opened a saved report at startup")),
              patch.object(registry, "locked", side_effect=AssertionError("checked worker lease")),
              patch.object(checkpoints, "_finish_purge", side_effect=AssertionError("started deletion"))):
            checkpoints.warm_registry(self.root)
        self.assertTrue((folder / "checkpoint/adapter_model.safetensors").exists())
        self.assertEqual(registry.read(folder / "checkpoint-card.json"), pending)
        self.assertEqual(registry.read(registry.run_path(self.root, active["id"]) / "job.json")["state"], "starting")

    def test_damaged_derived_database_falls_back_to_verified_receipts(self):
        from dozo.training import checkpoints
        key = self.completed_fit()
        row, = checkpoints.index(self.root, self.config)
        path = self.root / "var/dozo/training/registry-v1.sqlite3"
        # A valid JSON payload substituted for another run must also lose its cache hit.
        with sqlite3.connect(path) as db:
            db.execute("UPDATE projections SET data=replace(data,?,?) WHERE kind='run'", (key, "vla-" + "a" * 32))
        db.close()
        self.assertEqual(registry.registry_view(self.root)["runs"][0]["id"], key)
        path.write_bytes(b"incomplete cache")
        self.assertEqual(registry.registry_view(self.root)["runs"][0]["id"], key)
        self.assertEqual(checkpoints.index(self.root, self.config), [row])
        (registry.run_path(self.root, key) / "report.json").write_bytes(b"{}")
        with self.assertLogs(level="WARNING"):
            damaged, = checkpoints.index(self.root, self.config)
        self.assertEqual((damaged["state"], damaged["files"]), ("unreadable", []))

    def test_permanent_delete_requires_confirmation_and_recovers_partial_unlinks(self):
        from dozo.training import checkpoints
        identity = self.completed_fit()
        entry, = checkpoints.index(self.root,self.config)
        folder = registry.run_path(self.root,identity)
        checkpoints.update(self.root,self.config,identity,dict(revision=0,digest=entry["digest"],changes={"trashed":True}))
        body=dict(action="purge",confirmation=identity,revision=1,bytes=entry["bytes"],digest=entry["digest"])
        for wrong in ({"confirmation":"wrong"},{"revision":0},{"bytes":1}):
            with self.assertRaises((ValueError,ConfigChanged)):
                checkpoints.update(self.root,self.config,identity,{**body,**wrong})
        extra = self.root / "external-weight"
        os.link(folder/"checkpoint/adapter_model.safetensors",extra)
        with self.assertRaisesRegex(ConfigChanged,"hard link"):
            checkpoints.update(self.root,self.config,identity,body)
        self.assertTrue(extra.is_file())
        extra.unlink()
        with patch.object(checkpoints,"_finish_purge",side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                checkpoints.update(self.root,self.config,identity,body)
        (folder/"checkpoint/README.md").unlink()
        result,=checkpoints.index(self.root,self.config)
        self.assertFalse((folder/"checkpoint").exists())
        self.assertEqual(checkpoints.update(self.root,self.config,identity,body), result["card"])
        self.assertEqual((result["bytes"],result["card"]["removed_files"],result["card"]["removed_bytes"]), (0,2,20))
        self.assertEqual(result["metrics"]["action_mae"],0.25)
        self.assertEqual(registry.detail(self.root,identity)["report"]["model"],"fixture")
        with self.assertRaises(ConfigChanged):
            checkpoints.update(self.root,self.config,identity,dict(revision=2,digest=entry["digest"],changes={"trashed":False}))

    def test_purge_recovery_rejects_ambiguous_or_borrowed_journals(self):
        from dozo.training import checkpoints
        source = self.completed_fit()
        entry, = checkpoints.index(self.root, self.config)
        checkpoints.update(self.root, self.config, source, dict(revision=0, digest=entry["digest"], changes={"trashed": True}))
        request = dict(action="purge", confirmation=source, revision=1, bytes=entry["bytes"], digest=entry["digest"])
        with patch.object(checkpoints, "_finish_purge", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            checkpoints.update(self.root, self.config, source, request)
        original = registry.run_path(self.root, source) / "checkpoint-card.json"
        pending = registry.read(original)
        # A legacy receipt cannot identify its run. Only an authorized retry may bind it.
        legacy = {k: v for k, v in pending.items() if k != "purge_source"}
        other = {}
        for mode in ("text", "trash", "purged", "missing", "copied", "symlink", "linked",
                     "unbound", "oversized", "incomplete", "bad_time"):
            identity = self.completed_fit()
            folder = registry.run_path(self.root, identity)
            card = folder / "checkpoint-card.json"
            other[identity] = folder
            if mode == "symlink":
                card.symlink_to(original)
            elif mode == "linked":
                registry.write(self.root / "external-journal", legacy)
                os.link(self.root / "external-journal", card)
            elif mode == "copied":
                registry.write(card, pending)
            elif mode == "unbound":
                registry.write(card, legacy)
            elif mode == "oversized":
                registry.write(card, {**pending, "purge_source": {"id": identity, "digest": registry.read(folder / "job.json")["artifact_digest"]},
                                      "removed_bytes": 4116})
            elif mode in ("incomplete", "bad_time"):
                receipt = dict(pending, purge_source={"id": identity, "digest": registry.read(folder / "job.json")["artifact_digest"]})
                if mode == "incomplete":
                    del receipt["revision"]
                else:
                    receipt["purged_at"] = False
                registry.write(card, receipt)
            elif mode == "missing":
                registry.write(card, {**legacy, "removed_bytes": None})
            else:
                field = {"text": "purge_pending", "trash": "trashed", "purged": "purged"}[mode]
                registry.write(card, {**legacy, field: "false" if mode == "text" else False})
        registry.write(original, legacy)
        with self.assertLogs(level="WARNING"):
            rows = {row["id"]: row for row in checkpoints.index(self.root, self.config)}
        self.assertEqual(rows[source]["state"], "unreadable")
        self.assertTrue((original.parent / "checkpoint/adapter_model.safetensors").is_file())
        with self.assertRaises(ValueError):
            checkpoints.update(self.root, self.config, source, dict(request, confirmation="wrong"))
        self.assertEqual(registry.read(original), legacy)
        with self.assertRaises(ConfigChanged):
            checkpoints.update(self.root, self.config, source, dict(request, bytes=1))
        self.assertTrue((original.parent / "checkpoint/adapter_model.safetensors").is_file())
        (original.parent / "checkpoint/README.md").unlink()
        recovered = checkpoints.update(self.root, self.config, source, request)
        self.assertTrue(recovered["purged"])
        self.assertFalse((original.parent / "checkpoint").exists())
        for identity, folder in other.items():
            self.assertTrue((folder / "checkpoint/adapter_model.safetensors").is_file())
            self.assertEqual((rows[identity]["state"], rows[identity]["files"]), ("unreadable", []))

    def test_a_purge_beside_a_damaged_record_is_refused_with_its_reason(self):
        from dozo.training import checkpoints
        identity, other = self.completed_fit(), self.completed_fit()
        entry = next(row for row in checkpoints.index(self.root, self.config) if row["id"] == identity)
        checkpoints.update(self.root, self.config, identity, dict(revision=0, digest=entry["digest"], changes={"trashed": True}))
        body = dict(action="purge", confirmation=identity, revision=1, bytes=entry["bytes"], digest=entry["digest"])
        record = registry.run_path(self.root, other) / "job.json"
        content = record.read_bytes()
        for damaged in (b"", b"[]", b"{}"):
            record.write_bytes(damaged)
            with (self.subTest(damaged=damaged), self.assertLogs("dozo.training.checkpoints", "WARNING") as log,
                  self.assertRaisesRegex(ConfigChanged, "record of another run cannot be read") as refused):
                checkpoints.update(self.root, self.config, identity, body)
            self.assertIn(other, log.output[0])
            self.assertNotIn(other, str(refused.exception))
        self.assertTrue((registry.run_path(self.root, identity) / "checkpoint/adapter_model.safetensors").is_file())
        record.write_bytes(content)
        self.assertTrue(checkpoints.update(self.root, self.config, identity, body)["purged"])

    def test_concurrent_restore_and_purge_publish_one_consistent_outcome(self):
        from dozo.training import checkpoints
        identity=self.completed_fit()
        row,=checkpoints.index(self.root,self.config)
        change={"revision":0,"digest":row["digest"],"changes":{"trashed":True}}
        checkpoints.update(self.root,self.config,identity,change)
        requests=[{**change,"revision":1,"changes":{"trashed":False}},
                  dict(action="purge",confirmation=identity,revision=1,bytes=row["bytes"],digest=row["digest"])]
        def attempt(request):
            try:
                return checkpoints.update(self.root,self.config,identity,request)
            except ConfigChanged:
                return None
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(attempt,requests))
        self.assertEqual(sum(r is not None for r in results),1)
        latest,=checkpoints.index(self.root,self.config)
        kept=not latest["card"]["trashed"]
        self.assertEqual(registry.detail(self.root,identity)["has_checkpoint"],kept)
        self.assertEqual(latest["bytes"],row["bytes"] if kept else 0)
        self.assertEqual(latest["metrics"],row["metrics"])

    def held(self, folder, operation=None):
        """Another process that holds the checkpoint. Returns the event that ends it."""
        ctx = multiprocessing.get_context("spawn")
        ready, release = ctx.Event(), ctx.Event()
        process = ctx.Process(target=_hold, args=(folder, operation, ready, release))
        process.start()
        self.addCleanup(process.join, 30)
        self.addCleanup(release.set)
        self.assertTrue(ready.wait(30))
        return release

    def test_a_session_keeps_the_weights_and_blocks_no_reader_or_launch(self):
        from dozo.training import checkpoints
        identity = self.completed_fit()
        entry, = checkpoints.index(self.root, self.config)
        folder = registry.run_path(self.root, identity)
        trash = dict(digest=entry["digest"], revision=0, changes={"trashed": True})
        checkpoints.update(self.root, self.config, identity, trash)
        checkpoints.update(self.root, self.config, identity, {**trash, "revision": 1, "changes": {"trashed": False}})
        release = self.held(folder)
        started = time.monotonic()
        self.assertEqual([row["id"] for row in checkpoints.index(self.root, self.config)], [identity])
        self.assertEqual(self.submit({"kind": "benchmark", "suite": "task", "parent_id": identity})["state"], "starting")
        purge = dict(action="purge", confirmation=identity, revision=2, bytes=entry["bytes"], digest=entry["digest"])
        for body in ({**trash, "revision": 2}, purge):
            with self.assertRaisesRegex(ConfigChanged, "in use"):
                checkpoints.update(self.root, self.config, identity, body)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(registry.read(folder / "checkpoint-card.json")["revision"], 2)
        release.set()
        self.assertTrue(checkpoints.update(self.root, self.config, identity, {**trash, "revision": 2})["trashed"])

    def test_the_exclusive_lock_of_an_earlier_release_is_respected(self):
        from dozo.training import checkpoints
        identity = self.completed_fit()
        entry, = checkpoints.index(self.root, self.config)
        release = self.held(registry.run_path(self.root, identity), fcntl.LOCK_EX)
        with self.assertRaisesRegex(ConfigChanged, "in use"):
            checkpoints.update(self.root, self.config, identity, dict(digest=entry["digest"], revision=0, changes={"starred": True}))
        with ThreadPoolExecutor(1) as pool:
            launch = pool.submit(self.submit, {"kind": "benchmark", "suite": "task", "parent_id": identity})
            time.sleep(.3)
            self.assertFalse(launch.done())
            release.set()
            self.assertEqual(launch.result(30)["state"], "starting")

    def test_a_launch_removes_the_copied_recordings_of_a_killed_launch(self):
        runs = self.root / "var/dozo/vla/runs"
        runs.mkdir(parents=True)
        killed = multiprocessing.get_context("spawn").Process(target=_killed_while_copying, args=(runs,))
        killed.start()
        killed.join(30)
        self.assertEqual(killed.exitcode, -signal.SIGKILL)
        abandoned, = runs.glob(".prepare-*")
        # A folder of an earlier release has no lock. A launch that still copies made it less than a day ago.
        old, recent, other = runs / ".prepare-old", runs / ".prepare-recent", runs / "notes"
        for folder in (old, recent, other):
            folder.mkdir()
        for folder in (old, other):
            os.utime(folder, (time.time() - 90000,) * 2)
        native = {**self.native, "input": "scene_demonstrations"}
        settings = registry.catalog()[0]
        rev = registry.digest([settings, {"lora": native, "task": {}}])

        def record(root, run, target):
            self.assertFalse(abandoned.exists() or old.exists())
            self.assertTrue(recent.exists() and other.exists())
            with registry._staging(runs):  # A second launch keeps the folder of this one.
                self.assertTrue(target.is_dir())
            (target / "demonstrations.json").write_bytes(b"{}")
            return {"run_id": run, "manifest_sha256": file_hash(target / "demonstrations.json")}

        def space(directory):  # The abandoned copy fills the volume.
            return SimpleNamespace(f_bavail=0 if abandoned.exists() else 1 << 30, f_frsize=1, f_files=0)

        with (patch.object(registry, "catalog", return_value=(settings, {"lora": native, "task": {}}, rev)),
              patch.object(registry, "pin_scene_recording", side_effect=record), patch.object(registry.os, "statvfs", side_effect=space)):
            job = self.submit({"kind": "finetune", "recipe": "lora", "scene_run_id": "scene-run-" + "a" * 32}, rev)
        folder = registry.run_path(self.root, job["id"])
        self.assertEqual((folder / "inputs/demonstrations.json").read_bytes(), b"{}")
        self.assertEqual(list(runs.glob(".prepare-*")), [recent])

    def test_active_cancel_only_targets_named_run(self):
        job = self.submit()
        folder = registry.run_path(self.root, job["id"])
        with (folder / "owner.lock").open("a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            self.assertTrue(registry.cancel(self.root, job["id"], self.rev)["cancel_requested"])
        self.assertTrue((folder / "cancel.requested").exists())
