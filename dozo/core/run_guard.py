"""Keep native processes in one group until their launcher has reclaimed the run's resources."""

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from dozo.core.child_process import child_exit_code, stop_child_group


@dataclass(frozen=True)
class Ended:
    """A child exit code, or a reason the guard stopped its group."""

    code: int | None
    reason: str


STOP_CODES = {"cancelled": 130, "timeout": 124, "interrupted": 143, "orphaned": 125}


def supervise(command, *, leases=(), cancel=None, deadline=None, parent=None, grace_s=10.0, poll_s=.25,
              release=None, pid_file=None, **popen):
    """Run one command in its own session from the main thread of a dedicated guard.

    The command inherits the locked descriptors in leases. The guard keeps its copies until the
    group is stopped and release() has reclaimed any external resources. A cancellation file, a
    wall-clock deadline (Unix seconds), loss of the direct parent, SIGTERM or SIGINT stops the group.
    A pid_file names the group leader before the command starts. A PID alone cannot prove ownership
    after a crash and must never be used to signal a process that could have reused the number.
    """
    own = os.getpid()
    signalled = False

    def interrupt(*_):
        nonlocal signalled
        signalled = True

    def stop_reason():
        if signalled:
            return "interrupted"
        if cancel is not None and Path(cancel).exists():
            return "cancelled"
        if deadline is not None and time.time() >= deadline:
            return "timeout"
        if parent is not None and os.getppid() != parent:
            return "orphaned"
        return None

    def name_child():
        if pid_file is not None:
            Path(pid_file).write_text(str(os.getpid()))
        if os.getppid() != own:
            os._exit(1)

    previous = {sig: signal.signal(sig, interrupt) for sig in (signal.SIGTERM, signal.SIGINT)}
    child = code = None
    try:
        reason = stop_reason()
        if reason is None:
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True,
                                     pass_fds=leases, preexec_fn=name_child, **popen)
            while (code := child_exit_code(child.pid, block=False)) is None:
                reason = stop_reason()
                if reason:
                    break
                time.sleep(poll_s)
            if code and signalled:
                # A service manager may have signalled the entire service at once.
                reason = "interrupted"
    finally:
        try:
            try:
                if child is not None:
                    stop_child_group(child, grace_s)
            finally:
                if release is not None:
                    release()
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    return Ended(None, reason) if reason else Ended(code, "exited")


def request_stop(path):
    """Publish a zero-byte cancellation marker once without touching an existing file."""
    try:
        with path.open("xb"):
            pass
    except FileExistsError:
        if path.is_symlink() or not path.is_file():
            raise


def command_line(command, *, leases, cancel, deadline=None, grace_s=10.0, module="dozo.core.run_guard"):
    """Build a detached guard invocation for an immediate subprocess of this launcher."""
    args = [sys.executable, "-m", module, "--parent", str(os.getpid()),
            "--cancel", str(cancel), "--grace-s", str(grace_s)]
    if deadline is not None:
        args.extend(["--deadline", str(deadline)])
    for fd in leases:
        args.extend(["--lease", str(fd)])
    return [*args, "--", *command]


def main(*, release=None):
    """Run the CLI with optional cleanup supplied by a domain-specific guard."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lease", type=int, action="append", default=[])
    parser.add_argument("--parent", type=int)
    parser.add_argument("--cancel", type=Path)
    parser.add_argument("--deadline", type=float)
    parser.add_argument("--pid-file", type=Path)
    parser.add_argument("--grace-s", type=float, default=10.)
    parser.add_argument("--poll-s", type=float, default=.25)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.poll_s <= 0 or args.grace_s < 0:
        parser.error("Supply a command, positive poll interval and nonnegative grace period.")
    result = supervise(command, leases=args.lease, parent=args.parent, cancel=args.cancel, deadline=args.deadline,
                       pid_file=args.pid_file, grace_s=args.grace_s, poll_s=args.poll_s, release=release)
    if result.code is None:
        return STOP_CODES[result.reason]
    return result.code if result.code >= 0 else 128 - result.code


if __name__ == "__main__":
    raise SystemExit(main())
