"""Guarded commands keep inherited locks until their process groups are stopped."""

import fcntl
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from dozo.core import child_process

from dozo.core.run_guard import Ended, supervise


def eventually(predicate, timeout=6):
    stop = time.monotonic() + timeout
    while time.monotonic() < stop:
        if predicate():
            return
        time.sleep(.02)
    raise AssertionError("Timed out waiting for the guarded process or its lease.")


def live(pid):
    state = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True).stdout.strip()
    return bool(state and not state.startswith("Z"))


class RunGuardTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cancel, self.pid, self.grandchild = (self.root / name for name in ("cancel", "leader", "grandchild"))
        self.code = """
import os, signal, subprocess, sys, time
from pathlib import Path
root = Path(sys.argv[1])
child = subprocess.Popen([sys.executable, "-c", '''
import os, signal, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(15)
''', str(root / "grandchild")])
while not (root / "grandchild").exists():
    time.sleep(.01)
if sys.argv[2] == "cancel":
    (root / "cancel").touch()
time.sleep(15)
"""
        self.command = [sys.executable, "-c", self.code, str(self.root), "wait"]
        self.cli = [sys.executable, "-m", "dozo.core.run_guard", "--pid-file", str(self.pid),
                    "--poll-s", ".04", "--grace-s", ".2"]

    def test_exit_code_is_returned(self):
        self.assertEqual(supervise([sys.executable, "-c", "raise SystemExit(3)"], poll_s=.02), Ended(3, "exited"))

    def test_signals_only_target_an_unreaped_group(self):
        exits = []
        original = child_process.signal_child_group

        def check(pid, sig):
            exits.append(child_process.child_exit_code(pid, block=False))  # Raises for reaped leaders.
            original(pid, sig)

        with patch.object(child_process, "signal_child_group", check):
            supervise([sys.executable, "-c", "pass"], poll_s=.02)
        self.assertEqual(exits, [0, 0])

    def test_cancel_kills_descendants_then_releases(self):
        released = []
        def release():
            released.append(not live(int(self.grandchild.read_text())))
        result = supervise([*self.command[:-1], "cancel"], cancel=self.cancel, grace_s=.2, poll_s=.02, release=release)
        self.assertEqual(result, Ended(None, "cancelled"))
        self.assertEqual(released, [True])

    def test_external_cleanup_still_runs_if_group_cleanup_fails(self):
        released = []
        with patch("dozo.core.run_guard.subprocess.Popen"), patch("dozo.core.run_guard.child_exit_code", return_value=0), \
                patch("dozo.core.run_guard.stop_child_group", side_effect=OSError("cleanup failed")):
            with self.assertRaisesRegex(OSError, "cleanup failed"):
                supervise(self.command, release=lambda: released.append(True))
        self.assertEqual(released, [True])

    def test_deadline_stops_the_run(self):
        start = time.time()
        result = supervise(self.command, deadline=start + .6, grace_s=.2, poll_s=.02)
        self.assertEqual(result, Ended(None, "timeout"))
        self.assertLess(time.time() - start, 2)
        self.assertFalse(live(int(self.grandchild.read_text())))

    def test_a_deadline_already_passed_starts_nothing(self):
        released = []
        result = supervise(self.command, deadline=time.time() - 1, pid_file=self.pid, release=lambda: released.append(1))
        self.assertEqual((result, released, self.pid.exists()), (Ended(None, "timeout"), [1], False))

    def test_a_supervisor_already_gone_starts_nothing(self):
        result = supervise(self.command, parent=os.getpid(), pid_file=self.pid)
        self.assertEqual((result, self.pid.exists()), (Ended(None, "orphaned"), False))

    def test_pid_file_names_the_command_before_it_runs(self):
        result = supervise([sys.executable, "-c", "import os,sys;assert int(open(sys.argv[1]).read())==os.getpid()", str(self.pid)],
                           pid_file=self.pid, poll_s=.02)
        self.assertEqual(result, Ended(0, "exited"))

    def test_lost_supervisor_stops_the_group_and_frees_the_lease(self):
        with (self.root / "worker.lock").open("a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            command = [*self.cli, "--lease", str(lease.fileno())]
            wrapper = """import os, subprocess, sys
args = sys.argv[2:]
args[args.index("parent")] = str(os.getpid())
subprocess.run(args, pass_fds=(int(sys.argv[1]),))
"""
            supervisor = subprocess.Popen([sys.executable, "-c", wrapper, str(lease.fileno()), *command,
                                           "--parent", "parent", "--", *self.command], pass_fds=(lease.fileno(),))
            try:
                eventually(lambda: self.grandchild.exists() and self.grandchild.stat().st_size)
            finally:
                supervisor.kill()
                supervisor.wait(timeout=5)
        eventually(lambda: not live(int(self.grandchild.read_text())))
        with (self.root / "worker.lock").open("a") as check:
            def unlocked():
                try:
                    fcntl.flock(check, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return True
                except BlockingIOError:
                    return False
            eventually(unlocked)

    def test_sigterm_to_the_guard_stops_the_group(self):
        with subprocess.Popen([*self.cli, "--", *self.command]) as guard:
            eventually(lambda: self.grandchild.exists() and self.grandchild.stat().st_size)
            guard.terminate()
            self.assertEqual(guard.wait(timeout=5), 143)
        self.assertFalse(live(int(self.grandchild.read_text())))

    def test_a_command_killed_by_the_signal_that_also_reached_the_guard_counts_as_interrupted(self):
        code = "import os,signal;os.kill(os.getppid(), signal.SIGTERM);os.kill(os.getpid(), signal.SIGTERM)"
        self.assertEqual(supervise([sys.executable, "-c", code], poll_s=.1), Ended(None, "interrupted"))
