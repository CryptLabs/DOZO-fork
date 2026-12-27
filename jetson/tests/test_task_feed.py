import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from task_feed import event, hardware, runs  # noqa: E402


class TaskFeedTests(unittest.TestCase):
    def test_independent_runs_failure_and_stale_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            a, b = "a" * 32, "b" * 32
            event(a, "preview", "capture", {}, path)
            event(b, "observe", "capture", {}, path)
            event(a, "preview", "model", {}, path)
            event(a, "preview", "failed", {}, path)
            rows = {r["id"]: r for r in runs(path, time.time() + 241)}
            self.assertEqual(rows[a]["stage"], "model")
            self.assertEqual(rows[a]["state"], "failed")
            self.assertFalse(rows[b]["fresh"])
            with self.assertRaises(ValueError):
                event(a, "preview", "complete", {}, path)

    def test_custom_method_and_stages_preserve_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            key = "c" * 32
            event(
                key,
                "experiment",
                "estimate_pose",
                {"frames": 2},
                path,
                name="Block tracking",
                method="Color baseline",
                domain="Camera",
            )
            event(key, "experiment", "complete", {"targets": 1}, path)
            row = runs(path, time.time())[0]
            self.assertEqual(row["method"], "Color baseline")
            self.assertEqual(row["result"], {"frames": 2, "targets": 1})
            self.assertEqual(row["stage"], "estimate_pose")

    def test_observation_scripts_publish_their_stages_on_the_installed_station(self):
        repo = Path(__file__).resolve().parents[2]
        scripts = repo / "scripts/roarm_observation"
        for name, publish, mode in (("run.sh", "notify", "observe"), ("run_pair.sh", "event", "matched")):
            with self.subTest(script=name), tempfile.TemporaryDirectory() as tmp:
                root, key = Path(tmp), "d" * 32
                station, out = root / "station", root / "out"
                station.mkdir()
                (station / "src").symlink_to(repo / "jetson/src")
                out.mkdir()
                (out / "comparison.json").write_text('{"motor_commands":0,"targets":1}')
                # The remote shell of the station runs here.
                ssh = root / "bin/ssh"
                ssh.parent.mkdir()
                ssh.write_text('#!/bin/sh\nfor command; do :; done\nexec sh -c "$command"\n')
                ssh.chmod(0o755)
                # The script's own functions, without the hosts and the robot that the rest of it needs.
                functions = re.findall(r"(?ms)^(?:jssh|%s)\(\) ?\{(?:[^\n]*\}$|.*?^\}$)" % publish, (scripts / name).read_text())
                self.assertEqual(len(functions), 2)
                names = dict(here=scripts, workcell=station, feed=station / "src/task_feed.py", out=out, id=key, run_id=key,
                             arm="station", jetson="station", method="Color baseline", task_mode=mode, task_metadata="")
                done = subprocess.run(["bash", "-euo", "pipefail", "-c", "\n".join((*functions, publish + " capture", publish + " complete"))],
                                      env={**os.environ, **{k: str(v) for k, v in names.items()}, "PYTHONPATH": str(repo / "web"),
                                           "PATH": f"{ssh.parent}:{os.environ['PATH']}"},
                                      capture_output=True, text=True, timeout=30)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                record = json.loads((station / "captures/tasks" / (key + ".json")).read_text())
                self.assertEqual((record["mode"], record["stage"], record["state"]), (mode, "capture", "complete"))

    def test_recent_comparison_survives_newer_unpaired_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pair = "a" * 32
            event(pair, "matched", "capture", {}, root, name="Locate", method="Test", domain="Sim / real")
            event(pair, "matched", "complete", {}, root)
            for domain in ("sim", "real"):
                folder = root / pair / domain
                folder.mkdir(parents=True)
                (folder / "cloud-rgb.jpg").touch()
            os.utime(root / (pair + ".json"), (1, 1))
            for i in range(5):
                key = f"{i:032x}"
                event(key, "preview", "capture", {}, root)
                event(key, "preview", "complete", {}, root)
            rows = runs(root, time.time())
            self.assertEqual([r["id"] for r in rows if r["paired_images"]], [pair])
            self.assertEqual(len(rows), 5)

    def test_historical_index_incremental_events_late_images_and_rebuild(self):
        from concurrent.futures import ProcessPoolExecutor
        import multiprocessing
        import task_feed
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = time.time()
            keys = [f"{i:032x}" for i in range(40)]
            for i, key in enumerate(keys):
                path = root / (key + ".json")
                state = "capture" if i == 1 else "complete"
                row = dict(id=key, mode="matched" if i == 0 else "observe", state=state,
                           started=now-20, updated=now-1, history=[{"state": state, "at": now-1}])
                path.write_text(json.dumps(row))
                os.utime(path, (now+i, now+i))
            expected = task_feed._catalogless_runs(root, now)
            self.assertEqual(runs(root, now), expected)
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(root / ".feed-index/tasks.sqlite")) as db:
                columns = db.execute("SELECT sql FROM sqlite_master WHERE name='task_active'").fetchone()
                self.assertIn("WHERE terminal=0", columns[0])
            with patch.object(task_feed, "read", wraps=task_feed.read) as decoded:
                self.assertEqual(runs(root, now), expected)
                self.assertEqual(decoded.call_count, len(expected))
            # Both image folders already exist when the second file arrives without an event.
            for domain in ("sim", "real"):
                (root / keys[0] / domain).mkdir(parents=True)
            def pair():
                return [row["id"] for row in runs(root, now) if row["paired_images"]]
            self.assertEqual(pair(), [])
            (root / keys[0] / "sim/cloud-rgb.jpg").touch()
            self.assertEqual(pair(), [])
            late = root / keys[0] / "real/cloud-rgb.jpg"
            late.touch()
            self.assertEqual(pair(), [keys[0]])
            late.unlink()
            self.assertEqual(pair(), [])
            # The writer is an independent SSH process. It must update a warm reader's catalog.
            with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as worker:
                worker.submit(event, keys[1], "observe", "complete", {"model": "offline"}, root).result()
            self.assertEqual(runs(root, now+2), task_feed._catalogless_runs(root, now+2))
            self.assertEqual(runs(root, now+241), task_feed._catalogless_runs(root, now+241))
            # Simulate a corrupt local index and an old writer publishing with atomic rename.
            (root / ".feed-index/tasks.sqlite").write_bytes(b"damaged catalog")
            self.assertEqual(runs(root, now), task_feed._catalogless_runs(root, now))
            changed = root / (keys[2] + ".json")
            row = json.loads(changed.read_bytes())
            row.update(state="capture", updated=now)
            staging = root / ".legacy-event"
            staging.write_text(json.dumps(row))
            staging.replace(changed)
            self.assertEqual(runs(root, now), task_feed._catalogless_runs(root, now))
            # Read-only archives still serve native rows even when no index can be written.
            with patch.object(Path, "mkdir", side_effect=PermissionError):
                self.assertEqual(runs(root, now), task_feed._catalogless_runs(root, now))

    def test_a_station_keeps_the_index_in_the_folder_the_service_may_write(self):
        import task_feed
        unit = (Path(__file__).resolve().parents[1] / "systemd/dozo-task-feed.service").read_text()
        writable, = [line.removeprefix("ReadWritePaths=/opt/dozo/current/")
                     for line in unit.splitlines() if line.startswith("ReadWritePaths=")]
        with tempfile.TemporaryDirectory() as tmp:
            station = Path(tmp)
            root, archive = station / "captures/tasks", station / writable
            archive.mkdir(parents=True)
            keys = [f"{i:032x}" for i in range(30)]
            with patch.multiple(task_feed, ROOT=station, RUNS=root):
                for key in keys:
                    event(key, "preview", "capture", {}, root)
                    event(key, "preview", "complete", {}, root)
                before = sorted(path.name for path in root.iterdir())
                root.chmod(0o555)
                try:
                    expected = task_feed._catalogless_runs(root, time.time())
                    ids = [row["id"] for row in expected]
                    self.assertEqual([row["id"] for row in runs(root, time.time())], ids)
                    with patch.object(task_feed, "read", wraps=task_feed.read) as decoded:
                        self.assertEqual([row["id"] for row in runs(root, time.time())], ids)
                        self.assertEqual(decoded.call_count, len(ids))
                finally:
                    root.chmod(0o755)
                self.assertEqual(sorted(path.name for path in root.iterdir()), before)
                self.assertTrue(any(archive.iterdir()))
                # An event updates the index in place, so the next request does not read the older runs again.
                event("f" * 32, "preview", "capture", {}, root)
                with patch.object(task_feed, "read", wraps=task_feed.read) as decoded:
                    rows = runs(root, time.time())
                self.assertEqual(rows[0]["id"], "f" * 32)
                self.assertEqual(decoded.call_count, len(rows))

    def test_an_event_published_during_a_scan_is_listed_by_the_next_request(self):
        import task_feed
        with tempfile.TemporaryDirectory() as tmp:
            station = Path(tmp)
            root = station / "captures/tasks"
            tick, publish, readers = 1_800_000_000 * 10**9, os.replace, []

            def within_one_tick(source, target):
                # The station's folder clock advances in steps, so both changes of an event can carry one time.
                os.utime(root, ns=(tick, tick))
                readers.append(threading.Thread(target=runs, args=(root, time.time())))
                readers[0].start()
                readers[0].join(.2)
                publish(source, target)
                os.utime(root, ns=(tick, tick))

            with patch.multiple(task_feed, ROOT=station, RUNS=root):
                event("a" * 32, "preview", "capture", {}, root)
                runs(root, time.time())
                with patch("os.replace", within_one_tick):
                    event("b" * 32, "preview", "capture", {}, root)
                readers[0].join()
                self.assertEqual({row["id"][0] for row in runs(root, time.time())}, {"a", "b"})

    def test_the_first_event_right_after_a_scan_is_listed(self):
        import task_feed
        with tempfile.TemporaryDirectory() as tmp:
            station = Path(tmp)
            root = station / "captures/tasks"
            root.mkdir(parents=True)
            tick = time.time_ns()
            os.utime(root, ns=(tick, tick))
            with patch.multiple(task_feed, ROOT=station, RUNS=root):
                self.assertEqual(runs(root, time.time()), [])
                # The lock of the writers did not exist, so the scan could not wait for this event.
                event("c" * 32, "preview", "capture", {}, root)
                os.utime(root, ns=(tick, tick))
                self.assertEqual([row["id"][0] for row in runs(root, time.time())], ["c"])

    def test_a_runtime_folder_shared_by_services_survives_the_stop_of_one(self):
        folders = {}
        for unit in (Path(__file__).resolve().parents[1] / "systemd").glob("*.service"):
            settings = dict(line.split("=", 1) for line in unit.read_text().splitlines() if "=" in line)
            if "RuntimeDirectory" in settings:
                folders.setdefault(settings["RuntimeDirectory"], []).append(settings.get("RuntimeDirectoryPreserve"))
        # The feed asks the camera and the monitor for products through this folder.
        self.assertEqual(folders["dozo-workbench"], ["yes", "yes"])

    def test_stale_hardware_does_not_show_live(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "captures/monitor"
            folder.mkdir(parents=True)
            data = {
                "updated_unix_s": 100,
                "scene": {"registered_arms": ["arm_A"]},
                "arms": {"arm_A": {"received_at": 99.9, "online": True}},
            }
            (folder / "monitor-status.json").write_text(json.dumps(data))
            self.assertTrue(hardware(root, 100)["arms"]["arm_A"]["live"])
            self.assertFalse(hardware(root, 110)["arms"]["arm_A"]["live"])
            self.assertIsNone(hardware(root, 110)["registered"])
