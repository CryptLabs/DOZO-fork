"""Study phases placed on a registered machine: the real agent runner against the research gateway."""
import errno
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
import sys
import tarfile
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
import fixture_study_coin_flip as coin
import test_compute_api as base
import compute_api
from dozo.compute import agent
from dozo.core import research_config
from dozo.core.paths import CONFIG_DIR
from dozo.robot_learning.evaluation import study_records, study_registry, study_runs
from scripts.stage_modules import stage

TESTS = Path(__file__).resolve().parents[2] / "tests"
STUDIES = {"accepts": ["studies"], "workspaces": ["lab"], "max_jobs": 1, "keep_free_gb": 0, "availability": "always"}


class RemoteStudyTest(unittest.TestCase):
    call, manage, machine = base.ComputeTest.call, base.ComputeTest.manage, base.ComputeTest.machine

    def setUp(self):
        base.fixtures.WorkcellEntryTest.setUp(self)
        # Admission and /start must hash the same installation even while the checkout is edited.
        stage(TESTS.parent, self.root)
        runtime = self.root / "runtime"
        configs = self.root / "configs"
        self.recipe = Path(shutil.copy(coin.__file__, runtime))
        source = configs / "robot_learning/studies.json"
        source.write_text(json.dumps(coin.registry()))
        self.enterContext(patch.object(study_registry, "SOURCE", source))
        self.enterContext(patch.object(study_runs, "PACKAGE_ROOT", runtime))
        self.enterContext(patch.object(study_records, "PACKAGE_ROOT", runtime))
        self.enterContext(patch.object(compute_api, "PACKAGE_ROOT", runtime))
        self.enterContext(patch.object(compute_api, "CONFIG_DIR", configs))
        self.enterContext(patch.object(sys, "path", [str(runtime), *sys.path]))
        self.enterContext(patch.dict(os.environ, {"PYTHONPATH": str(runtime), study_records.INTERPRETER_ENV: sys.executable}))
        self.server = f"http://127.0.0.1:{self.research.server_port}"
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key, self.id = self.join("Bench", "0.2.0")

    def join(self, name, version, rules=STUDIES):
        code = self.manage({"action": "create_join", "name": name, "kind": "server", "rules": rules})[1]["code"]
        joined = self.machine("/api/compute/agent/join", {"code": code, "hardware": {"agent": version, "gpus": []}})[1]
        self.beat(joined["key"])
        return joined["key"], joined["machine"]

    def beat(self, key):
        return self.machine("/api/compute/agent/heartbeat", {"sample": dict(base.SAMPLE, time=time.time())}, key)[1]

    def launch(self, placement, phase="pilot", parents=None, **params):
        body = {"study_id": "coin-flip", "phase": phase, "params": params, "placement": placement, **({"parents": parents} if parents else {})}
        return study_runs.launch(self.root, "lab", "alice", body, lambda e, c: compute_api.place(self.research, "lab", e, c))

    def runner(self, run_id, key=None):
        return agent.Runner(self.server, key or self.key, None, run_id, self.work, sys.executable, interval=0.1)

    def state(self, run_id):
        return study_records.status(study_records.run_folder(self.root, run_id))

    def test_bundle_materializes_linked_profiles_and_excludes_operator_files(self):
        configs = self.root / "configs"
        configs.mkdir(exist_ok=True)
        example = self.root / "examples" / "sample.json"
        example.parent.mkdir(exist_ok=True)
        example.write_bytes(b'{"id":1}')
        (configs / "sample.json").symlink_to("../examples/sample.json")
        (configs / "workbench.overrides.json").write_text("{}")
        (configs / "site.local.json").write_text("{}")
        (configs / "other.json").symlink_to("site.local.json")
        extensions = configs / "robot_learning/extensions"
        extensions.mkdir(parents=True)
        (extensions / "private.json").write_text("{}")
        (extensions.parent / "rsi.local.json").write_text("{}")
        with patch.object(compute_api, "_bundles", {}):
            bundle = compute_api.bundle(self.root, "dozo")
        with tarfile.open(self.root / "var/dozo/compute/code" / (bundle["sha256"] + ".tar.gz")) as archive:
            self.assertEqual(archive.extractfile("configs/sample.json").read(), example.read_bytes())
            for name in ("site.local.json", "workbench.overrides.json", "other.json",
                         "robot_learning/rsi.local.json", "robot_learning/extensions/private.json"):
                self.assertNotIn("configs/" + name, archive.getnames())

    def test_changed_example_bytes_never_enter_the_bundle_cache(self):
        example = self.root / "examples" / "sample.json"
        example.parent.mkdir(exist_ok=True)
        example.write_bytes(b'{"id":1}')
        (self.root / "configs" / "sample.json").symlink_to("../examples/sample.json")
        original = Path.read_bytes

        def read(path):
            # Only the archive read sees the edit. Both revision scans see the original.
            return b'{"id":2}' if path == example.resolve() else original(path)

        with patch.object(compute_api, "_bundles", {}) as cache:
            identity = self.launch(self.id)["id"]
            with patch.object(Path, "read_bytes", read):
                code, body = self.machine(f"/api/compute/agent/jobs/{identity}/start", {"claim": "0" * 32}, self.key)
            self.assertEqual(code, 400, body)
            self.assertIn("recipe sources changed", body["error"])
            self.assertEqual(cache, {})
            self.assertNotIn("code_sha256", self.state(identity)["remote"])
            retry = self.launch(self.id)["id"]
            code, body = self.machine(f"/api/compute/agent/jobs/{retry}/start", {"claim": "1" * 32}, self.key)
            self.assertEqual(code, 200, body)
            with tarfile.open(self.root / "var/dozo/compute/code" / (body["code"]["sha256"] + ".tar.gz")) as archive:
                self.assertEqual(archive.extractfile("configs/sample.json").read(), example.read_bytes())

    def test_bundle_uses_the_same_recipe_search_path_as_the_revision(self):
        recipe = self.work / "outside_recipe.py"
        recipe.write_text("version = 1\n")
        with patch.dict(os.environ, {"PYTHONPATH": str(self.work)}):
            admitted = study_records.code_revision("outside_recipe")["revision"]
            bundle = compute_api.bundle(self.root, "outside_recipe", admitted)
            recipe.write_text("version = 2\n")
            with self.assertRaisesRegex(ValueError, "recipe sources changed"):
                compute_api.bundle(self.root, "outside_recipe", admitted)
        with tarfile.open(self.root / "var/dozo/compute/code" / (bundle["sha256"] + ".tar.gz")) as archive:
            self.assertEqual(archive.extractfile("outside_recipe.py").read(), b"version = 1\n")

    def test_bundle_carries_the_modules_beside_a_single_file_recipe(self):
        for name in ("flat_recipe.py", "helper.py", "parts/deep.py", "api_token.py", "odd name.py", "notes.local.py"):
            path = self.work / "recipes" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("version = 1\n")
        with patch.dict(os.environ, {"PYTHONPATH": str(self.work / "recipes")}):
            bundle = compute_api.bundle(self.root, "flat_recipe")
        with tarfile.open(self.root / "var/dozo/compute/code" / (bundle["sha256"] + ".tar.gz")) as archive:
            names = {name for name in archive.getnames() if not name.startswith(("dozo/", "configs/"))}
        # Names that look like credentials stay here.
        self.assertEqual(names, {"flat_recipe.py", "helper.py", "parts/deep.py"})

    def test_machine_assignments_recover_old_records_and_recheck_native_ownership(self):
        second_key, second_id = self.join("Second", "0.2.0")
        identity = self.launch(self.id)["id"]
        folder = study_records.run_folder(self.root, identity)
        marker = study_records._assignment_path(folder, self.id)
        shutil.rmtree(marker.parent.parent)  # Native runs restored from an older release.
        self.assertEqual(self.beat(self.key)["jobs"], [identity])
        self.assertTrue(marker.is_file())
        with patch.object(study_records, "_read", wraps=study_records._read) as read:
            self.assertEqual(self.beat(second_key)["jobs"], [])
            self.assertEqual(read.call_count, 0)
        study_records._mark_assignment(folder, second_id)
        self.assertEqual(self.beat(second_key)["jobs"], [])
        self.assertFalse(study_records._assignment_path(folder, second_id).exists())
        marker.unlink()
        study_runs.dispatch(self.root)
        self.assertEqual(self.beat(self.key)["jobs"], [identity])
        study_runs.cancel(self.root, "lab", identity)
        self.assertFalse(marker.exists())
        study_records._mark_assignment(folder, self.id)  # Exit after the terminal native write, before unlink.
        self.assertEqual(self.beat(self.key)["jobs"], [])
        self.assertFalse(marker.exists())

    def test_heartbeat_preserves_in_flight_marker_and_prunes_it_after_writer_exit(self):
        identity = "study-run-" + "1" * 32
        folder = study_records.run_folder(self.root, identity)
        folder.mkdir()
        study_runs.write_json(folder / "job.json", {"id": identity, "state": "waiting"})
        # Hold the production launch lock through the gap between index and native publication.
        command = """
from pathlib import Path
import json, os, sys
from dozo.robot_learning.evaluation import study_records, study_runs
root, identity, machine = json.loads(sys.stdin.readline())
with study_runs._launch_lock(Path(root)):
    study_records._mark_assignment(study_records.run_folder(root, identity), machine)
    print('published', flush=True)
    sys.stdin.readline()
    os._exit(75)
"""
        marker = study_records._assignment_path(folder, self.id)
        with subprocess.Popen([sys.executable, "-c", command], cwd=TESTS.parent, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            try:
                child.stdin.write(json.dumps([str(self.root), identity, self.id]) + "\n")
                child.stdin.flush()
                self.assertEqual(child.stdout.readline().strip(), "published")
                self.assertEqual(self.beat(self.key)["jobs"], [])
                self.assertTrue(marker.is_file())
                child.stdin.write("exit\n")
                child.stdin.flush()
                self.assertEqual(child.wait(timeout=5), 75)
            finally:
                if child.poll() is None:
                    child.kill()
        self.assertEqual(self.beat(self.key)["jobs"], [])
        self.assertFalse(marker.exists())

    def test_pilot_and_confirmation_run_on_the_machine(self):
        job = self.launch(self.id, flips=30)
        self.assertEqual((job["state"], job["remote"]["machine"]), ("queued", self.id))
        self.assertEqual(self.beat(self.key)["jobs"], [job["id"]])
        with self.assertRaisesRegex(study_runs.ConfigChanged, "already has an active run"):
            self.launch(self.id, phase="pilot")  # The study's own limit is checked before placement.
        row = next(r for r in compute_api.candidates(self.research, "lab", False) if r["id"] == self.id)
        self.assertEqual(row["reason"], "Already running 1 of 1 jobs.")
        self.runner(job["id"]).run()
        done = self.state(job["id"])
        self.assertEqual(done["state"], "completed", done)
        self.assertIn("report.json", done["artifact_sha256"])
        self.assertEqual(done["remote"]["runtime"]["code_sha256"], done["remote"]["code_sha256"])
        self.assertEqual(done["remote"]["runtime"]["python"], sys.version.split()[0])
        self.assertIn("dependencies", done["remote"]["runtime"])
        self.assertIn("coin flip pilot", (study_records.run_folder(self.root, job["id"]) / "log.txt").read_text())
        self.assertIn("cuda ''", (study_records.run_folder(self.root, job["id"]) / "log.txt").read_text())  # CPU study: GPU hidden.
        self.assertEqual(self.beat(self.key)["jobs"], [])
        confirm = self.launch("auto", phase="confirm", parents={"pilot": job["id"]})
        self.assertEqual(confirm["remote"]["machine"], self.id)
        self.runner(confirm["id"]).run()
        self.assertEqual(self.state(confirm["id"])["state"], "completed", self.state(confirm["id"]))
        self.assertFalse((self.work / "runs").exists() and any((self.work / "runs").iterdir()))

    def test_a_remote_run_records_the_released_settings_of_its_bundle(self):
        configs = self.root / "configs/research"
        self.enterContext(patch.object(research_config, "CONFIG_PATH", configs / "workbench.json"))
        released = research_config.settings_revision()
        saved = research_config.save_research_defaults(released, {"training": {"default_epochs": 7}}).revision
        job = self.launch(self.id)
        self.assertEqual(job["settings_revision"], {"admitted": saved, "started": None})
        self.runner(job["id"]).run()
        done = self.state(job["id"])
        self.assertEqual(done["state"], "completed", done)
        # The operator's saved values stay on the gateway, so the recipe read the released ones.
        self.assertEqual(done["settings_revision"], {"admitted": saved, "started": released})

    def test_bundle_names_the_settings_it_carries_when_the_profile_changes_meanwhile(self):
        profile = self.root / "configs/research/workbench.json"
        released, original = research_config.settings_revision(profile.read_bytes()), study_records.code_revision

        def recheck(module):
            revision = original(module)
            values = json.loads(profile.read_bytes())
            values["training"]["default_epochs"] += 1
            profile.write_text(json.dumps(values))
            return revision

        admitted = original("dozo")["revision"]
        with patch.object(compute_api, "_bundles", {}), patch.object(study_records, "code_revision", recheck):
            bundle = compute_api.bundle(self.root, "dozo", admitted)
        self.assertNotEqual(research_config.settings_revision(profile.read_bytes()), released)
        self.assertEqual(bundle["settings_revision"], released)

    def test_a_run_that_never_got_a_card_ends_at_its_time_limit(self):
        job = self.launch(self.id)
        runner = self.runner(job["id"])
        with patch.object(runner, "_run_recipe", side_effect=agent.OutOfTime("No GPU became free before the time limit of this run.")):
            runner.run()
        done = self.state(job["id"])
        self.assertEqual((done["state"], done["reason"]), ("failed", "timeout"), done)
        self.assertEqual(done["message"], "The run reached the configured wall-time limit. "
                                          "No GPU became free before the time limit of this run.")

    def test_agent_clock_ahead_of_gateway_keeps_the_run_budget(self):
        job = self.launch(self.id)
        skewed = types.SimpleNamespace(time=lambda: time.time() + 86400, monotonic=time.monotonic, sleep=time.sleep)
        with patch.object(agent, "time", skewed):
            self.runner(job["id"]).run()
        done = self.state(job["id"])
        self.assertEqual(done["state"], "completed", done)

    def test_refused_delivery_fails_the_run(self):
        for code, name in ((400, "notes.json"), (409, "result.txt")):
            with self.subTest(code=code):
                identity = self.launch(self.id)["id"]
                runner = self.runner(identity)

                def recipe(*args):
                    if code == 409:
                        (study_records.run_folder(self.root, identity) / name).write_text("already received")
                    (runner.base / "out" / name).write_text("unexpected")
                    return 0, None

                with patch.object(runner, "_run_recipe", side_effect=recipe):
                    runner.run()
                done = self.state(identity)
                self.assertEqual((done["state"], done["reason"]), ("failed", "supervisor_error"), done)
                self.assertIn(f"HTTP {code}", done["message"])
                self.assertIn("blocked", json.loads(runner.journal.read_bytes()))
                self.assertEqual(self.beat(self.key)["jobs"], [])
                self.assertEqual((runner.base / "out" / name).read_text(), "unexpected")

    def test_blocked_runs_do_not_pause_new_assignments(self):
        run = self.work / "runs" / ("study-run-" + "a" * 32)
        run.mkdir(parents=True)
        (run / "result.bin").write_bytes(b"x" * 64)
        for journal, admitted in (({"phase": "deliver"}, False), ({"blocked": "Gateway returned HTTP 409."}, True)):
            agent._save_state(run / "delivery.json", journal)
            self.assertEqual(agent._admission_space(self.work, 32), admitted)

    def test_durable_delivery_resumes_without_reexecuting_after_lost_requests_or_replies(self):
        for fault in ("committed_file_reply", "last_file_request", "finish_reply"):
            with self.subTest(fault=fault):
                job = self.launch(self.id, flips=15)
                runner = self.runner(job["id"])
                folder = study_records.run_folder(self.root, job["id"])
                original_open, occurred = agent._open, []

                def interrupt(server, path, key=None, ca=None, method="GET", *args, **kwargs):
                    if not occurred and fault == "last_file_request" and method == "PUT" and path.endswith("/report.json"):
                        occurred.append(path)
                        raise ConnectionError("Link dropped before final file")
                    response = original_open(server, path, key, ca, method, *args, **kwargs)
                    if not occurred and ((fault == "committed_file_reply" and method == "PUT") or
                                         (fault == "finish_reply" and path.endswith("/finish"))):
                        occurred.append(path)
                        response.read()
                        response.close()
                        raise ConnectionError("Reply lost after commit")
                    return response

                with patch.object(agent, "_open", side_effect=interrupt):
                    runner.run()
                self.assertEqual(len(occurred), 1)
                self.assertEqual(agent._pending(self.work, self.server, self.key), [job["id"]])
                self.assertEqual(agent._pending(self.work, self.server, "another-machine-key"), [])
                self.assertFalse(agent._admission_space(self.work, 1))
                state = json.loads(runner.journal.read_bytes())
                self.assertEqual(state["phase"], "deliver")
                self.assertTrue((runner.base / "out/report.json").is_file())
                log = (runner.base / "log.txt").read_bytes()
                previous = self.state(job["id"])
                if fault != "finish_reply":
                    previous["remote"]["reported_at"] -= previous["remote"]["silence_s"] + 2
                    study_runs.write_json(folder / "job.json", previous)
                    self.assertEqual(self.state(job["id"])["remote"]["connection"], "offline")
                restarted = self.runner(job["id"])
                if fault == "last_file_request":
                    # A fresh interpreter recovers solely from the on-disk journal and saved credential.
                    command = """
from pathlib import Path
import json, sys
from dozo.compute import agent
server, key, work = json.load(sys.stdin)
identity, = agent._pending(Path(work), server, key)
runner = agent.Runner(server, key, None, identity, Path(work), sys.executable)
def refuse(*args):
    raise AssertionError("Restarted agent re-executed the recipe")
runner._execute = refuse
runner.run()
print(json.dumps(runner.result))
"""
                    proc = subprocess.run([sys.executable, "-c", command], input=json.dumps([self.server, self.key, str(self.work)]),
                                          text=True, capture_output=True, check=True, timeout=20, cwd=TESTS.parent)
                    restarted.result = json.loads(proc.stdout)
                else:
                    with patch.object(restarted, "_execute", side_effect=AssertionError("Recomputed during delivery")):
                        restarted.run()
                final = self.state(job["id"])
                self.assertEqual(final["state"], "completed", final)
                self.assertEqual(final["remote"]["delivery_receipt"], restarted.result["delivery_receipt"])
                self.assertEqual((folder / "log.txt").read_bytes(), log)
                self.assertTrue(log)
                self.assertFalse(runner.base.exists())
                for name, file in state["files"].items():
                    self.assertEqual(hashlib.sha256((folder / name).read_bytes()).hexdigest(), file["sha256"])
                if fault == "finish_reply":
                    self.assertEqual(previous["finished_at"], final["finished_at"])

    def test_start_rejects_source_drift_after_remote_admission(self):
        identity = self.launch(self.id)["id"]
        with self.recipe.open("a") as stream:
            stream.write("\n# Changed after admission.\n")
        code, body = self.machine(f"/api/compute/agent/jobs/{identity}/start", {"claim": "0" * 32}, self.key)
        self.assertEqual(code, 400, body)
        self.assertIn("recipe sources changed", body["error"])
        final = self.state(identity)
        self.assertEqual(final["state"], "failed")
        self.assertNotIn("code_sha256", final["remote"])
        self.assertEqual(self.beat(self.key)["jobs"], [])

    def test_process_exit_before_and_after_terminal_receipt_and_during_cleanup(self):
        command = """
import json, os, sys
from pathlib import Path
from dozo.compute import agent
server, key, work, identity, fault = json.load(sys.stdin)
class Interrupted(agent.Runner):
    def _call(self, action, body):
        if action == "finish" and fault == "before_finish":
            os._exit(75)
        return super()._call(action, body)
    def _deliver(self, state):
        result = super()._deliver(state)
        if fault == "after_receipt":
            os._exit(75)
        return result
if fault == "during_cleanup":
    def interrupt_removal(path):
        # The journal is already gone and there are still artifacts waiting to be removed.
        (path / "delivery.json").unlink()
        os._exit(75)
    agent._remove_delivered = interrupt_removal
Interrupted(server, key, None, identity, Path(work), sys.executable, interval=.1).run()
"""
        for fault in ("before_finish", "after_receipt", "during_cleanup"):
            with self.subTest(fault=fault):
                identity = self.launch(self.id)["id"]
                proc = subprocess.run([sys.executable, "-c", command], cwd=TESTS.parent, timeout=20,
                                      input=json.dumps([self.server, self.key, str(self.work), identity, fault]),
                                      text=True, capture_output=True)
                self.assertEqual(proc.returncode, 75, proc.stderr)
                previous = self.state(identity)
                folder = study_records.run_folder(self.root, identity)
                log = (folder / "log.txt").read_bytes()
                self.assertTrue(log)
                if fault == "during_cleanup":
                    retired = self.work / "runs" / (".delivered-" + identity)
                    self.assertTrue((retired / "out/report.json").exists())
                    self.assertFalse((retired / "delivery.json").exists())
                    self.assertEqual(agent._pending(self.work, self.server, self.key), [])
                    self.assertFalse(retired.exists())
                else:
                    self.assertEqual(agent._pending(self.work, self.server, self.key), [identity])
                    runner = self.runner(identity)
                    with patch.object(runner, "_execute", side_effect=AssertionError("Recomputed after crash")):
                        runner.run()
                    self.assertTrue(runner.result["delivery_receipt"])
                final = self.state(identity)
                self.assertEqual(final["state"], "completed", final)
                self.assertEqual((folder / "log.txt").read_bytes(), log)
                self.assertEqual(final["artifact_sha256"]["report.json"], hashlib.sha256((folder / "report.json").read_bytes()).hexdigest())
                if fault == "before_finish":
                    self.assertEqual(previous["state"], "running")
                else:
                    self.assertEqual(previous["remote"]["delivery_receipt"], final["remote"]["delivery_receipt"])
                    self.assertEqual(previous["finished_at"], final["finished_at"])

    def test_result_of_a_recipe_that_ended_before_its_agent_recorded_it_is_delivered(self):
        identity = self.launch(self.id)["id"]
        command = """
import json, os, sys
from pathlib import Path
from dozo.compute import agent
server, key, work, identity = json.load(sys.stdin)
agent.Runner._queue_delivery = lambda *args: os._exit(75)
agent.Runner(server, key, None, identity, Path(work), sys.executable, interval=.1).run()
"""
        proc = subprocess.run([sys.executable, "-c", command], cwd=TESTS.parent, timeout=20, text=True, capture_output=True,
                              input=json.dumps([self.server, self.key, str(self.work), identity]))
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertEqual(self.state(identity)["state"], "running")
        self.assertEqual(agent._pending(self.work, self.server, self.key), [identity])
        self.runner(identity).run()
        final = self.state(identity)
        self.assertEqual((final["state"], final["exit_code"]), ("completed", 0), final)

    def test_removing_a_machine_ends_its_agent_and_the_recipe(self):
        identity = self.launch(self.id, behavior="slow")["id"]
        keyfile = self.work / "key.json"
        keyfile.write_text(json.dumps({"server": self.server, "key": self.key}))
        with subprocess.Popen([sys.executable, agent.__file__, "--server", self.server, "--key-file", str(keyfile),
                               "--work", str(self.work)], stderr=subprocess.PIPE, text=True) as process:
            try:
                deadline = time.monotonic() + 20
                while not study_records.read_progress(study_records.run_folder(self.root, identity)) and time.monotonic() < deadline:
                    time.sleep(.05)
                ending = self.work / "runs" / identity / "exit.json"
                recipe = json.loads(ending.read_bytes())["pid"]
                self.assertEqual(self.manage({"action": "remove", "id": self.id, "confirmation": self.id})[0], 200)
                self.assertIn("no longer accepts this machine", process.communicate(timeout=20)[1])
            finally:
                process.kill()
        with self.assertRaises(ProcessLookupError):
            while time.monotonic() < deadline + 10:
                os.kill(recipe, 0)
                time.sleep(.05)
        self.assertEqual(self.state(identity)["reason"], "machine_removed")
        # The guard still records how the recipe ended. Let it leave the disposable folder first.
        while "exit_code" not in json.loads(ending.read_bytes()):
            self.assertLess(time.monotonic(), deadline + 10)
            time.sleep(.05)

    def test_disk_full_preserves_acknowledged_artifacts_and_pauses_only_new_jobs(self):
        identity = self.launch(self.id)["id"]
        runner = self.runner(identity)
        save = agent._save_state

        def full_when_recording_file(path, state):
            if state.get("phase") == "deliver" and any(f.get("received") for f in state["files"].values()):
                with patch.object(agent.os, "fsync", side_effect=OSError(errno.ENOSPC, "No space left")):
                    return save(path, state)
            return save(path, state)

        with patch.object(agent, "_save_state", side_effect=full_when_recording_file):
            runner.run()
        state = json.loads(runner.journal.read_bytes())
        self.assertEqual(state["phase"], "deliver")
        files = {name: (runner.base / "out" / name).read_bytes() for name in state["files"]}
        self.assertTrue(files)
        self.assertFalse(any(f.get("received") for f in state["files"].values()))
        self.assertFalse(agent._admission_space(self.work, 1))  # retained byte ceiling

        keyfile = self.work / "key.json"
        keyfile.write_text(json.dumps({"server": self.server, "key": self.key}))
        advertised = "study-run-" + "f" * 32
        started = []
        class OneHeartbeat(Exception):
            pass
        with (patch.object(agent.Sampler, "sample", return_value={}),
              patch.object(agent, "hardware", return_value={}),
              patch.object(agent, "_post", return_value={"jobs": [advertised]}),
              patch.object(agent.shutil, "disk_usage", return_value=type(shutil.disk_usage(self.work))(1024, 1024, 0)),
              patch.object(agent.Runner, "start", lambda worker: started.append(worker.id)),
              patch.object(agent, "time", Mock(wraps=time, sleep=Mock(side_effect=OneHeartbeat))),
              self.assertRaises(OneHeartbeat)):
            agent.main(["--server", self.server, "--work", str(self.work), "--key-file", str(keyfile)])
        self.assertEqual(started, [identity])
        self.assertEqual({name: (runner.base / "out" / name).read_bytes() for name in files}, files)
        restarted = self.runner(identity)
        with patch.object(restarted, "_execute", side_effect=AssertionError("Recomputed during recovery")):
            restarted.run()
        self.assertEqual(self.state(identity)["state"], "completed")
        self.assertTrue(restarted.result["delivery_receipt"])

    @patch.object(study_records, "MAX_REMOTE_LOG", 32)
    def test_large_log_keeps_the_failure_tail_and_private_original_across_lost_replies(self):
        identity = self.launch(self.id)["id"]
        runner = self.runner(identity)
        original = b"first bytes here" + b"middle" * 30 + b"final failure!\xff\n"
        folder = study_records.run_folder(self.root, identity)
        archive = self.work / "retained-logs" / (identity + ".log")

        def execute(spec, state, _lock):
            (runner.base / "log.txt").write_bytes(original)
            self.assertEqual(runner._report(state)["log_offset"], 16)
            self.assertEqual((folder / "log.txt").read_bytes(), original[:16])
            return 3, None

        def interrupt(worker, when):
            call = worker._call
            def lost_reply(action, body):
                result = call(action, body)
                if action == when and (action == "finish" or body["log_offset"] == 16):
                    raise OSError("Lost reply")
                return result
            return patch.object(worker, "_call", side_effect=lost_reply)

        with patch.object(runner, "_execute", side_effect=execute), interrupt(runner, "report"):
            runner.run()
        self.assertTrue(runner.journal.exists())
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
        self.assertEqual(archive.parent.stat().st_mode & 0o777, 0o700)
        retry = self.runner(identity)
        with interrupt(retry, "finish"):
            retry.run()
        self.assertTrue(retry.journal.exists())
        previous = self.state(identity)
        restarted = self.runner(identity)
        restarted.run()
        self.assertEqual(restarted.result["delivery_receipt"], previous["remote"]["delivery_receipt"])
        self.assertFalse(restarted.base.exists())
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual(agent._pending(self.work, self.server, self.key), [])
        self.assertEqual((folder / "log.txt").read_bytes(), original[:16] + original[-16:])
        view = study_records.detail(self.root, "lab", identity)
        self.assertEqual(view["state"], "failed")
        self.assertEqual(view["log_tail"], original[-16:].decode("utf-8", "replace"))
        self.assertEqual(view["remote"]["log_capture"], {"original_bytes": len(original), "stored_bytes": 32,
                                                       "tail_bytes": 16, "truncated": True})
        self.assertNotIn("final failure", (folder / "job.json").read_text())
        with self.assertRaises(study_runs.ConfigChanged):
            study_runs.remote_finish(self.root, self.id, identity, 3, artifacts={}, log_bytes=len(original) + 1)

    @patch.object(study_records, "MAX_REMOTE_LOG", 32)
    def test_log_boundary_and_legacy_delivery(self):
        for size, legacy in ((0, False), (32, False), (33, True)):
            with self.subTest(size=size, legacy=legacy):
                identity = self.launch(self.id)["id"]
                runner = self.runner(identity)
                original = bytes(range(size))
                start = study_runs.remote_start

                def spec(*args):
                    data = start(*args)
                    if legacy:
                        del data["log_tail_reserve"]
                    return data

                def execute(spec, state, _lock):
                    (runner.base / "log.txt").write_bytes(original)
                    runner._report(state)
                    return 3, None

                with patch.object(study_runs, "remote_start", side_effect=spec), patch.object(runner, "_execute", side_effect=execute):
                    runner.run()
                self.assertTrue(runner.result["delivery_receipt"])
                self.assertEqual((study_records.run_folder(self.root, identity) / "log.txt").read_bytes(), original[:32])
                remote = self.state(identity)["remote"]
                archive = self.work / "retained-logs" / (identity + ".log")
                if legacy:
                    self.assertNotIn("log_capture", remote)
                    self.assertEqual(archive.read_bytes(), original)
                else:
                    self.assertFalse(archive.exists())
                    self.assertEqual(remote["log_capture"], {"original_bytes": size, "stored_bytes": size,
                                                           "tail_bytes": 0, "truncated": False})

    def test_log_manifest_rejects_missing_bytes_and_invalid_lengths(self):
        identity = self.launch(self.id)["id"]
        runner = self.runner(identity)
        runner._call("start", {"claim": "a" * 32})
        for size, expected in ((False, 400), (-1, 400), (1, 409)):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                runner._call("finish", {"exit_code": 3, "artifacts": {}, "log_bytes": size})
            self.assertEqual(caught.exception.code, expected)
            self.assertEqual(self.state(identity)["state"], "running")

    def test_lost_log_reply_replays_identical_bytes_and_conflicting_file_is_rejected(self):
        job = self.launch(self.id)
        runner = self.runner(job["id"])
        runner._call("start", {})
        report = {"log_b64": "AP/DqQ==", "log_offset": 0}
        for _ in range(2):
            self.assertEqual(runner._call("report", report)["log_offset"], 4)
        folder = study_records.run_folder(self.root, job["id"])
        self.assertEqual((folder / "log.txt").read_bytes(), b"\0\xff\xc3\xa9")
        path = f"/api/compute/agent/jobs/{job['id']}/files/trace.txt"
        def put(data):
            sha = hashlib.sha256(data).hexdigest()
            with agent._open(self.server, path, self.key, None, "PUT", data, {"X-Content-SHA256": sha}) as response:
                self.assertEqual(json.loads(response.read())["sha256"], sha)
        put(b"measurement")
        put(b"measurement")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            put(b"different measurement")
        self.assertEqual(caught.exception.code, 409)
        self.assertEqual((folder / "trace.txt").read_bytes(), b"measurement")

    def test_a_removal_that_stopped_halfway_can_be_repeated(self):
        job = self.launch(self.id)
        self.runner(job["id"])._call("start", {"claim": "0" * 32})
        request = {"action": "remove", "id": self.id, "confirmation": self.id}
        with patch.object(study_records, "_save", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(self.manage(request)[0], 503)
        self.assertEqual(self.state(job["id"])["state"], "running")
        self.assertEqual(self.manage({**request, "confirmation": "other"})[0], 400)
        self.assertEqual(self.manage(request)[0], 200)
        self.assertEqual(self.state(job["id"])["reason"], "machine_removed")
        self.assertIn("compute_remove", [r["action"] for r in self.research.accounts.directory("admin")["audit"]])
        for unknown in ("simulation", "never-registered", "bench-000000", self.id):
            self.assertEqual(self.manage({"action": "remove", "id": unknown, "confirmation": unknown})[0], 404)
        self.assertEqual(self.removals(), 1)

    def removals(self):
        return [r["action"] for r in self.research.accounts.directory("admin")["audit"]].count("compute_remove")

    def test_a_removal_stays_open_until_its_audit_entry_is_written(self):
        self.launch(self.id)
        request = {"action": "remove", "id": self.id, "confirmation": self.id}
        # The gateway stops after the runs are released and before the entry is written.
        self.research.compute_registry.remove(self.id, self.id)
        study_runs.remote_removed(self.root, self.id)
        with patch.object(type(self.research.accounts), "_audit", side_effect=sqlite3.OperationalError("database is locked")):
            status, reply = self.manage(request)
        self.assertEqual((status, reply["audit_recorded"], self.removals()), (200, False, 0))
        self.assertEqual((self.manage(request)[0], self.removals()), (200, 1))
        self.assertEqual((self.manage(request)[0], self.removals()), (404, 1))

    def test_a_run_that_chose_the_machine_before_its_removal_is_released(self):
        place, launch_lock, replies, removal_waits = compute_api.place, study_runs._launch_lock, [], threading.Event()
        request = {"action": "remove", "id": self.id, "confirmation": self.id}
        removal = threading.Thread(target=lambda: replies.append(self.manage(request)[0]))

        def observed_lock(root, stop=None):
            # The launch below runs in the main thread, and a dispatcher passes its stop event.
            if stop is None and threading.current_thread() is not threading.main_thread():
                removal_waits.set()
            return launch_lock(root, stop)

        def removed_meanwhile(*args):
            chosen = place(*args)
            removal.start()
            self.assertTrue(removal_waits.wait(10), "The removal did not wait for the launch.")
            return chosen

        with patch.object(study_runs, "_launch_lock", observed_lock), patch.object(compute_api, "place", removed_meanwhile):
            job = self.launch(self.id)
            removal.join(10)
        self.assertEqual((job["state"], replies), ("queued", [200]))
        self.assertEqual(self.state(job["id"])["reason"], "machine_removed")

    def test_disconnected_cancellation_and_revocation_close_reservations(self):
        for revoke in (False, True):
            job = self.launch(self.id)
            self.runner(job["id"])._call("start", {"claim": "0" * 32})
            folder = study_records.run_folder(self.root, job["id"])
            record = self.state(job["id"])
            record["remote"]["reported_at"] -= record["remote"]["silence_s"] + 5
            study_runs.write_json(folder / "job.json", record)
            self.assertEqual(self.state(job["id"])["remote"]["connection"], "offline")
            if revoke:
                self.assertEqual(self.manage({"action": "remove", "id": self.id, "confirmation": self.id})[0], 200)
                self.assertEqual(self.state(job["id"])["reason"], "machine_removed")
            else:
                study_runs.cancel(self.root, "lab", job["id"])
                self.assertEqual(self.state(job["id"])["state"], "cancelled")

    def test_ineligible_machines_and_wrong_keys(self):
        old_key, old = self.join("Old agent", "0.1.0")
        self.join("Other lab", "0.2.0", dict(STUDIES, workspaces=["beta"]))
        with self.assertRaisesRegex(ValueError, "Update the agent"):
            self.launch(old)
        self.assertEqual(self.manage({"action": "hold", "hold": True})[0], 200)
        with self.assertRaisesRegex(ValueError, "held on every machine"):
            self.launch(self.id)
        with self.assertRaisesRegex(ValueError, "No registered machine"):
            self.launch("auto")
        self.manage({"action": "hold", "hold": False})
        job = self.launch("auto")
        self.assertEqual(job["remote"]["machine"], self.id)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.runner(job["id"], old_key)._call("start", {})
        self.assertEqual(caught.exception.code, 404)  # Another machine's run.
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.runner(job["id"], "dz_machine_wrong")._call("start", {})
        self.assertEqual(caught.exception.code, 401)
        self.runner(job["id"])._call("start", {})
        for name in ("../escape", "job.json", "a//b"):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                agent._open(self.server, f"/api/compute/agent/jobs/{job['id']}/files/{name}", self.key, None, "PUT", b"x",
                            {"X-Content-SHA256": "0" * 64}).close()
            self.assertIn(caught.exception.code, (400, 404))
        with self.assertRaises(urllib.error.HTTPError) as caught:
            agent._open(self.server, f"/api/compute/agent/jobs/{job['id']}/files/out.txt", self.key, None, "PUT", b"x",
                        {"X-Content-SHA256": "0" * 64}).close()
        self.assertEqual(caught.exception.code, 409)  # Digest mismatch.
        self.assertFalse(list(study_records.run_folder(self.root, job["id"]).glob(".*part")))

    def test_cancel_queued_and_running_and_lost_machine(self):
        queued = self.launch(self.id)
        study_runs.cancel(self.root, "lab", queued["id"])
        self.assertEqual(self.state(queued["id"])["state"], "cancelled")
        self.assertEqual(self.beat(self.key)["jobs"], [])
        slow = self.launch(self.id, behavior="slow")
        worker = self.runner(slow["id"])
        worker.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not study_records.read_progress(study_records.run_folder(self.root, slow["id"])):
            time.sleep(0.1)
        self.assertEqual(self.state(slow["id"])["state"], "running")
        study_runs.cancel(self.root, "lab", slow["id"])
        worker.join(30)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.state(slow["id"])["state"], "cancelled")
        lost = self.launch(self.id, behavior="slow")
        self.runner(lost["id"])._call("start", {})
        folder = study_records.run_folder(self.root, lost["id"])
        job = json.loads((folder / "job.json").read_text())
        job["remote"]["reported_at"] -= 1000
        (folder / "job.json").write_text(json.dumps(job))
        self.assertEqual(self.state(lost["id"])["reason"], "supervisor_lost")

    def place_gpu(self, need):
        return compute_api.place(self.research, "lab", {"needs_gpu": True, "gpu_memory_gb": need}, "auto")

    def test_study_catalog_reads_machine_rules_once_and_submission_rechecks(self):
        import study_api
        from types import SimpleNamespace
        reg = compute_api.registry(self.research)
        studies = [{"id": f"fixture-{i}", "needs_gpu": bool(i % 2), "gpu_memory_gb": None} for i in range(8)]
        with (patch.object(reg, "machines", wraps=reg.machines) as machines,
              patch.object(reg, "hold", wraps=reg.hold) as hold):
            view = study_api._machines(SimpleNamespace(server=self.research), "lab", studies)
            self.assertEqual((machines.call_count, hold.call_count), (1, 1))
        row = next(m for m in view if m["id"] == self.id)
        self.assertEqual(set(row["studies"]), {s["id"] for s in studies})
        self.assertTrue(row["studies"]["fixture-0"]["available"])
        reg.set_hold("operator", True)
        with self.assertRaisesRegex(ValueError, "held"):
            compute_api.place(self.research, "lab", {"needs_gpu": False}, self.id)

    def test_gpu_memory_reserve_and_availability_rules(self):
        # The sample reports one 24 GB GPU with 14.7 GB in use, so about 8.7 GiB is free.
        with self.assertRaisesRegex(ValueError, "No registered machine"):
            self.place_gpu(12)
        row = next(r for r in compute_api.candidates(self.research, "lab", True, gpu_memory_gb=12) if r["id"] == self.id)
        self.assertIn("Needs 12 GB free on one GPU; 8.7 GB is free", row["reason"])
        self.assertEqual(self.place_gpu(6)["machine"], self.id)
        revision = lambda: next(m["revision"] for m in compute_api.registry(self.research).machines() if m["id"] == self.id)
        self.assertEqual(self.manage({"action": "update", "id": self.id, "revision": revision(), "rules": dict(STUDIES, keep_free_gb=4)})[0], 200)
        with self.assertRaisesRegex(ValueError, "No registered machine"):
            self.place_gpu(6)  # 4 GB stays free for other work on each GPU.
        self.assertEqual(self.manage({"action": "update", "id": self.id, "revision": revision(), "rules": dict(STUDIES, availability="manual")})[0], 200)
        with self.assertRaisesRegex(ValueError, "No registered machine"):
            self.launch("auto")
        self.assertEqual(self.launch(self.id)["remote"]["machine"], self.id)  # Chosen by name.
        night = self.join("Night box", "0.2.0", dict(STUDIES, availability="nights", max_jobs=2))[1]
        with patch.object(compute_api, "in_night_window", return_value=False):
            row = next(r for r in compute_api.candidates(self.research, "lab", False) if r["id"] == night)
            self.assertFalse(row["available"])
            self.assertIn("Available nights and weekends (20:00–08:00)", row["reason"])
        with patch.object(compute_api, "in_night_window", return_value=True):
            row = next(r for r in compute_api.candidates(self.research, "lab", False) if r["id"] == night)
            self.assertTrue(row["auto"])

    def gpu_machine(self, name, *cards, version="0.3.4", max_jobs=4):
        """A machine whose cards are (used GB, held), or only used GB for an agent that does not say who holds them."""
        document = coin.registry({"max_active_runs_per_study": 4})
        document["studies"][0].update(needs_gpu=True, gpu_memory_gb=18)
        study_registry.SOURCE.write_text(json.dumps(document))
        key, identity = self.join(name, version, dict(STUDIES, max_jobs=max_jobs))
        def report(*cards):
            gpus = [{"index": i, "memory_total": 24 * 2**30, "memory_used": (c[0] if isinstance(c, tuple) else c) * 2**30,
                     **({"held": c[1]} if isinstance(c, tuple) else {})} for i, c in enumerate(cards)]
            self.machine("/api/compute/agent/heartbeat", {"sample": {"gpus": gpus}}, key)
        report(*cards)
        return key, identity, report

    def test_start_charges_bundle_creation_to_the_deadline_and_accepts_lease_reports(self):
        key, machine, _ = self.gpu_machine("Timed agent", (0, False), version="0.3.5")
        identity = self.launch(machine)["id"]
        runner = self.runner(identity, key)
        built = []
        bundle = compute_api.bundle

        def slow(*args):
            result = bundle(*args)
            time.sleep(.04)
            built.append(time.time())
            return result

        with patch.object(compute_api, "bundle", side_effect=slow):
            spec = runner._call("start", {"claim": "0" * 32, "gpu_timing": True})
        self.assertTrue(spec["gpu_timing"])
        self.assertLessEqual(spec["timeout_s"], spec["deadline"] - built[0])
        self.assertEqual(self.state(identity)["remote"]["gpu_lease"], {})
        runner._call("report", {"gpu_lease": {"remaining_s": spec["timeout_s"]}})
        runner._call("report", {"gpu_lease": {"remaining_s": spec["timeout_s"], "held_s": 0}})
        lease = self.state(identity)["remote"]["gpu_lease"]
        self.assertEqual(lease["start"], spec["deadline"] - spec["timeout_s"])
        self.assertEqual(lease["end"], lease["start"])

    def test_placed_runs_reserve_their_declared_memory_until_a_sample_shows_it(self):
        key, machine, report = self.gpu_machine("Old agent", 0, version="0.3.3")
        first = self.launch(machine)["id"]
        with self.assertRaisesRegex(ValueError, r"Needs 18 GB free on one GPU; 6.0 GB is free after the 0 GB reserve and the runs already placed"):
            self.launch(machine)
        self.assertEqual(self.runner(first, key)._call("start", {"claim": "0" * 32})["gpu_memory_gb"], 18)
        with self.assertRaisesRegex(ValueError, "6.0 GB is free"):
            self.launch(machine)  # Started after the last sample.
        report(18)
        with self.assertRaisesRegex(ValueError, r"6.0 GB is free after the 0 GB reserve\."):
            self.launch(machine)  # The sample shows the memory, which counts once.
        report(18, 0)
        self.launch(machine)

    def test_each_card_of_an_agent_that_reports_held_cards_takes_one_run(self):
        key, machine, report = self.gpu_machine("Two cards", (0, False), (0, False))
        runs = [self.launch(machine)["id"] for _ in range(2)]
        with self.assertRaisesRegex(ValueError, "A study run holds every GPU"):
            self.launch(machine)
        for run in runs:
            self.runner(run, key)._call("start", {"claim": "0" * 32})
        # Both recipes hold a card and still load. Neither has allocated memory.
        report((0, True), (0, True))
        with self.assertRaisesRegex(ValueError, "A study run holds every GPU"):
            self.launch(machine)
        study_runs.remote_finish(self.root, machine, runs[0], 1)
        report((0, False), (18, True))
        self.launch(machine)
        with self.assertRaisesRegex(ValueError, "A study run holds every GPU"):
            self.launch(machine)
        # A helper of a finished run can keep its card. The run placed next still needs the other one.
        for run in study_records.runs(self.root, "lab"):
            if run["state"] == "running":
                study_runs.remote_finish(self.root, machine, run["id"], 1)
        placed = next(run["id"] for run in study_records.runs(self.root, "lab") if run["state"] == "queued")
        with self.assertRaisesRegex(ValueError, "A study run holds every GPU"):
            self.launch(machine)
        self.runner(placed, key)._call("start", {"claim": "1" * 32})
        with self.assertRaisesRegex(ValueError, "A study run holds every GPU"):
            self.launch(machine)

    def test_night_window_crosses_midnight_and_covers_weekends(self):
        config = {"night_window": {"start_hour": 20, "end_hour": 8, "weekends": True}}
        def at(day, hour):  # 2026-11-30 is a Monday.
            return time.mktime((2026, 11, 30 + day, hour, 30, 0, 0, 0, -1))
        self.assertTrue(compute_api.in_night_window(config, at(0, 22)))
        self.assertTrue(compute_api.in_night_window(config, at(1, 3)))
        self.assertFalse(compute_api.in_night_window(config, at(1, 12)))
        self.assertTrue(compute_api.in_night_window(config, at(5, 12)))  # Saturday.
        config["night_window"]["weekends"] = False
        self.assertFalse(compute_api.in_night_window(config, at(5, 12)))

    @unittest.skipUnless(shutil.which("openssl"), "openssl creates the test certificate authority")
    def test_release_ca_is_served_with_its_fingerprint(self):
        conn = base.HTTPConnection(*self.research.server_address, timeout=4)
        conn.request("GET", "/api/compute/agent/ca.pem")
        self.assertEqual(conn.getresponse().status, 404)  # No release CA in this root yet.
        conn.close()
        (self.root / "configs/project").mkdir(parents=True, exist_ok=True)
        for name in ("ingress.json", "site.json"):
            shutil.copy(CONFIG_DIR / "project" / name, self.root / "configs/project" / name)
        pki = self.root / "var/dozo/private/pki/authority"
        pki.mkdir(parents=True, exist_ok=True)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=test",
                        "-keyout", str(pki / "root.key"), "-out", str(pki / "root.crt")], check=True, capture_output=True)
        expected = subprocess.run(["openssl", "x509", "-in", str(pki / "root.crt"), "-noout", "-fingerprint", "-sha256"],
                                  check=True, capture_output=True, text=True).stdout.strip().split("=", 1)[1]
        self.assertEqual(compute_api.gateway_ca(self.root)["fingerprint"], expected)
        conn = base.HTTPConnection(*self.research.server_address, timeout=4)
        conn.request("GET", "/api/compute/agent/ca.pem")
        res = conn.getresponse()
        self.assertEqual((res.status, res.read()), (200, (pki / "root.crt").read_bytes()))
        conn.close()
        self.assertEqual(self.manage({"action": "hold", "hold": False})[0], 200)
        status, body, = base.ComputeTest.state(self)
        self.assertEqual(body["ca_fingerprint"], expected)


if __name__ == "__main__":
    unittest.main()
