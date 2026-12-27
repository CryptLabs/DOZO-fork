"""Use recorded-shaped exposures and a fake station. No robot or remote model is contacted."""
import base64
from concurrent.futures import Future
from copy import deepcopy
import hashlib
from io import BytesIO
import json
import fcntl
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
from threading import Event, Lock, Semaphore, Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

from PIL import Image
from dozo.data.integrity import digest_json
from dozo.hardware.deployment.physical_trial import local_stop_signals, measure_latency, run_trial
from dozo.hardware.deployment.transfer import MessageReader, check_package, checked_action, output, profile, validate_trial


class TransferTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "trial"
        self.package = {"schema":"dozo.physical.handover.v1", "real_validation":"pending", "device_id":"right",
                        "checkpoint_digest":"c"*64, "limits":profile(), "camera_shape":[3, 4, 3],
                        "execution_blockers":[], "world_id":"reference","scene_id":"scene","run_id":"run","checkpoint_id":"model"}
        from dozo.scenes.action_schema import POLICY_TCP, POLICY_JOINT_NAMES
        identity = [[1,0,0,0],[0,1,0,0],[0,0,1,0],[0,0,0,1]]
        self.package.update(reference_scene_id="scene", policy_tcp=POLICY_TCP, driver_base_frame="base_link",
                            driver_base_from_color=identity, world_from_base=identity, base_registration_sha256="d"*64,
                            policy_initial_state=dict(joint_names=list(POLICY_JOINT_NAMES), joints_rad=[0.0]*6,
                                                      jaw_open_rad=.75, jaw_closed_rad=0.0))
        from fixture_qualified_handover import qualify
        qualify(self.package)
        self.station = Mock()
        self.station.observe.side_effect = lambda: {"rgb":Image.new("RGB",(4,3)), "sample_unix_s":time.time(),
                                                    "joints_rad":[0.0]*6}
        self.station.execute.return_value = [0.01]*6

    def infer(self, request):
        return {**request, "proposal":[0.1,0,0,0,0,-0.1,-1], "package_sha256":self.package["package_sha256"]}

    def test_model_output_and_feedback_remain_distinct(self):
        result = run_trial(self.package, self.station, self.infer, self.folder, 2)
        evidence = validate_trial(result, [self.package])
        self.assertEqual(evidence["steps_completed"], 2)
        self.assertIsNone(evidence["task_success"])
        row = result["steps"][0]
        self.assertEqual(row["proposal"][0], 0.1)
        self.assertEqual(row["approved_action"][0], self.package["limits"]["max_translation_m"])
        self.assertNotEqual(row["before_joints_rad"], row["after_joints_rad"])
        self.assertEqual(hashlib.sha256((self.folder/"rgb-0000.png").read_bytes()).hexdigest(), row["image_sha256"])
        with self.assertRaises(FileExistsError):
            run_trial(self.package, self.station, self.infer, self.folder, 2)

    def test_camera_to_candidate_timing_keeps_expired_and_timed_out_samples_without_motion(self):
        now = [100.]
        def observe():
            now[0] += 1.
            return {"rgb":Image.new("RGB",(4,3)), "sample_unix_s":now[0], "joints_rad":[0.]*6}
        def infer(query):
            if query["step"] == 2:
                raise TimeoutError("Model timed out")
            now[0] += .2 if query["step"] == 0 else 4.
            return self.infer(query)
        self.station.observe.side_effect = observe
        with patch("time.time",side_effect=lambda: now[0]), self.assertRaises(TimeoutError):
            measure_latency(self.package,self.station,infer,self.folder,3)
        record = json.loads((self.folder/"inference-timing.json").read_bytes())
        self.assertEqual([r["state"] for r in record["rows"]],["ready","expired","interrupted"])
        self.assertEqual((record["planned"], record["returned"], record["expired_fraction_of_returned"]), (3,2,.5))
        self.assertEqual(record["state"], "interrupted")
        self.assertEqual(record["rows"][1]["exposure_to_candidate_s"], 4.)
        self.assertFalse((self.folder/"trial.json").exists())
        self.station.execute.assert_not_called()
        self.station.close.assert_called_once()

    def test_observational_recorders_never_infer_or_dispatch_a_command(self):
        for kind in ("human_demonstration", "operator_takeover"):
            result = run_trial(self.package, self.station, None, self.folder.parent/kind, 2, recording_source=kind)
            self.assertEqual(result["capture_source"],kind)
            self.assertEqual((len(result["steps"]),len(result["observations"])),(0,2))
            self.assertIsNotNone(result["terminal_observation"])
            self.assertEqual(validate_trial(result,[self.package])["steps_completed"],0)
        self.station.execute.assert_not_called()
        with self.assertRaisesRegex(ValueError,"Passive recordings"):
            run_trial(self.package,self.station,self.infer,self.folder,1,recording_source="human_demonstration")

    def test_measured_jaw_labels_use_the_endpoints_of_the_station(self):
        from dozo.data.integrity import digest_json
        from dozo.scenes.world_trials import learning_views
        # Six exposures: the jaw stays open for three and holds a 20 mm cube at 16% opening for three.
        openings = [1, 1, 1, .16, .16, .16]

        def labels(opened, closed, reported):
            package = {k: v for k, v in self.package.items() if k != "package_sha256"}
            if reported:
                package["station_protocol"] = dict(package["station_protocol"], gripper_open_rad=opened, gripper_closed_rad=closed)
            package["package_sha256"] = digest_json(package)
            check_package(package)
            observations = [dict(joints_rad=[0.]*5 + [closed + opening*(opened-closed)], sample_unix_s=10.+n, tcp_unix_s=10.+n,
                                 sync_tolerance_s=.1, deadman_epoch=1, image_sha256=f"{n:064x}",
                                 tcp_base=[[1,0,0,n*.001],[0,1,0,0],[0,0,1,0],[0,0,0,1]]) for n, opening in enumerate(openings)]
            trial = dict(capture_source="human_demonstration", observations=observations[:-1], steps=[], clock="station_unix_s",
                         terminal_observation=observations[-1], calibration_id="cal", action_schema=package.get("action_schema"))
            rows = (("handover", package), ("trial_planned", dict(trial_id="t", package_sha256=package["package_sha256"])),
                    ("physical_trial", dict(trial_id="t", trial=trial)), ("development_episode", dict(trial_id="t", episode_sha256="e")))
            result = learning_views(dict(id="family", events=[dict(event=k, receipt=v) for k, v in rows]), "t")
            return [row["measured_action"][-1] for row in result["views"]["vla"]], result["gripper_endpoints"]

        for opened, closed in ((.75, 0.), (1.2, .5), (1.4, .8), (.35, 0.)):
            with self.subTest(opened=opened, closed=closed):
                self.assertEqual(labels(opened, closed, True), ([-1, -1, 1, 1, 1], dict(
                    source="station_report", open_rad=opened, closed_rad=closed)))
        measured, assumed = labels(.75, 0., False)
        self.assertEqual(measured, [-1, -1, 1, 1, 1])
        self.assertEqual((assumed["source"], assumed["open_rad"], assumed["closed_rad"]), ("simulator_assumed", .75, 0.))
        self.assertIn("capability report", assumed["note"])

    def test_unknown_dispatch_is_retained_without_retry(self):
        self.station.execute.side_effect = TimeoutError("No terminal feedback")
        with self.assertRaises(TimeoutError):
            run_trial(self.package, self.station, self.infer, self.folder, 2)
        self.station.execute.assert_called_once()
        result = json.loads((self.folder/"trial.json").read_bytes())
        self.assertEqual(result["steps"][0]["status"], "requested")
        self.assertEqual(validate_trial(result, [self.package])["steps_completed"], 0)
        self.station.close.assert_called()

    def test_stale_or_cross_frame_proposals_do_not_reach_the_driver(self):
        obs = self.station.observe()
        obs["sample_unix_s"] -= self.package["limits"]["max_observation_age_s"] + 2
        self.station.observe.side_effect = lambda: obs
        with self.assertRaisesRegex(ValueError, "expired"):
            run_trial(self.package, self.station, self.infer, self.folder, 1)
        self.station.execute.assert_not_called()
        obs["sample_unix_s"] = time.time()
        with self.assertRaisesRegex(ValueError, "exposure"):
            run_trial(self.package,self.station,lambda r:{**self.infer(r),"image_sha256":"0"*64},self.folder.parent/"other",1)
        self.station.execute.assert_not_called()

    def test_counterfeit_or_unqualified_handover_rejected(self):
        pkg = deepcopy(self.package)
        pkg["device_id"] = "left"
        with self.assertRaisesRegex(ValueError, "digest"):
            check_package(pkg)
        pkg = {k:v for k,v in self.package.items() if k != "package_sha256"}
        pkg["execution_blockers"] = ["No real calibration"]
        pkg["package_sha256"] = digest_json(pkg)
        with self.assertRaisesRegex(ValueError,"commissioning"):
            check_package(pkg)
        for other in ({"world_id": "variant-001"}, {"reference_scene_id": "another-scene"}):
            pkg = {**self.package, **other}
            pkg.pop("package_sha256")
            pkg["package_sha256"] = digest_json(pkg)
            with self.assertRaisesRegex(ValueError, "reference scene"):
                check_package(pkg)
        for key in ("base_registration_sha256", "driver_base_frame", "policy_tcp", "driver_base_from_color"):
            deficient = {k:v for k,v in self.package.items() if k not in (key, "package_sha256")}
            deficient["package_sha256"] = digest_json(deficient)
            with self.assertRaises(ValueError):
                check_package(deficient)
        with self.assertRaises(ValueError):
            checked_action([float("nan")]*7, profile())

    def test_peer_partial_idle_or_oversize_frames_and_pipelined_reads(self):
        station, remote = socket.socketpair()
        self.addCleanup(station.close)
        self.addCleanup(remote.close)
        reader = MessageReader(station)
        remote.sendall(b'{"one":1}\n{"two":2}\n')
        self.assertEqual(reader.read(15, time.monotonic()+1), {"one":1})
        self.assertEqual(reader.read(15, time.monotonic()+1), {"two":2})
        remote.sendall(b'{"reply":')
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            reader.read(128, started+0.06)
        self.assertLess(time.monotonic()-started, 1.)
        remote.sendall(b'1}\n')
        self.assertEqual(reader.read(128, time.monotonic()+1), {"reply":1})
        remote.sendall(b"x"*32)
        with self.assertRaisesRegex(ValueError, "Oversized"):
            reader.read(32, time.monotonic()+1)

    def test_stalled_ssh_writer_is_bounded_and_restores_pipe_mode(self):
        station, remote = socket.socketpair()
        self.addCleanup(station.close)
        self.addCleanup(remote.close)
        station.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        until = time.monotonic()+.06
        with self.assertRaises(TimeoutError):
            output(station, {"frame":"a"*2_000_000}, until)
        self.assertTrue(os.get_blocking(station.fileno()))

    def test_server_watchdog_releases_an_idle_or_wedged_process_lease(self):
        lock = self.folder.parent / "gpu.lock"
        code = """import fcntl, sys, time
from dozo.hardware.deployment.transfer_model import worker_watchdog
with open(sys.argv[1], 'a') as lease, worker_watchdog(0.1):
    fcntl.flock(lease, fcntl.LOCK_EX)
    print('leased', flush=True)
    time.sleep(10)
"""
        proc = subprocess.run([sys.executable, "-c", code, str(lock)], capture_output=True, timeout=5)
        self.assertEqual(proc.stdout, b"leased\n", proc.stderr)
        self.assertEqual(proc.returncode, -signal.SIGALRM)
        with lock.open("a") as acquired:
            fcntl.flock(acquired, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_model_session_shares_the_checkpoint_and_times_only_the_policy(self):
        from dozo.hardware.deployment import transfer_model
        root, late = self.folder.parent, [0]
        pkg = {**self.package, "workspace": "lab", "family_id": "family", "checkpoint_id": "vla-" + "a" * 32, "device_binding": "arm-1",
               "instruction": "Grasp the cube.", "base_revision": "base", "policy_image_size_px": [8, 6], "robot_policy": {"id": "openvla"}}
        checkpoint = transfer_model.vla_runs.run_path(root, pkg["checkpoint_id"])
        checkpoint.mkdir(parents=True)
        clock = SimpleNamespace(monotonic=lambda: time.monotonic() + late[0])
        model = {key: pkg[key] for key in ("instruction", "task_id", "base_revision")}

        def authorize(*_):
            late[0] += 100

        def decide(image, instruction):
            late[0] += 10
            self.assertEqual((list(image.size), instruction), (pkg["policy_image_size_px"], pkg["instruction"]))
            with (checkpoint / "checkpoint-card.lock").open("a+") as other:
                fcntl.flock(other, fcntl.LOCK_SH | fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return {"action": [0.0] * 7}

        frame = BytesIO()
        Image.new("RGB", pkg["camera_shape"][:2][::-1]).save(frame, "PNG")
        frame = frame.getvalue()
        station, server = socket.socketpair()
        self.addCleanup(station.close)
        self.addCleanup(server.close)
        station.settimeout(10)
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))
        self.addCleanup(sys.path.remove, sys.path[0])
        arm = {"observation": pkg["device_binding"]}
        catalog = Mock()
        catalog.return_value.entry.return_value = {"archived": False, "workspace": pkg["workspace"]}
        with (patch.multiple(transfer_model, time=clock, active_package=Mock(return_value=pkg), WorldStore=Mock(),
                             check_live_evidence=authorize, gpu_devices=MagicMock(), numerical_cuda=MagicMock()),
              patch.object(transfer_model.numerical_cuda, "runtime", return_value=(None, 0)),
              patch.object(transfer_model.gpu_devices, "allocation", return_value=[{"uuid": "GPU-test"}]),
              patch("accounts.Accounts", MagicMock()), patch("resource_catalog.ResourceCatalog", catalog),
              patch("hardware_registry.admission_snapshot"), patch("hardware_registry.devices_enabled", return_value=True),
              patch("dozo.hardware.deployment.transfer_registry.hardware_pair", return_value=(arm, arm)),
              patch("dozo.hardware.deployment.transfer_registry.calibration", return_value=pkg["calibration"]),
              patch("dozo.scenes.policy_registry.pin", return_value={**model, "robot_policy": pkg["robot_policy"]}),
              patch("dozo.robot_learning.deployment.policy.load_policy", return_value=decide),
              patch.dict(os.environ)):
            step = {"step": 0, "png": base64.b64encode(frame).decode(), "image_sha256": hashlib.sha256(frame).hexdigest()}
            station.sendall(b"{}\n" + json.dumps(step).encode() + b"\n")
            station.shutdown(socket.SHUT_WR)
            transfer_model.session(root, server, server, Mock())
        with station.makefile("rb") as replies:
            ready, reply = (json.loads(replies.readline()) for _ in range(2))
        self.assertTrue(ready["ready"])
        self.assertEqual((reply["step"], reply["proposal"]), (0, [0.0] * 7))
        self.assertGreaterEqual(reply["inference_ms"], 10_000)
        self.assertLess(reply["inference_ms"], 100_000)

    def test_native_model_logs_cannot_corrupt_stdio_protocol(self):
        code = """import os, time
from dozo.hardware.deployment.transfer_model import protocol_stdout
from dozo.hardware.deployment.transfer import output
with protocol_stdout() as wire:
    os.write(1, b'native log\\n')
    print('python log')
    output(wire, {'ready': True}, time.monotonic()+1)
"""
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=5, check=True)
        self.assertEqual(json.loads(proc.stdout), {"ready": True})
        self.assertIn(b"native log", proc.stderr)
        self.assertIn(b"python log", proc.stderr)

    def test_stop_preserves_last_unconfirmed_step_and_closes_once(self):
        self.station.execute.side_effect = lambda *args: os.kill(os.getpid(), signal.SIGTERM)
        previous = signal.getsignal(signal.SIGTERM)
        with local_stop_signals(), self.assertRaises(KeyboardInterrupt):
            run_trial(self.package, self.station, self.infer, self.folder, 1)
        self.assertEqual(previous, signal.getsignal(signal.SIGTERM))
        self.station.close.assert_called_once()
        result = json.loads((self.folder/"trial.json").read_bytes())
        self.assertEqual(result["outcome"], "interrupted")
        self.assertEqual(result["steps"][0]["status"], "requested")
        self.assertEqual(result["reason"], "SIGTERM")

    def late_controller(self, wait_s, signals, timed_out):
        """A real station whose controller accepts the goal after both stop signals.

        The signals follow the trial and not the clock, so a loaded computer sees them in the same order. The first one
        meets the wait for the controller, or the close once the step has timed out. The second one meets the close."""
        from dozo.robot_learning.robots.ros_station import RosStation
        station = RosStation.__new__(RosStation)
        confirmed, self.accepted, self.handled, closing = Future(), Mock(accepted=True), Semaphore(0), Event()
        confirmed.set_result(SimpleNamespace(return_code=0, goals_canceling=["goal"]))
        self.accepted.cancel_goal_async.return_value = confirmed

        def close():
            closing.set()
            RosStation.close(station)
        station.__dict__.update(
            lock=Lock(), closed=False, active=None, pending_ack=None, cancel_response=None, cancel_error=None,
            limits=self.package["limits"], executor=None, thread=None, node=None, context=Mock(), _guard=Mock(),
            observe=self.station.observe, close=close)

        def controller(acknowledgement):
            # A step asks the guard once before it sends the goal and then before every look at the answer.
            while not timed_out and station._guard.call_count < 2:
                time.sleep(.001)
            for closes, signum in ((timed_out, signals[0]), (True, signals[1])):
                if closes:
                    closing.wait(10)
                os.kill(os.getpid(), signum)
                self.handled.acquire(timeout=10)
            time.sleep(.2)  # A close that the second signal ended would be over by now.
            acknowledgement.set_result(self.accepted)
        client = Mock()
        def send(_goal):
            acknowledgement = Future()
            Thread(target=controller, args=(acknowledgement,), daemon=True).start()
            return acknowledgement
        client.send_goal_async = send
        station.actions = {"trajectory_action": (client, None)}
        station.execute = lambda *_: station._goal("trajectory_action", None, time.monotonic() + wait_s, 1)
        return station

    def test_later_stop_signals_wait_until_a_late_goal_is_cancelled(self):
        cases = ((5, (signal.SIGTERM, signal.SIGHUP), KeyboardInterrupt), (5, (signal.SIGINT, signal.SIGINT), KeyboardInterrupt),
                 # The step has already timed out when the first signal arrives.
                 (.05, (signal.SIGTERM, signal.SIGTERM), TimeoutError))
        handlers = [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]

        def reported(handler):
            def run(signum, frame):
                try:
                    handler(signum, frame)
                finally:
                    self.handled.release()
            return run
        for index, (wait_s, signals, error) in enumerate(cases):
            with self.subTest(signals=signals, wait_s=wait_s):
                station = self.late_controller(wait_s, signals, error is TimeoutError)
                folder = self.folder.with_name(f"trial-{index}")
                with self.assertRaises(BaseException) as raised, local_stop_signals():
                    for signum in set(signals):
                        signal.signal(signum, reported(signal.getsignal(signum)))
                    try:
                        run_trial(self.package, station, self.infer, folder, 1)
                    finally:
                        cancelled = self.accepted.cancel_goal_async.call_count
                self.assertIs(type(raised.exception), error)
                self.assertEqual(cancelled, 1)
                self.assertEqual(json.loads((folder / "trial.json").read_bytes())["outcome"], "interrupted")
        self.assertEqual(handlers, [signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)])

    def test_a_second_signal_keeps_the_trace_of_the_first_one(self):
        from dozo.hardware.deployment import physical_trial
        reasons = []
        def save(path, report):
            reasons.append(report["reason"])
            if report["reason"] == "SIGTERM":
                os.kill(os.getpid(), signal.SIGHUP)
            publish(path, report)
        publish = physical_trial.publish
        with patch.object(physical_trial, "publish", save), \
                self.assertRaisesRegex(KeyboardInterrupt, "SIGTERM"), local_stop_signals():
            run_trial(self.package, self.station, lambda _: os.kill(os.getpid(), signal.SIGTERM), self.folder, 1)
        self.assertEqual(reasons[-1], "SIGTERM")
        self.assertEqual(json.loads((self.folder / "trial.json").read_bytes())["reason"], "SIGTERM")
        self.station.close.assert_called_once()

    def test_a_signal_that_python_dropped_does_not_block_the_next_one(self):
        class Buffer:
            def __del__(self):
                os.kill(os.getpid(), signal.SIGTERM)
        # An exception inside a destructor is reported and not raised.
        with patch.object(sys, "unraisablehook") as dropped, \
                self.assertRaisesRegex(KeyboardInterrupt, "SIGHUP"), local_stop_signals():
            Buffer()
            dropped.assert_called_once()
            os.kill(os.getpid(), signal.SIGHUP)

    def test_a_stop_signal_during_the_final_close_takes_effect_afterwards(self):
        finished = []
        def close():
            os.kill(os.getpid(), signal.SIGTERM)
            finished.append(True)
        self.station.close.side_effect = close
        with self.assertRaisesRegex(KeyboardInterrupt, "SIGTERM"), local_stop_signals():
            result = run_trial(self.package, self.station, self.infer, self.folder, 1)
            self.assertEqual(result["outcome"], "completed")
        self.assertEqual(finished, [True])

    def test_preparation_failure_also_closes_the_station(self):
        with self.assertRaises(ValueError):
            run_trial(self.package, self.station, self.infer, self.folder, 0)
        self.station.close.assert_called_once()
        self.station.observe.assert_not_called()
