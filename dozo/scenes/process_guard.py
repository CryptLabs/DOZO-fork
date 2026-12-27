"""Keep a scene's GPU and owner leases until its native process group is gone.

The HTTP service transfers both locked FDs to this process. Its only child is
the supervisor, which starts a new session containing the VLA process, native
runtime and encoders. Keep the supervisor PID *unreaped* during cleanup so its
group ID cannot be reassigned to an unrelated process.
"""

import argparse
from pathlib import Path
import re
import subprocess
import sys
import time

from dozo.core import run_guard
from dozo.scenes import runtime
from dozo.training.vla_runs import read, write


# The runs that start a named container through bin/dozo-container: a scene, or an Isaac preset of the web launcher.
CONTAINER_RUN = re.compile(runtime.RUN_ID.pattern + r"|web-(?:isaac-grasp|workcell)-[0-9a-f]{12}")


def remove_container(identity, settings):
    # docker run executes via the daemon. Killing its client cannot prove that
    # the exact run's container stopped. Retain the GPU lease if the daemon is
    # temporarily unavailable instead of treating a failed removal as success.
    if not CONTAINER_RUN.fullmatch(identity):
        raise ValueError("Invalid native container identity")
    name = "dozo-" + identity
    while True:
        try:
            result = subprocess.run(
                ["docker", "rm", "-f", name],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=settings["command_timeout_s"],
            )
            if not result.returncode or "no such container" in result.stderr.lower():
                return
            print("Waiting for container cleanup:", result.stderr.strip(), flush=True)
        except (OSError, subprocess.TimeoutExpired) as error:
            print("Waiting for container cleanup:", error, flush=True)
        time.sleep(settings["retry_delay_s"])


def supervise(root, identity, leases):
    folder = runtime.run_folder(root, identity)
    plan = read(folder / "plan.json")
    command = [sys.executable, "-m", "dozo.scenes.runtime", str(root), identity, "--leases", *map(str, leases)]

    def release():
        if plan["engine"] == "isaac":
            remove_container(identity, plan["settings"]["container_cleanup"])

    ended = run_guard.supervise(command, leases=leases, cancel=folder / "cancel", grace_s=0, release=release)
    job = read(folder / "job.json")
    if job["state"] in runtime.ACTIVE:
        if ended.reason == "cancelled":
            job.update(state="cancelled", stage="Cancelled", error=None)
        else:
            job.update(state="interrupted", stage="Interrupted",
                       error="The scene supervisor exited before finalization. Its native processes were stopped.")
        write(folder / "job.json", dict(job, updated_at=time.time()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("id")
    parser.add_argument("leases", nargs="+", type=int)
    args = parser.parse_args()
    supervise(args.root, args.id, tuple(args.leases))
