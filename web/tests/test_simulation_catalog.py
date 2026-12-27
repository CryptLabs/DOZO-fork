"""Native launch contracts, site overrides, archival integrity and model admission."""

from contextlib import ExitStack
import fcntl
import subprocess
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "web"), str(ROOT / "simulation/deploy")]
from dozo.robot_learning.policies.agentic_robotics.profile import load_policy
from simulation_catalog import get_catalog, resolve_method, resolve_task, launch_plan, load_catalog, digest
from simulation_profile import ALTERNATE_MODEL, DEFAULT_MODEL, configured_catalog
import web_run


# The daemon owns a container, so its workload survives the docker client that started it.
DOCKER = """
import fcntl, json, os, signal, subprocess, sys, time
from pathlib import Path
root, args = Path(os.environ["DOZO_ROOT"]), sys.argv[1:]
with (root / "docker.jsonl").open("a") as log:
    busy = False
    with (root / "gpu.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            busy = True
    sealed = json.loads((root / "logs/web-simulation.json").read_text())["state"] != "running"
    log.write(json.dumps(dict(args=args, gpu_reserved=busy, sealed=sealed)) + "\\n")
workload = root / "workload.pid"
if args[0] == "run":
    code = "import sys, time\\nwhile True:\\n open(sys.argv[1], 'a').write('.'); time.sleep(.01)"
    child = subprocess.Popen([sys.executable, "-c", code, root / "beats"], start_new_session=True)
    workload.write_text(str(child.pid))
    Path(args[args.index("--cidfile") + 1]).write_text("0123456789ab")
    time.sleep(30)
elif workload.exists():
    os.kill(int(workload.read_text()), signal.SIGKILL)
    workload.unlink()
"""


class CatalogTest(unittest.TestCase):
    def execute_with_docker(self, root, preset, docker, workcell):
        """Run a preset with the real container launcher. The docker client and the workcell runner are scripted."""
        def executable(path, source):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!" + sys.executable + "\n" + source)
            path.chmod(0o755)

        run_id = f"web-{preset}-123456abcdef"
        (root / "logs").mkdir()
        (root / "home/.codex").mkdir(parents=True)
        (root / "bin").mkdir()
        shutil.copy2(ROOT / "simulation/bin/dozo-container", root / "bin")
        executable(root / "client/docker", docker)
        executable(root / "runtime/.venv/bin/python", workcell)
        plan = launch_plan(preset, resolve_task(preset), None, None)
        plan["execution"] = {**plan["execution"], "isaac_timeout_s": 2}
        (root / "logs" / (run_id + ".launch.json")).write_text(json.dumps(plan))
        with (root / "gpu.lock").open("a") as gpu:
            fcntl.flock(gpu, fcntl.LOCK_EX)
            env = {"DOZO_SIM_LOCK_FDS": str(gpu.fileno()), "DOZO_LAUNCH_DIGEST": digest(plan),
                   "DOZO_ROOT": str(root), "HOME": str(root / "home"),
                   "PATH": f"{root / 'client'}:{os.environ['PATH']}"}
            with patch.object(web_run, "ROOT", root), patch.dict(os.environ, env):
                self.assertFalse(web_run.execute(preset, run_id))
        self.assertEqual(list((root / "logs").glob("*.cid")), [])
        report = json.loads((root / "logs" / (run_id + ".json")).read_bytes())
        self.assertEqual(report["state"], "failed")
        self.assertEqual(report["recording_sha256"], digest(report["recording"]))
        return run_id, report

    def test_a_timed_out_container_is_gone_before_the_run_is_sealed_and_the_gpu_released(self):
        # The workcell runner puts its own time limit on the container and then exits with an error.
        workcell = ("import os, subprocess, sys\ntry:\n"
                    " subprocess.run([os.environ['DOZO_ROOT'] + '/bin/dozo-container', 'render', sys.argv[2]], timeout=2)\n"
                    "except subprocess.TimeoutExpired:\n sys.exit(1)\n")
        for preset in ("isaac-grasp", "workcell"):
            with self.subTest(preset=preset), configured_catalog(), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                run_id, report = self.execute_with_docker(root, preset, DOCKER, workcell)
                beats = (root / "beats").stat().st_size
                calls = [json.loads(line) for line in (root / "docker.jsonl").read_text().splitlines()]
                try:
                    start = calls[0]["args"]
                    self.assertEqual(start[start.index("--name") + 1], "dozo-" + run_id)
                    self.assertEqual([call["args"] for call in calls[1:]], [["rm", "-f", "dozo-" + run_id]])
                    self.assertEqual((calls[1]["gpu_reserved"], calls[1]["sealed"]), (True, False))
                    time.sleep(.1)
                    self.assertEqual((root / "beats").stat().st_size, beats)
                finally:
                    if (root / "workload.pid").exists():
                        os.kill(int((root / "workload.pid").read_text()), 9)
                if preset == "isaac-grasp":
                    self.assertIn("timed out", report["error"])

    def test_a_run_without_a_container_ends_while_the_docker_daemon_is_down(self):
        # Docker refuses the container, or the workcell camera fails before the render.
        docker = "import os, sys\nopen(os.environ['DOZO_ROOT'] + '/calls', 'a').write(sys.argv[1] + ' ')\nsys.exit(125)\n"
        for preset, calls in (("isaac-grasp", "run "), ("workcell", "")):
            with self.subTest(preset=preset), configured_catalog(), tempfile.TemporaryDirectory() as tmp, \
                    patch("dozo.scenes.process_guard.remove_container") as cleanup:
                root = Path(tmp).resolve()
                (root / "calls").touch()
                _, report = self.execute_with_docker(root, preset, docker, "import sys\nsys.exit(1)\n")
                self.assertEqual((root / "calls").read_text(), calls)
                cleanup.assert_not_called()
                self.assertIn("exited with code", report["error"])

    def test_killed_launcher_keeps_all_leases_until_the_container_is_gone(self):
        """The mock Docker daemon keeps the workload alive after its client group exits."""
        for preset in ("workcell", "isaac-grasp"):
            with self.subTest(preset=preset), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                logs = root / "logs"
                logs.mkdir()
                identity = f"web-{preset}-123456abcdef"
                marker = logs / (identity + ".cid")
                locks = [logs / (name + ".lock") for name in ("web-simulation", "simulation-gpu", "simulation-preview")]
                docker = root / "docker"
                docker.write_text("#!" + sys.executable + """
import os, sys, time
from pathlib import Path
root = Path(os.environ["DOZO_ROOT"])
identity = os.environ["DOZO_SIM_RUN_ID"]
if sys.argv[1] == "run":
    (root / "workload").touch()
    (root / "logs" / (identity + ".cid")).write_text("123456abcdef")
    time.sleep(30)
else:
    (root / "command").write_text(" ".join(sys.argv[1:]))
    (root / "command").replace(root / "removing")
    deadline = time.monotonic() + 5
    while not (root / "confirm").exists() and time.monotonic() < deadline:
        time.sleep(.02)
    (root / "workload").unlink(missing_ok=True)
""")
                docker.chmod(0o700)
                code = f"""import os, web_run
from pathlib import Path
web_run.ROOT = Path({str(root)!r})
fds = [int(fd) for fd in os.environ['DOZO_SIM_LOCK_FDS'].split(',')]
web_run.run_guarded([web_run.ROOT / 'docker', 'run'], {identity!r}, os.environ.copy(), fds, container=True)
"""
                with ExitStack() as stack:
                    fds = [stack.enter_context(path.open("a")).fileno() for path in locks]
                    for fd in fds:
                        fcntl.flock(fd, fcntl.LOCK_EX)
                    modules = os.pathsep.join(map(str, (ROOT, ROOT / "web", ROOT / "simulation/deploy")))
                    env = {**os.environ, "DOZO_ROOT": str(root), "PATH": f"{root}:/bin:/usr/bin", "PYTHONPATH": modules,
                           "DOZO_SIM_LOCK_FDS": ",".join(map(str, fds))}
                    launcher = subprocess.Popen([sys.executable, "-c", code], env=env, pass_fds=fds)
                deadline = time.monotonic() + 15
                try:
                    while not marker.exists():
                        self.assertIsNone(launcher.poll())
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(.02)
                    launcher.kill()
                    launcher.wait(timeout=3)
                    while not (root / "removing").exists():
                        with locks[0].open("a") as handle, self.assertRaises(BlockingIOError):
                            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(.02)
                    self.assertEqual((root / "removing").read_text(), "rm -f dozo-" + identity)
                    for path in locks:
                        with path.open("a") as handle, self.assertRaises(BlockingIOError):
                            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    (root / "confirm").touch()
                    if launcher.poll() is None:
                        launcher.kill()
                        launcher.wait(timeout=3)
                for path in locks:
                    with path.open("a") as handle:
                        while True:
                            try:
                                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                                break
                            except BlockingIOError:
                                self.assertLess(time.monotonic(), deadline)
                                time.sleep(.02)
                self.assertFalse(marker.exists())
                self.assertFalse((root / "workload").exists())

    def test_legacy_execution_and_mujoco_timeout_validation(self):
        with configured_catalog() as source:
            path = source / "simulation/workbench.json"
            cfg = json.loads(path.read_text())
            # A retained site catalog must also load under the previous, exact execution schema.
            execution = cfg["execution"]
            self.assertEqual(set(execution), {"gpu_index", "seed", "isaac_timeout_s"})
            self.assertEqual(cfg.pop("mujoco_timeout_s"), 420)
            path.write_text(json.dumps(cfg))
            original = load_catalog(source)
            self.assertEqual(original[3]["mujoco_timeout_s"], 420)
            for invalid in (True, 0, -1, 1.5, "42"):
                cfg["mujoco_timeout_s"] = invalid
                path.write_text(json.dumps(cfg))
                with self.assertRaisesRegex(ValueError, "execution"):
                    load_catalog(source)
            cfg["mujoco_timeout_s"] = 60
            path.write_text(json.dumps(cfg))
            customized = load_catalog(source)
            self.assertEqual(customized[3]["mujoco_timeout_s"], 60)
            self.assertNotEqual(customized[0]["revision"], original[0]["revision"])
            execution["mujoco_timeout_s"] = 90
            path.write_text(json.dumps(cfg))
            with self.assertRaisesRegex(ValueError, "once"):
                load_catalog(source)
            # Preserve overrides written using the earlier nested spelling.
            execution["mujoco_timeout_s"] = cfg.pop("mujoco_timeout_s")
            path.write_text(json.dumps(cfg))
            self.assertEqual(load_catalog(source)[0]["revision"], customized[0]["revision"])

    def test_leftover_container_is_removed_before_the_next_launch(self):
        with configured_catalog(), tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = root / "logs"
            logs.mkdir()
            stale = "web-isaac-grasp-123456abcdef"
            marker = logs / (stale + ".cid")
            marker.write_text("0123456789ab")
            docker = root / "docker"
            docker.write_text("#!/bin/sh\necho \"$@\" > \"$DOZO_ROOT/calls\"\n")
            docker.chmod(0o700)
            env = {"DOZO_ROOT": str(root), "DOZO_SIM_LOCK_FDS": "1", "PATH": str(root)}
            identity = "web-mujoco-123456abcdef"
            run = root / "var/runs" / identity
            run.mkdir(parents=True)
            (run / "result.json").write_text('{"status":"finished"}')

            def next_launch(*args, **kwargs):
                self.assertEqual((root / "calls").read_text().strip(), "rm -f dozo-" + stale)
                self.assertFalse(marker.exists())

            with patch.object(web_run, "ROOT", root), patch.dict(os.environ, env, clear=True), \
                    patch.object(web_run, "run_guarded", side_effect=next_launch):
                self.assertTrue(web_run.execute("mujoco", identity))

    def guarded_run(self, action):
        from launch_api import publish_submission
        from resource_catalog import ResourceCatalog
        from test_workspace_scope import Request, actor
        from workspace_scope import authorize
        import workbench_runs

        identity = "web-mujoco-123456abcdef"
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        logs = root / "logs"
        logs.mkdir()
        paths = [logs / (name + ".lock") for name in ("web-simulation", "simulation-gpu", "simulation-preview")]
        python = root / ".mujoco-venv/bin/python"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        worker = root / "mujoco/grasp.py"
        worker.parent.mkdir()
        pids = root / "native-pids"
        worker.write_text(f"""
import os, subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
Path({str(pids)!r}).write_text(str(os.getpid()) + ' ' + str(child.pid))
time.sleep(30)
""")
        with configured_catalog():
            plan = launch_plan("mujoco", resolve_task("mujoco"), "open-jaw", None)
        plan["execution"] = {**plan["execution"], "mujoco_timeout_s": 2 if action == "timeout" else 25}
        (logs / (identity + ".launch.json")).write_text(json.dumps(plan))
        ResourceCatalog(root).record("run", identity, "alpha", "alice")
        publish_submission(logs, dict(id=identity, state="starting"))

        def cancel(user):
            path = "/api/runs/" + identity + "/cancel"
            req = Request(root, path, "POST", {})
            if authorize(req, path, user, user["workspace"]):
                workbench_runs.serve(req, path, user)
            return req

        with ExitStack() as stack:
            fds = [stack.enter_context(path.open("a")).fileno() for path in paths]
            for fd in fds:
                fcntl.flock(fd, fcntl.LOCK_EX)
            pythonpath = os.pathsep.join(map(str, (ROOT, ROOT / "web", ROOT / "simulation/deploy")))
            env = {**os.environ, "PYTHONPATH": pythonpath, "DOZO_SIM_LOCK_FDS": ",".join(map(str, fds)),
                   "DOZO_LAUNCH_DIGEST": digest(plan)}
            code = f"""from pathlib import Path
import web_run
web_run.ROOT = Path({str(root)!r})
web_run.execute("mujoco", {identity!r})
"""
            launcher = subprocess.Popen([sys.executable, "-c", code], env=env, pass_fds=fds)
        stop = time.monotonic() + 15
        try:
            while not pids.exists() or not pids.stat().st_size:
                self.assertIsNone(launcher.poll())
                self.assertLess(time.monotonic(), stop)
                time.sleep(.02)
            if action == "kill":
                launcher.kill()
            if action == "cancel":
                self.assertEqual(cancel(actor("bob", "beta")).status, 404)
                self.assertFalse((logs / (identity + ".cancel")).exists())
                req = cancel(actor())
                self.assertEqual(req.status, 200, req.body)
                self.assertTrue(req.body["cancelling"])
            launcher.wait(timeout=stop - time.monotonic())
        finally:
            if launcher.poll() is None:
                launcher.kill()
                launcher.wait(timeout=5)
        for path in paths:
            with path.open("a") as handle:
                while True:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        self.assertLess(time.monotonic(), stop)
                        time.sleep(.02)
        for pid in pids.read_text().split():
            state = subprocess.run(["ps", "-p", pid, "-o", "stat="], capture_output=True, text=True).stdout.strip()
            self.assertTrue(not state or state.startswith("Z"), state)
        report = workbench_runs.current_job(root)[0]
        if action == "cancel":
            (logs / (identity + ".cancel")).unlink()
            self.assertEqual(cancel(actor()).body, {"id": identity, "state": "cancelled"})
            self.assertFalse((logs / (identity + ".cancel")).exists())
        return report

    def test_timeout_stops_the_whole_group(self):
        report = self.guarded_run("timeout")
        self.assertEqual((report["state"], report["error"]), ("failed", "Simulation timed out after 2 s."))

    def test_cancel_stops_a_web_simulation(self):
        self.assertEqual(self.guarded_run("cancel")["state"], "cancelled")

    def test_killed_launcher_stops_the_simulation(self):
        self.assertEqual(self.guarded_run("kill")["state"], "interrupted")

    def test_menu_routes_only_supported_combinations(self):
        catalog = get_catalog()
        self.assertEqual({s["id"] for s in catalog["simulators"]}, {"isaac", "mujoco"})
        self.assertEqual([s["id"] for s in catalog["archive_simulators"]], ["robodojo"])
        for sim in catalog["simulators"]:
            for task in sim["tasks"]:
                for method in task["methods"]:
                    self.assertEqual(resolve_task(method["preset"], task["id"]), task["id"])
        with self.assertRaises(ValueError):
            resolve_task("isaac-grasp", "unknown-task")

    def test_five_native_routes_pin_model_and_readable_measurements(self):
        with configured_catalog():
            for preset, method in [
                ("workcell", "visual-target"), ("isaac-grasp", "agentic_policy_base"),
                ("isaac-grasp", "open-jaw"), ("mujoco", "visual-target"), ("mujoco", "open-jaw"),
            ]:
                with self.subTest(preset=preset, method=method), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    run_id = f"web-{preset}-123456abcdef"
                    run = root / "var/runs" / run_id
                    run.mkdir(parents=True)
                    (root / "logs").mkdir()
                    (run / "result.json").write_text('{"status":"finished"}')
                    task = resolve_task(preset)
                    env = {"DOZO_SIM_TASK": task, "DOZO_SIM_LOCK_FDS": "1", "DOZO_SIM_METHOD": method,
                           "DOZO_SIM_MODEL": ALTERNATE_MODEL}
                    with patch.object(web_run, "ROOT", root), patch.dict(os.environ, env, clear=True), \
                            patch.object(web_run, "run_guarded") as launch:
                        self.assertTrue(web_run.execute(preset, run_id))
                    snapshot = json.loads((root / "logs" / (run_id + ".launch.json")).read_bytes())
                    report = json.loads((root / "logs" / (run_id + ".json")).read_bytes())
                    self.assertEqual((report["method_id"], report["model"]), (method, ALTERNATE_MODEL))
                    self.assertEqual(snapshot, launch_plan(preset, task, method, ALTERNATE_MODEL))
                    self.assertEqual(report["recording_sha256"], digest(report["recording"]))
                    self.assertEqual(report["recording"]["launch_digest"], digest(snapshot))
                    self.assertIn("result", report["recording"]["artifacts"])
                    runtime_env = launch.call_args.args[2]
                    self.assertEqual(json.loads(Path(runtime_env["DOZO_SIM_CONFIG"]).read_bytes()), snapshot["protocol"])
                    self.assertEqual(runtime_env["DOZO_GPU_INDEX"], str(snapshot["execution"]["gpu_index"]))
                    command = launch.call_args.args[0]
                    self.assertEqual("--open-jaw" in command, method == "open-jaw")
                    self.assertEqual("--agentic-policy-base" in command, method == "agentic_policy_base")

    def test_private_partial_override_is_offered_and_does_not_override_a_pinned_model(self):
        with configured_catalog(default=None, models=()) as source:
            first = load_catalog(source)[0]
            with self.assertRaisesRegex(ValueError, "Configure a vision model"):
                launch_plan("mujoco", "yellow_cube_grasp", "open-jaw", None)
            local = source / "robot_learning/policies/agentic_robotics/agentic_policy_base/policy.local.json"
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_text(json.dumps({"model": DEFAULT_MODEL, "models": [ALTERNATE_MODEL]}))
            menu, _, policy, _, _ = load_catalog(source)
            self.assertNotEqual(first["revision"], menu["revision"])
            for sim in menu["simulators"]:
                for task in sim["tasks"]:
                    for method in task["methods"]:
                        self.assertEqual((method["models"], method["default_model"]), ([ALTERNATE_MODEL, DEFAULT_MODEL], DEFAULT_MODEL))
            self.assertEqual(policy["provider"], "codex")
            pinned = source / "frozen.json"
            pinned.write_text(json.dumps({**policy, "model": ALTERNATE_MODEL}))
            with patch.dict(os.environ, {"DOZO_SIM_CONFIG": str(pinned)}):
                self.assertEqual(load_policy(config_dir=source)["model"], ALTERNATE_MODEL)
                self.assertEqual(load_catalog(source)[2]["model"], DEFAULT_MODEL)
            local.write_text(json.dumps({"invalid": "unexpected"}))
            with self.assertRaisesRegex(ValueError, "Unknown policy override"):
                load_catalog(source)

    def test_bad_method_and_model_rejected_and_valid_override_resolves(self):
        with configured_catalog(default=None):
            with self.assertRaises(KeyError):
                resolve_method("workcell", "d455_reconstruction", "unlisted")
            with self.assertRaises(ValueError):
                resolve_method("mujoco", "yellow_cube_grasp", "open-jaw", "unlisted")
            plan = launch_plan("mujoco", "yellow_cube_grasp", "visual-target", ALTERNATE_MODEL)
            self.assertEqual(plan["protocol"]["model"], ALTERNATE_MODEL)

    def test_pinned_launch_is_independent_of_live_catalog_and_tampering_stops_execution(self):
        with configured_catalog(), tempfile.TemporaryDirectory() as tmp:
            root, run_id = Path(tmp), "web-mujoco-123456abcdef"
            logs = root / "logs"
            logs.mkdir()
            plan = launch_plan("mujoco", "yellow_cube_grasp", "open-jaw", None)
            pin = logs / (run_id + ".launch.json")
            pin.write_text(json.dumps(plan))
            run = root / "var/runs" / run_id
            run.mkdir(parents=True)
            (run / "result.json").write_text('{"status":"finished"}')
            env = {"DOZO_SIM_LOCK_FDS": "1", "DOZO_LAUNCH_DIGEST": digest(plan)}
            with patch.object(web_run, "ROOT", root), patch.dict(os.environ, env, clear=True), \
                    patch.dict(sys.modules, {"simulation_catalog": None}), patch.object(web_run, "run_guarded") as launch:
                self.assertTrue(web_run.execute("mujoco", run_id))
                launch.assert_called_once()
                launch.reset_mock()
                pin.write_text(json.dumps({**plan, "task": "another-task"}))
                self.assertFalse(web_run.execute("mujoco", run_id))
                launch.assert_not_called()
            self.assertIn("integrity check", json.loads((logs / (run_id + ".json")).read_bytes())["error"])
