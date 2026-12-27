"""Exercise hot gateway reads through the same request and file boundaries as the operator."""

import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import notification_api
import rsi_api
import workbench_insights
from dozo.hardware import sources
from dozo.model_arena import lab


class ReadCostTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_idle_catalog_handle_reuses_wal_without_pinning_grants_or_checkpoints(self):
        from resource_catalog import ResourceCatalog
        catalog = ResourceCatalog(self.root)
        wal = Path(str(catalog.file) + "-wal")
        with catalog.keep_open():
            self.assertTrue(wal.is_file())
            self.assertIsNone(catalog.entry("dataset", "v1"))
            catalog.record("dataset", "v1", "lab", "alice")
            reader = ResourceCatalog(self.root)
            self.assertEqual(reader.entry("dataset", "v1")["workspace"], "lab")
            with catalog.db(True) as writer:
                writer.execute("UPDATE resources SET archived=1")
            self.assertTrue(reader.entry("dataset", "v1")["archived"])
            with catalog.db() as db:
                db.execute("PRAGMA busy_timeout=0")
                self.assertEqual(tuple(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()), (0, 0, 0))
            self.assertTrue(wal.is_file())
        self.assertFalse(wal.exists())

    def test_optional_catalog_handle_does_not_block_startup_or_authorize_reads(self):
        from preview_server import http_log, serve_gateway
        from resource_catalog import ResourceCatalog
        path = self.root / "var/dozo/access/resources.sqlite3"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"corrupt fixture")
        served = Mock()
        with self.assertLogs(http_log, level="WARNING") as logs:
            serve_gateway(served, self.root)
        served.assert_called_once_with()
        self.assertNotIn(str(path), str(logs.output))
        self.assertEqual(path.read_bytes(), b"corrupt fixture")
        with self.assertRaises(sqlite3.DatabaseError):
            ResourceCatalog(self.root).entry("dataset", "v1")

    def test_catalog_handle_never_restarts_a_failed_listener(self):
        from preview_server import serve_gateway
        served = Mock(side_effect=OSError("listener failed"))
        with self.assertRaisesRegex(OSError, "listener failed"):
            serve_gateway(served, self.root)
        served.assert_called_once_with()

    def test_latest_completed_generation_bounds_carried_reads(self):
        base = self.root / "generations"
        for g in range(25):
            folder = base / str(g)
            folder.mkdir(parents=True)
            (folder / "decision.json").write_text(json.dumps({"generation": g}))
            (folder / "carried.json").write_text(json.dumps({"replay": "x" * 94000, "residuals": [g]}))
        read_bytes, reads = Path.read_bytes, {}

        def count(path):
            data = read_bytes(path)
            reads[path] = reads.get(path, 0) + len(data)
            return data

        with patch.object(Path, "read_bytes", count):
            response = rsi_api._generations(self.root, "lab", {"generation": 24}, base)
        self.assertEqual(response["calibration"]["residuals"], [23])
        self.assertLess(sum(reads.values()), 100_000)
        (base / "23/carried.json").unlink()
        response = rsi_api._generations(self.root, "lab", {"generation": 24}, base)
        self.assertEqual(response["calibration"]["residuals"], [22])

    def test_notifications_share_queue_and_machine_reads_within_one_request(self):
        registry = Mock()
        registry.machines.return_value = [{"id": "worker"}]
        store = Mock()
        store.preferences.return_value = {}
        resources = [{"type": kind, "id": "worker"} for kind in ("machine", "training")] * 50
        store.listing.side_effect = lambda *_: {"items": [
            {"resource": resource, "workspace": "legacy"} for resource in resources]}
        server = SimpleNamespace(launch_root=self.root, notification_store=store, compute_registry=registry)
        handler = SimpleNamespace(server=server, command="GET", path="/api/notifications", json_reply=lambda _, body: body)
        actor = {"user": "researcher", "workspaces": [{"name": "Lab", "id": "legacy"}]}
        with patch.object(notification_api, "ensure_watcher"), patch("sqlite3.connect", wraps=sqlite3.connect) as connect:
            first = notification_api.serve(handler, handler.path, actor)
            self.assertEqual(sum(item["available"] for item in first["items"]), 50)
            self.assertLessEqual(connect.call_count, 5)
            registry.machines.assert_called_once()
            registry.machines.return_value = []
            second = notification_api.serve(handler, handler.path, actor)
            self.assertFalse(any(item["available"] for item in second["items"]))
            self.assertEqual(registry.machines.call_count, 2)

    def test_results_reopen_only_the_changed_file_and_live_runs(self):
        row = {"id": "web-mujoco-0123456789ab", "state": "completed"}
        folder = self.root / row["id"]
        folder.mkdir()
        paths = [folder / f"result-{n}.json" for n in range(4)]
        for path in paths:
            path.write_text('{"value":1}')
        def values():
            return [workbench_insights._native(self.root, row, path.name)["value"] for path in paths]
        with patch.object(workbench_insights, "read", wraps=workbench_insights.read) as read:
            self.assertEqual(values(), values())
            self.assertEqual(read.call_count, 4)
            replacement = folder / "revised.json"
            replacement.write_text('{"value":2}')
            replacement.replace(paths[2])
            self.assertEqual(values(), [1, 1, 2, 1])
            self.assertEqual(read.call_count, 5)
            row["state"] = "running"
            values()
            self.assertEqual(read.call_count, 9)

    def test_transient_read_does_not_poison_an_unchanged_terminal_result(self):
        row = {"id": "web-mujoco-0123456789ab", "state": "completed"}
        folder = self.root / row["id"]
        folder.mkdir()
        result = folder / "result.json"
        result.write_text('{"model":"known"}')
        failures = [OSError("temporary"), b"{", b"[]"]
        with patch.object(Path, "read_bytes", side_effect=[*failures, result.read_bytes()]) as read:
            for _ in failures:
                self.assertEqual(workbench_insights._native(self.root, row, result.name), {})
            for _ in range(2):
                self.assertEqual(workbench_insights._native(self.root, row, result.name), {"model": "known"})
            self.assertEqual(read.call_count, len(failures) + 1)

    def test_source_tree_cache_separates_commits(self):
        cache = self.root / "var/dozo/hardware/sources"
        cache.mkdir(parents=True)
        with patch.object(sources.json, "loads", wraps=json.loads) as parse:
            for commit in ["a" * 40, "b" * 40]:
                path = cache / f"github-lab--arm-{commit}.json"
                path.write_text(json.dumps([commit]))
                for _ in range(2):
                    self.assertEqual(sources._git_tree(self.root, {"repository": "lab/arm", "commit": commit}), [commit])
            self.assertEqual(parse.call_count, 2)

    def test_two_hundred_offline_scores_reuse_trace_summaries(self):
        frame = {"episode": 0, "frame": 0, "prediction": [0] * 7, "target": [0] * 7}
        traces = [self.root / f"actions-{n}.jsonl" for n in range(200)]
        for path in traces:
            path.write_text(json.dumps(frame) + "\n")
        self.addCleanup(lab.action_summary.cache_clear)
        with patch.object(lab, "open_native", wraps=lab.open_native) as read:
            for _ in range(2):
                for path in traces:
                    _, (_, frames, episodes), error, _ = lab.action_summary(path, lab.signature(path), True)
                    self.assertEqual((frames, episodes, error), (1, 1, 0.0))
            self.assertEqual(read.call_count, 200)
