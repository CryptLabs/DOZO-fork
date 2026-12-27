"""Own the recipe process group and its leases until even an interrupted supervisor is gone."""
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys
import time

from dozo.core.execution_revision import execution_revision
from dozo.core.paths import PACKAGE_ROOT
from dozo.core.records import write_json
from dozo.core.research_config import settings_revision


def _record_end(folder, environment, module):
    """Record the code revision again once the recipe has ended.

    A recipe can import a module or start a worker at any time, so sources edited while it ran may be in its
    result. The difference is shown on the run and does not fail it, because the edit may concern other code.
    When the sources cannot be read any more, the record says so instead of leaving the check out.
    """
    try:
        environment["code_revision_at_end"] = execution_revision(PACKAGE_ROOT, module)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        environment["code_revision_at_end"] = {"error": str(error)[:500]}
    try:
        write_json(folder / ".runtime-environment", environment)
    except OSError as error:
        print(f"The code revision at the end of the run is not recorded: {error}", file=sys.stderr)


def run(parent, folder, command):
    stopping = False
    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    versions = {}
    for name in ("numpy", "scipy", "torch", "mujoco", "isaacsim"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            pass
    expected = json.loads((folder / "job.json").read_bytes()).get("code_revision") or {}
    try:
        observed = execution_revision(PACKAGE_ROOT, command[1]) or {}
    except ValueError as error:  # This interpreter cannot find the recipe that admission pinned.
        print(error, file=sys.stderr)
        observed = {}
    changed = expected.get("source") in ("checkout-runtime", "installed-runtime") and expected["revision"] != observed.get("revision")
    environment = {"python": sys.version, "executable": sys.executable,
                   "system": platform.system(), "machine": platform.machine(), "packages": versions,
                   "code_revision": observed, "code_changed": changed, "settings_revision": settings_revision()}
    write_json(folder / ".runtime-environment", environment)
    if changed:
        return 1
    if stopping or os.getppid() != parent:
        return 1
    child = subprocess.Popen([sys.executable, *command], stdin=subprocess.DEVNULL)
    try:
        while not stopping and os.getppid() == parent:
            result = child.poll()
            if result is not None:
                _record_end(folder, environment, command[1])
                return result if result >= 0 else 128 - result
            time.sleep(0.05)
        return 1
    finally:
        if child.poll() is None or os.getppid() != parent:
            # The guard leads this session. Its supervisor can also clean up if the guard dies first.
            os.killpg(os.getpgrp(), signal.SIGKILL)


if __name__ == "__main__":
    raise SystemExit(run(int(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]))
