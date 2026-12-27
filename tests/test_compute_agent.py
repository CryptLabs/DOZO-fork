"""The compute agent's readings, log delivery and gateway sample and hardware cleaning."""
import base64
import fcntl
import hashlib
import json
import io
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from dozo.compute import agent
from dozo.compute.agent import parse_tegrastats
from dozo.compute.registry import clean_hardware, clean_sample

ORIN = ("12-01-2026 08:15:44 RAM 22400/62841MB (lfb 5x4MB) SWAP 0/31420MB CPU [24%@1984,18%@1984] "
        "GR3D_FREQ 18% cpu@48.1C soc2@46.9C gpu@52.4C VDD_GPU_SOC 3100mW/3050mW VDD_CPU_CV 1240mW/1200mW")


GPU_SPEC = dict(module="recipe", code={"sha256": "0" * 64}, parents={}, study_id="test", phase="test", params={},
                seed_note="", needs_gpu=True)


def smi(*cards):
    """An nvidia-smi that lists cards as (uuid, used MiB, total MiB)."""
    def query(text):
        if "compute-apps" in text:
            return []
        fields = text.split("=", 1)[1].split(",")
        rows = [{"index": str(i), "uuid": uid, "memory.used": str(used), "memory.total": str(total)}
                for i, (uid, used, total) in enumerate(cards)]
        return [[row.get(field, "0") for field in fields] for row in rows]
    return patch.object(agent, "_smi", side_effect=query)


class AgentTest(unittest.TestCase):
    def gpu_runs(self, root, count, spec=GPU_SPEC):
        """Start runners of one agent whose recipes print their card and wait for a file named after their run."""
        code = Path(root) / "code"
        code.mkdir()
        (code / "recipe.py").write_text("""
import os, sys, time
from pathlib import Path
out = Path(sys.argv[sys.argv.index("--out") + 1])
(out / "card").write_text(os.environ["CUDA_VISIBLE_DEVICES"])
while not (out / "stop").exists():
    time.sleep(.01)
""")
        self.enterContext(patch.object(agent, "_code", return_value=code))
        runs = []
        for i in range(count):
            runner = agent.Runner("gateway", "key", None, f"study-run-{i:032x}", Path(root), sys.executable, .02)
            runner.base.mkdir(parents=True)
            runner.journal = runner.base / "delivery.json"
            runner.reports, runner.reply = [], {}

            def call(action, body, runner=runner):
                runner.reports.append(body)
                return {"log_offset": body["log_offset"] + len(base64.b64decode(body["log_b64"])), **runner.reply}

            def execute(runner=runner):
                with (runner.base / "worker.lock").open("a") as lock:
                    try:
                        runner.outcome = runner._execute(spec, {"log_limit": 1 << 20, "log_offset": 0}, lock)
                    except ValueError as error:
                        runner.outcome = str(error)

            runner._call = call
            thread = threading.Thread(target=execute, daemon=True)
            runner.finish = lambda runner=runner, thread=thread: ((runner.base / "out/stop").touch(), thread.join(20), runner.outcome)[-1]
            runner.wait = thread.join
            runs.append(runner)
            thread.start()
        return runs

    def until(self, predicate):
        deadline = time.monotonic() + 15
        while not predicate() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(predicate())

    def test_progress_with_nan_is_reported(self):
        with TemporaryDirectory() as root:
            runner = agent.Runner("gateway", "key", None, "study-run-" + "a" * 32, Path(root), sys.executable)
            out = runner.base / "out"
            out.mkdir(parents=True)
            progress = {"stage": "reading", "done": 1, "total": 3}
            with patch.object(runner, "_call", return_value={"log_offset": 0}) as call:
                for extra in (float("nan"), "x" * (3 << 20)):
                    (out / "progress.json").write_text(json.dumps(dict(progress, extra=extra)))
                    runner._report({"log_offset": 0})
                    self.assertEqual(set(call.call_args.args[1]["progress"]), set(progress))
                    self.assertEqual(call.call_args.args[1]["progress"], progress)
                (out / "progress.json").write_text(json.dumps(dict(progress, done=float("nan"))))
                runner._report({"log_offset": 0})
                json.dumps(call.call_args.args[1], allow_nan=False)

    def test_refused_report_fails_the_run_and_retries_only_the_failure_notice(self):
        with TemporaryDirectory() as root:
            runner = agent.Runner("gateway", "key", None, "study-run-" + "a" * 32, Path(root), sys.executable)
            messages = []

            def gateway(action, body):
                messages.append((action, body))
                if action == "start":
                    return {"delivery": "outbox-v1", "max_log_bytes": 4096}
                if action == "report":
                    detail = json.dumps({"error": "Invalid report." + "x" * 400}).encode()
                    raise agent.urllib.error.HTTPError("report", 400, "Bad request", {}, io.BytesIO(detail))
                self.assertEqual(action, "finish")
                if len(messages) == 3:
                    raise ConnectionError("Offline")
                return {"state": "failed"}

            with patch.object(runner, "_call", side_effect=gateway), patch.object(runner, "_execute", return_value=(0, None)):
                runner.run()
                self.assertEqual([name for name, _ in messages], ["start", "report", "finish"])
                self.assertEqual(len(messages[-1][1]["problem"]), 300)
                self.assertIn("Invalid report.", messages[-1][1]["problem"])
                runner.run()
                runner.run()
                self.assertEqual([name for name, _ in messages], ["start", "report", "finish", "finish"])
                self.assertEqual(messages[-1], messages[-2])
                self.assertIn("blocked", json.loads(runner.journal.read_bytes()))

    def test_refused_claim_must_not_close_another_agents_run(self):
        with TemporaryDirectory() as root:
            runner = agent.Runner("gateway", "key", None, "study-run-" + "a" * 32, Path(root), sys.executable)
            # Recovery after a claim succeeded but fetching the recipe failed also retries start.
            runner.base.mkdir(parents=True)
            agent._save_state(runner.base / "delivery.json", {
                "server": runner.server, "owner": hashlib.sha256(runner.key.encode()).hexdigest(),
                "phase": "claim", "claim": "a" * 32, "log_limit": 4096,
            })
            denied = agent.urllib.error.HTTPError("start", 409, "Another claim", {}, io.BytesIO(b""))
            with patch.object(runner, "_call", side_effect=denied) as request:
                runner.run()
            self.assertEqual(request.call_count, 1)
            self.assertIn("blocked", json.loads(runner.journal.read_bytes()))

    def test_negotiated_gpu_timing_excludes_wait_and_delivery(self):
        with TemporaryDirectory() as root, smi(("GPU-aaaa", 10, 24000)):
            run, = self.gpu_runs(root, 1, {**GPU_SPEC, "gpu_timing": True, "timeout_s": 30})
            self.until(lambda: (run.base / "out/card").exists() and run.reports)
            started = run.reports[-1]["gpu_lease"]
            self.assertLess(started["remaining_s"], 30)
            self.assertNotIn("held_s", started)
            self.assertEqual(run.finish(), (0, None))
            final = json.loads(run.journal.read_bytes())["gpu_lease"]
            self.assertEqual(final["remaining_s"], started["remaining_s"])
            self.assertGreater(final["held_s"], 0)
            self.assertLess(final["held_s"], 30)

    def test_gpu_runs_of_one_agent_take_different_cards_and_wait_for_a_held_one(self):
        with TemporaryDirectory() as root, smi(("GPU-aaaa", 10, 24000), ("GPU-bbbb", 10, 24000)):
            sampler = agent.Sampler((), Path(root))
            self.assertEqual([g["held"] for g in sampler.sample()["gpus"]], [False, False])
            runs = self.gpu_runs(root, 3)
            card = lambda run: (run.base / "out/card").read_text() if (run.base / "out/card").exists() else None
            self.until(lambda: sum(card(run) is not None for run in runs) == 2)
            started = [run for run in runs if card(run)]
            waiting, = [run for run in runs if not card(run)]
            self.assertEqual({card(run) for run in started}, {"GPU-aaaa", "GPU-bbbb"})
            self.assertEqual([g["held"] for g in sampler.sample()["gpus"]], [True, True])
            self.until(lambda: waiting.reports and waiting.reports[-1].get("progress"))
            self.assertEqual(waiting.reports[-1]["progress"]["stage"], "Waiting for a free GPU")
            self.assertIsNone(card(waiting))
            released = card(started[0])
            self.assertEqual(started[0].finish(), (0, None))
            self.until(lambda: card(waiting))
            self.assertEqual(card(waiting), released)
            self.until(lambda: waiting.reports[-1]["progress"] == {})  # The page stops showing the wait.
            for run in (waiting, started[1]):
                self.assertEqual(run.finish(), (0, None))
            self.assertEqual([g["held"] for g in sampler.sample()["gpus"]], [False, False])

    def test_run_waiting_for_a_card_can_be_cancelled_and_reaches_its_time_limit(self):
        for reply, spec, outcome in (
                ({"stop": True, "reason": "cancelled"}, {}, (None, "cancelled")),
                ({}, {"timeout_s": .3}, "No GPU became free before the time limit of this run.")):
            with self.subTest(outcome=outcome), TemporaryDirectory() as root, smi(("GPU-aaaa", 20000, 24000)):
                run, = self.gpu_runs(root, 1, {**GPU_SPEC, "gpu_memory_gb": 18, **spec})
                self.until(lambda: run.reports)
                run.reply = reply
                run.wait(15)
                self.assertEqual(run.outcome, outcome)
                self.assertFalse((run.base / "log.txt").exists())

    def test_no_recipe_starts_once_the_time_limit_has_passed(self):
        with TemporaryDirectory() as root, smi(("GPU-aaaa", 0, 24000)):
            run, = self.gpu_runs(root, 1, {**GPU_SPEC, "timeout_s": 0})
            run.wait(15)
            self.assertEqual(run.outcome, "The time limit of this run passed before its recipe started.")
            self.assertFalse((run.base / "log.txt").exists())
            self.assertEqual([g["held"] for g in agent.Sampler((), Path(root)).sample()["gpus"]], [False])
        for error, stopped in ((agent.OutOfTime("No GPU became free."), "timeout"), (ValueError("No code."), None)):
            with self.subTest(error=error), TemporaryDirectory() as root:
                runner = agent.Runner("gateway", "key", None, "study-run-" + "a" * 32, Path(root), sys.executable)
                with patch.object(runner, "_call", return_value={"delivery": "outbox-v1", "max_log_bytes": 100}), \
                        patch.object(runner, "_execute", side_effect=error), patch.object(runner, "_deliver", return_value=None):
                    runner.run()
                state = json.loads((runner.base / "delivery.json").read_bytes())
                self.assertEqual((state["stopped"], state["problem"]), (stopped, str(error)))

    def test_card_selection_without_a_lock_on_a_jetson_and_without_any_gpu(self):
        with TemporaryDirectory() as root:
            work = Path(root)
            with patch.object(agent, "_smi", return_value=None):
                with self.assertRaisesRegex(ValueError, "none is visible"):
                    agent._take_card(work)
                with patch.object(agent.Path, "exists", return_value=True):
                    self.assertEqual(agent._take_card(work), ("0", None))
            self.assertEqual(list(work.iterdir()), [])
            # The emptiest card first, and only one with the memory the study declares.
            with smi(("GPU-small", 0, 12000), ("GPU-large", 4000, 24000)):
                device, lock = agent._take_card(work, 11)
                with lock:
                    self.assertEqual(device, "GPU-large")
                    self.assertIsNone(agent._take_card(work, 18))
                    other, second = agent._take_card(work, 11)
                    second.close()
                    self.assertEqual(other, "GPU-small")

    def recipe(self, root, source, script="", **spec):
        """An agent process that runs one recipe and prints the outcome. `script` changes its runner."""
        code = Path(root) / "code"
        code.mkdir()
        (code / "recipe.py").write_text(source)
        spec = {**GPU_SPEC, "needs_gpu": False, **spec}
        return subprocess.Popen([sys.executable, "-c", f"""
import json, os, sys, time
from pathlib import Path
from dozo.compute import agent
runner = agent.Runner("gateway", "key", None, "study-run-" + "a" * 32, Path({str(root)!r}), sys.executable, .02)
runner.base.mkdir(parents=True)
runner.journal = runner.base / "delivery.json"
agent._code = lambda *args: Path({str(code)!r})
runner._report = lambda state: {{}}
{script}
with (runner.base / "worker.lock").open("a") as lock:
    agent.fcntl.flock(lock, agent.fcntl.LOCK_EX)
    try:
        print(json.dumps(runner._execute(json.loads({json.dumps(spec)!r}), {{}}, lock)))
    except ValueError as error:
        print(json.dumps(str(error)))
"""], cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE, text=True)

    # A recipe with a helper that ignores SIGTERM.
    TREE = """
import os, subprocess, sys, time
from pathlib import Path
out = Path(sys.argv[sys.argv.index("--out") + 1])
helper = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"])
time.sleep(.2)
(out / "part").write_text(f"{os.getpid()} {helper.pid}")
(out / "part").rename(out / "pids")
time.sleep(60)
"""

    def started(self, root):
        pids = Path(root) / "runs" / ("study-run-" + "a" * 32) / "out/pids"
        self.until(pids.exists)
        return [int(pid) for pid in pids.read_text().split()]

    def ended(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    def test_recipe_stops_with_its_agent_and_a_restarted_agent_says_so(self):
        for sig in (signal.SIGKILL, signal.SIGTERM):
            with self.subTest(sig=sig), TemporaryDirectory() as root:
                with self.recipe(root, self.TREE) as process:
                    pids = self.started(root)
                    process.send_signal(sig)
                self.until(lambda: all(map(self.ended, pids)))
                restarted = agent.Runner("gateway", "key", None, "study-run-" + "a" * 32, Path(root), sys.executable)
                record = restarted.base / "exit.json"
                self.until(lambda: "exit_code" in json.loads(record.read_bytes()))
                journal = restarted.base / "delivery.json"
                state = {**json.loads(journal.read_bytes()), "server": "gateway", "owner": hashlib.sha256(b"key").hexdigest()}
                journal.write_text(json.dumps(state))

                def delivers():  # The guard may hold the lock of the run for a moment longer.
                    restarted.run()
                    return json.loads(journal.read_bytes())["phase"] != "executing"
                with patch.object(restarted, "_deliver", return_value=None):
                    self.until(delivers)
                state = json.loads(journal.read_bytes())
                self.assertEqual((state["exit_code"], state["stopped"]), (None, None))
                self.assertIn("agent stopped during the run", state["problem"])

    def test_restarted_agent_stops_a_recipe_left_without_its_guard(self):
        with TemporaryDirectory() as root:
            restarted = agent.Runner("gateway", "key", None, "study-run-" + "a" * 32, Path(root), sys.executable)
            with self.recipe(root, self.TREE) as process:
                pids = self.started(root)
                guard = int(subprocess.check_output(["ps", "-o", "ppid=", "-p", str(pids[0])]))
                self.assertNotEqual(guard, process.pid)
                os.kill(guard, signal.SIGSTOP)
                process.kill()
                os.kill(guard, signal.SIGKILL)
            exit_path, delivery = restarted.base / "exit.json", restarted.base / "delivery.json"
            state = {**json.loads(delivery.read_bytes()), "server": "gateway", "owner": hashlib.sha256(b"key").hexdigest()}
            delivery.write_text(json.dumps(state))
            record = json.loads(exit_path.read_bytes())
            self.assertEqual(record["pid"], pids[0])
            probe = agent._process_info
            if sys.platform.startswith("linux"):
                self.assertEqual(record["start_ticks"], probe(pids[0])[0])
            else:
                # Exercise a real abandoned recipe group on macOS, with only the unavailable Linux fields stubbed.
                self.assertNotIn("start_ticks", record)
                record.update(agent_pid=process.pid, guard_pid=guard, start_ticks=123)
                exit_path.write_text(json.dumps(record))
                probe = lambda pid: (123, 1, os.getpgid(pid)) if pid == pids[0] else None
            before = time.monotonic()
            with patch.object(agent, "_process_info", probe), patch.object(restarted, "_deliver", return_value=None):
                restarted.run()
            self.assertNotEqual(json.loads(delivery.read_bytes())["phase"], "executing")
            self.until(lambda: all(map(self.ended, pids)))
            self.assertLess(time.monotonic() - before, 10)

    def test_recovery_skips_reused_pids_missing_start_times_and_live_owners(self):
        record = dict(agent_pid=12, guard_pid=15, pid=18, start_ticks=900)
        for live in ({18: (901, 1, 18)}, {18: (900, 15, 18)}, {18: (900, 1, 17)},
                     {12: (883, 1, 12), 18: (900, 1, 18)}, {15: (888, 1, 15), 18: (900, 1, 18)}):
            with patch.object(agent, "_process_info", live.get):
                self.assertFalse(agent._orphaned_recipe(record))
        with patch.object(agent, "_process_info", {18: (900, 1, 18)}.get):
            self.assertFalse(agent._orphaned_recipe(dict(record, exit_code=0)))
            self.assertFalse(agent._orphaned_recipe({"pid": 18}))
            self.assertTrue(agent._orphaned_recipe(record))

    def test_linux_recipe_start_time_ignores_spaces_and_parentheses_in_comm(self):
        source = "18 (a name) with spaces) R 1 18 " + "0 " * 16 + "900 3200 123"
        with patch.object(sys, "platform", "linux"), patch.object(Path, "read_text", return_value=source):
            self.assertEqual(agent._process_info(18), (900, 1, 18))

    def test_agent_and_recipe_signalled_together_record_an_agent_stop(self):
        with TemporaryDirectory() as root:
            worker = "import os,signal;os.kill(os.getppid(),signal.SIGTERM);os.kill(os.getpid(),signal.SIGTERM)"
            command = f"""
import os, sys, time
from pathlib import Path
from dozo.compute import agent
agent.guard(os.getppid(), time.monotonic()+5, Path({root!r}), (), [sys.executable, "-c", {worker!r}])
"""
            subprocess.run([sys.executable, "-c", command], timeout=15, check=True)
            self.assertEqual(agent._exit_record(Path(root))["stopped"], "agent")

    def test_time_limit_holds_while_the_agent_waits_for_the_gateway(self):
        with TemporaryDirectory() as root:
            # The report hangs past the time limit, as on a dead link.
            hang = "runner._report = lambda state: (time.sleep(3), {})[1]"
            with self.recipe(root, self.TREE, hang, timeout_s=1.5) as process:
                pids = self.started(root)
                self.until(lambda: self.ended(pids[0]))
                self.assertIsNone(process.poll())
                self.assertEqual(json.loads(process.stdout.read()), [-signal.SIGTERM, "timeout"])
            self.until(lambda: self.ended(pids[1]))

    def test_helpers_of_a_finished_recipe_end_with_it(self):
        source = self.TREE.rpartition("time.sleep(60)")[0]
        for ending, code in (("", 0), ("raise SystemExit(3)", 3)):
            with self.subTest(code=code), TemporaryDirectory() as root, self.recipe(root, source + ending) as process:
                outcome = json.loads(process.stdout.read())
                # The outcome comes after the guard has ended, which is when another run can take the card.
                self.assertTrue(all(map(self.ended, self.started(root))))
                self.assertEqual(outcome, [code, None])

    def test_recipe_does_not_outlive_a_killed_guard(self):
        with TemporaryDirectory() as root:
            with self.recipe(root, self.TREE) as process:
                pids = self.started(root)
                guard = int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pids[0])], capture_output=True, text=True, check=True).stdout)
                self.assertNotEqual(guard, process.pid)
                os.kill(guard, signal.SIGKILL)
                self.assertIn("before recording the recipe exit status", json.loads(process.stdout.read()))
            self.until(lambda: all(map(self.ended, pids)))

    def test_a_guard_killed_while_it_starts_the_recipe_leaves_none_behind(self):
        """The recipe's process records its PID before its program starts, and does not start it without a guard."""
        with TemporaryDirectory() as root:
            base, ran = Path(root), Path(root) / "ran"
            source = f"""
import os, signal, sys, time
from pathlib import Path
from dozo.compute import agent
guard, save = os.getpid(), agent._save_state
def save_without_a_guard(path, state):
    os.kill(guard, signal.SIGKILL)
    while os.getppid() == guard:
        time.sleep(.01)
    save(path, state)
agent._save_state = save_without_a_guard
agent.guard(os.getppid(), float("inf"), Path({root!r}), (), [sys.executable, "-c", "open({str(ran)!r}, 'w')"])
"""
            process = subprocess.run([sys.executable, "-c", source], cwd=Path(__file__).resolve().parents[1], timeout=15)
            self.assertEqual(process.returncode, -signal.SIGKILL)
            self.until((base / "exit.json").exists)
            self.until(lambda: self.ended(json.loads((base / "exit.json").read_bytes())["pid"]))
            self.assertFalse(ran.exists())

    def test_the_guard_starts_no_recipe_after_the_time_limit(self):
        with TemporaryDirectory() as root:
            base = Path(root)
            with patch.object(agent.signal, "signal"), patch.object(agent.subprocess, "Popen") as start:
                agent.guard(os.getppid(), time.monotonic(), base, (), ["recipe"])
            start.assert_not_called()
            self.assertEqual(agent._outcome(agent._exit_record(base)), (None, "timeout"))

    def test_log_boundary_precedes_artifact_hashing(self):
        with TemporaryDirectory() as root:
            runner = agent.Runner("gateway", "key", None, "study-run-" + "a" * 32, Path(root), sys.executable)
            runner.journal = runner.base / "delivery.json"
            out = runner.base / "out"
            out.mkdir(parents=True)
            (out / "result.txt").write_bytes(b"OK")
            state = {"log_limit": 8, "log_tail_reserve": 2, "log_offset": 0}
            log = runner.base / "log.txt"
            with log.open("wb", buffering=0) as helper:
                fcntl.flock(helper, fcntl.LOCK_EX)
                helper.write(b"0123456789")
                digest = agent._digest_file

                def append_during_hash(stream):
                    helper.write(b"XY")
                    return digest(stream)

                with patch.object(agent, "_digest_file", side_effect=append_during_hash):
                    runner._queue_delivery(state, 0, None, None)

            saved = json.loads(runner.journal.read_bytes())
            self.assertEqual((saved["phase"], saved["log_bytes"]), ("snapshot", 10))
            agent._snapshot_log(runner.base, saved)
            self.assertEqual((runner.base / "delivery.log").read_bytes(), b"01234589")
            self.assertEqual(log.read_bytes(), b"0123456789XY")

    def test_inherited_stdout_cannot_change_a_pending_delivery(self):
        for limit, expected in ((8, b"01234589"), (16, b"0123456789")):
            with self.subTest(limit=limit), TemporaryDirectory() as root:
                runner = agent.Runner("gateway", "key", None, "study-run-" + "a" * 32, Path(root), sys.executable, .01)
                runner.base.mkdir(parents=True)
                runner.journal = runner.base / "delivery.json"
                state = dict(server=runner.server, owner=hashlib.sha256(b"key").hexdigest(), log_limit=limit,
                             log_tail_reserve=2, log_offset=0)
                spec = dict(module="recipe", code={"sha256": "0" * 64}, parents={}, study_id="test",
                            phase="test", params={}, seed_note="", needs_gpu=False)
                code = Path(root) / "code"
                code.mkdir()
                (code / "recipe.py").write_text("""
import subprocess, sys
print("0123456789", end="", flush=True)
subprocess.Popen([sys.executable, "helper.py"], start_new_session=True)  # The agent does not stop a daemon.
""")
                (code / "helper.py").write_text("""
from pathlib import Path
import time
for _ in range(500):
    if Path("append").exists():
        print("XY", end="", flush=True)
        Path("done").touch()
        break
    time.sleep(.01)
""")
                reports = []

                def gateway(action, body):
                    if action == "report":
                        reports.append(base64.b64decode(body["log_b64"]))
                        if len(reports) == 1:
                            raise ConnectionError("Lost reply")
                        return {"log_offset": body["log_offset"] + len(reports[-1])}
                    self.assertEqual(action, "finish")
                    self.assertEqual((body["exit_code"], body["log_bytes"]), (0, 10))
                    payload = json.dumps(dict(run_id=runner.id, **body), sort_keys=True, separators=(",", ":"))
                    return {"delivery_receipt": hashlib.sha256(payload.encode()).hexdigest()}

                with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"]) as unrelated:
                    try:
                        with (runner.base / "worker.lock").open("a") as lock, patch.object(agent, "_code", return_value=code), \
                                patch.object(runner, "_report", return_value={}):
                            rc, stopped = runner._execute(spec, state, lock)
                        # A failed snapshot must not turn a successful recipe into a supervisor error.
                        with patch.object(agent, "_log_block", side_effect=OSError("Snapshot unavailable")), \
                                self.assertRaisesRegex(OSError, "Snapshot unavailable"):
                            runner._queue_delivery(state, rc, stopped, None)
                            runner._deliver(state)
                        state = json.loads(runner.journal.read_bytes())
                        self.assertEqual((state.get("exit_code"), state.get("log_bytes")), (0, 10))
                        (code / "append").touch()
                        deadline = time.monotonic() + 5
                        while not (code / "done").exists() and time.monotonic() < deadline:
                            time.sleep(.01)
                        self.assertEqual((runner.base / "log.txt").read_bytes(), b"0123456789XY")
                        with patch.object(runner, "_call", side_effect=gateway), self.assertRaises(ConnectionError):
                            runner._deliver(state)
                        snapshot = runner.base / "delivery.log"
                        self.assertEqual(snapshot.read_bytes(), expected)
                        snapshot.write_bytes(expected + b"X")
                        with patch.object(runner, "_call", side_effect=gateway), self.assertRaisesRegex(ValueError, "log size changed"):
                            runner._deliver(json.loads(runner.journal.read_bytes()))
                        snapshot.write_bytes(expected)
                        retry = agent.Runner(runner.server, runner.key, None, runner.id, runner.work, sys.executable)
                        with patch.object(retry, "_call", side_effect=gateway):
                            retry.run()
                        self.assertTrue(retry.result)
                        self.assertEqual(reports[0], reports[1])
                        self.assertEqual(b"".join(reports[1:]), expected)
                        self.assertFalse(runner.base.exists())
                        self.assertEqual((runner.work / "retained-logs" / (runner.id + ".log")).read_bytes(), b"0123456789XY")
                        self.assertIsNone(unrelated.poll())
                    finally:
                        unrelated.terminate()

    def test_archive_failure_keeps_the_only_full_log_after_delivery(self):
        with TemporaryDirectory() as root:
            runner = agent.Runner("gateway", "key", None, "study-run-" + "a" * 32, Path(root), "python")
            runner.base.mkdir(parents=True)
            runner.journal = runner.base / "delivery.json"
            log = runner.base / "log.txt"
            log.write_bytes(b"0123456789")
            state = dict(server=runner.server, owner=hashlib.sha256(b"key").hexdigest(), log_limit=8,
                         log_tail_reserve=2, log_offset=0)
            runner._queue_delivery(state, 0, None, None)

            def gateway(action, body):
                if action == "report":
                    return {"log_offset": body["log_offset"] + len(base64.b64decode(body["log_b64"]))}
                self.assertEqual(action, "finish")
                payload = json.dumps(dict(run_id=runner.id, **body), sort_keys=True, separators=(",", ":"))
                return {"delivery_receipt": hashlib.sha256(payload.encode()).hexdigest()}

            with patch.object(agent, "_retain_log", side_effect=OSError("Archive offline")), \
                    patch.object(runner, "_call", side_effect=gateway):
                runner.run()
            saved = json.loads(runner.journal.read_bytes())
            self.assertEqual(saved["delivery_receipt"], runner.result["delivery_receipt"])
            self.assertIn("Archive offline", saved["blocked"])
            self.assertEqual(log.read_bytes(), b"0123456789")
            self.assertEqual(agent._pending(runner.work, runner.server, runner.key), [])

    def test_changed_log_cannot_spin_or_finish_with_a_stale_tail(self):
        for fault in ("truncate", "append", "lost_reply", "during_finish"):
            with self.subTest(fault=fault), TemporaryDirectory() as root:
                runner = agent.Runner("gateway", "key", None, "study-run-" + "a" * 32, Path(root), "python")
                runner.base.mkdir(parents=True)
                runner.journal = runner.base / "delivery.json"
                log = runner.base / "log.txt"
                archive = runner.work / "retained-logs" / (runner.id + ".log")
                original = b"0123456789"
                log.write_bytes(original)
                state = {"log_limit": 8, "log_tail_reserve": 2, "log_offset": 0}
                runner._queue_delivery(state, 0, None, None)
                offsets = []

                def gateway(action, body):
                    if action == "finish":
                        self.assertEqual(fault, "during_finish")
                        with log.open("ab") as stream:
                            stream.write(b"XY")
                        payload = json.dumps(dict(run_id=runner.id, **body), sort_keys=True, separators=(",", ":"))
                        return {"delivery_receipt": hashlib.sha256(payload.encode()).hexdigest()}
                    self.assertEqual(action, "report")
                    offset = body["log_offset"]
                    self.assertNotIn(offset, offsets, "Repeated a report without advancing the offset")
                    offsets.append(offset)
                    if fault == "truncate" and offset == 0:
                        archive.write_bytes(original[:6])
                    elif fault == "append" and offset == 6:
                        with log.open("ab") as stream:
                            stream.write(b"XY")
                    elif fault == "lost_reply":
                        archive.write_bytes(original + b"XY")
                        raise ConnectionError("Lost first reply")
                    return {"log_offset": offset + len(base64.b64decode(body["log_b64"]))}

                with patch.object(runner, "_call", side_effect=gateway):
                    with self.assertRaises(ConnectionError if fault == "lost_reply" else ValueError):
                        runner._deliver(state)
                    saved = json.loads(runner.journal.read_bytes())
                    self.assertEqual(saved["log_bytes"], len(original))
                    with self.assertRaisesRegex(ValueError, "log size changed"):
                        runner._deliver(saved)
                self.assertEqual(offsets, [0] if fault == "lost_reply" else [0, 6])
                self.assertTrue(archive.samefile(log))

    def test_disk_paths_start_with_the_dozo_root_filesystem_once(self):
        with TemporaryDirectory() as root:
            paths = agent.disk_paths(["/", "/", "/does-not-exist"], root)
            self.assertTrue(os.path.ismount(paths[0]))
            self.assertEqual(os.stat(paths[0]).st_dev, os.stat(root).st_dev)
            self.assertEqual(len({os.stat(p).st_dev for p in paths}), len(paths))
            self.assertNotIn("/does-not-exist", paths)
        self.assertEqual(agent.disk_paths(["/"], "/"), ("/",))

    def test_orin_line(self):
        gpu = parse_tegrastats(ORIN)
        self.assertEqual((gpu["util"], gpu["temperature"], gpu["power"]), (18, 52.4, 3.1))
        self.assertEqual(gpu["memory_used"], 22400 * 2**20)
        self.assertTrue(gpu["shared_memory"])
        self.assertIsNone(parse_tegrastats("RAM 1/2MB without a GPU reading"))

    def test_clean_sample_drops_unbounded_values(self):
        cleaned = clean_sample({"cpu_percent": 101, "gpus": [{"util": float("inf"), "temperature": 66}], "processes": [{"pid": "x"}, {"pid": 7, "label": "a" * 200}],
                                "extra": "ignored"}, 64)
        self.assertIsNone(cleaned["cpu_percent"])
        self.assertIsNone(cleaned["gpus"][0]["util"])
        self.assertEqual(cleaned["gpus"][0]["temperature"], 66)
        self.assertEqual([p["pid"] for p in cleaned["processes"]], [7])
        self.assertEqual(len(cleaned["processes"][0]["label"]), 80)
        self.assertNotIn("extra", cleaned)

    def test_cpu_total_leaves_out_guest_time_already_counted_as_user(self):
        stat = "cpu  100 0 50 800 50 0 0 0 40 0\ncpu0 50 0 25 400 25 0 0 0 20 0\n"
        with patch.object(agent.Path, "read_text", return_value=stat):
            self.assertEqual(agent._cpu_times(), (1000, 850))

    def test_interfaces_name_each_nic_with_its_mac_and_routable_addresses(self):
        ip = json.dumps([
            {"ifname": "lo", "link_type": "loopback", "address": "00:00:00:00:00:00",
             "addr_info": [{"family": "inet", "local": "127.0.0.1", "scope": "host"}]},
            {"ifname": "enp5s0", "link_type": "ether", "address": "a8:a1:59:12:34:56",
             "addr_info": [{"family": "inet", "local": "192.168.1.20", "scope": "global"}, {"family": "inet6", "local": "fe80::1", "scope": "link"}]},
            {"ifname": "tailscale0", "link_type": "none",
             "addr_info": [{"family": "inet", "local": "100.101.102.103", "scope": "global"}, {"family": "inet6", "local": "fd7a:115c:a1e0::1", "scope": "global"}]},
            {"ifname": "docker0", "link_type": "ether", "address": "02:42:ac:11:00:01", "addr_info": [{"family": "inet", "local": "172.17.0.1", "scope": "global"}]},
            {"ifname": "veth12ab", "link_type": "ether", "address": "36:1f:00:00:00:02", "addr_info": []},
            # Unused kernel tunnels, as iproute2 7.0 lists them: no hardware address and no addresses.
            {"ifname": "tunl0", "link_type": "ipip", "address": "0.0.0.0", "addr_info": []},
            {"ifname": "gretap0", "link_type": "ether", "address": "00:00:00:00:00:00", "addr_info": []}])
        with patch.object(agent, "_run", return_value=ip):
            self.assertEqual(agent.interfaces(), [{"name": "enp5s0", "mac": "a8:a1:59:12:34:56", "ips": ["192.168.1.20"]},
                                                  {"name": "tailscale0", "mac": None, "ips": ["100.101.102.103", "fd7a:115c:a1e0::1"]}])
        for missing in (None, "not json"):
            with patch.object(agent, "_run", return_value=missing):
                self.assertEqual(agent.interfaces(), [])

    def test_clean_hardware_keeps_addresses_as_checked_attributes(self):
        entries = [{"name": "eth0", "mac": "A8:A1:59:12:34:56", "ips": ["192.168.1.20", "not an address", 7, "fd7a:115c:a1e0::1"]},
                   {"name": "x" * 40, "mac": "zz", "ips": "1.2.3.4"}, "junk", *({"name": f"e{i}"} for i in range(20))]
        cleaned = clean_hardware({"interfaces": entries})["interfaces"]
        self.assertEqual(cleaned[0], {"name": "eth0", "mac": "a8:a1:59:12:34:56", "ips": ["192.168.1.20", "fd7a:115c:a1e0::1"]})
        self.assertEqual(cleaned[1], {"name": "x" * 16, "mac": None, "ips": []})
        self.assertEqual(len(cleaned), 7)  # The first eight entries are read; one is not an object.
        self.assertEqual(clean_hardware({"interfaces": "eth0"})["interfaces"], [])

    def test_the_registry_keeps_every_field_of_the_hardware_report(self):
        report = agent.hardware()
        kept = clean_hardware(report)
        self.assertEqual(set(kept), set(report))
        self.assertEqual(kept["python"], platform.python_version())
        self.assertIsNone(clean_hardware({"python": ["3.12"]})["python"])

    def test_agent_reports_its_hardware_again_every_ten_minutes(self):
        class Stop(Exception):
            pass
        now, steps, sent = [1000.0], iter([2.0, 600.0]), []

        def sleep(_):
            try:
                now[0] += next(steps)
            except StopIteration:
                raise Stop from None
        with TemporaryDirectory() as work:
            key = os.path.join(work, "key.json")
            with open(key, "w") as stream:
                json.dump({"server": "https://lab.example", "machine": "pod-1", "key": "dz_machine_x"}, stream)
            with (patch.object(agent.Sampler, "sample", return_value={}), patch.object(agent, "hardware", return_value={"hostname": "pod"}),
                  patch.object(agent, "_post", side_effect=lambda server, path, body, *a: sent.append("hardware" in body) or {"interval_s": 2}),
                  patch.object(agent.time, "time", lambda: now[0]), patch.object(agent.time, "sleep", sleep), self.assertRaises(Stop)):
                agent.main(["--server", "https://lab.example", "--key-file", key, "--work", work, "--no-jobs"])
        self.assertEqual(sent, [True, False, True])


if __name__ == "__main__":
    unittest.main()
