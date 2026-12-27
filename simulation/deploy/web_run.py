"""Run the selected experiment on the configured research host and record its outcome."""
import argparse
import json
import os
import subprocess
import time
import traceback
from pathlib import Path
from workbench_project import load_project

load_project()
from dozo.core import run_guard
from dozo.core.paths import PACKAGE_ROOT
from dozo.core.records import write_json as save
from dozo.core.records import digest_json as digest
from dozo.simulation.recording import outcome, seal
from dozo.scenes.web_container_guard import cleanup_container

ROOT = Path(__file__).resolve().parents[1]


class InvalidLaunch(ValueError):
    """A pinned launch changed before execution."""


def run_guarded(command, run_id, env, locks, *, timeout=None, container=False):
    """Run under an independent guard that survives a killed launcher and inherits all three locks."""
    logs = ROOT / "logs"
    deadline = time.time() + timeout if timeout is not None else None
    options = {"module": "dozo.scenes.web_container_guard"} if container else {}
    guard = run_guard.command_line(command, leases=locks, cancel=logs / (run_id + ".cancel"), deadline=deadline, **options)
    # The web launcher locates the installed package through load_project(), which a fresh interpreter
    # cannot inherit. Preserve any engine-specific module roots as well.
    env = {**env, "PYTHONPATH": os.pathsep.join(filter(None, (str(PACKAGE_ROOT), env.get("PYTHONPATH"))))}
    if container:
        env["DOZO_SIM_RUN_ID"] = run_id
    try:
        subprocess.run(guard, check=True, pass_fds=locks, env=env, stdin=subprocess.DEVNULL, start_new_session=True)
    except BaseException:
        if container:
            cleanup_container(logs / (run_id + ".cid"))
        raise


def execute(preset, run_id):
    logs = ROOT / "logs"
    state = logs / "web-simulation.json"
    run = ROOT / "var/runs" / run_id
    report = dict(preset=preset, id=run_id, state="running", started_at=time.time(), log=str(logs / (run_id + ".log")))
    locks = tuple(int(fd) for fd in os.environ["DOZO_SIM_LOCK_FDS"].split(","))
    timeout = None
    try:
        # Only this launcher holds the web-simulation lease, so no other current run owns a .cid.
        for marker in logs.glob("web-*.cid"):
            cleanup_container(marker)
        env = os.environ.copy()
        # Each method, including D455's two separate localizations, reads the
        # same immutable protocol snapshot. Never rewrite the site's defaults.
        pinned_digest = env.get("DOZO_LAUNCH_DIGEST")
        if pinned_digest:
            report["launch_digest"] = pinned_digest
            plan = json.loads((logs / (run_id + ".launch.json")).read_text())
            if digest(plan) != pinned_digest or plan["preset"] != preset:
                raise InvalidLaunch("Launch snapshot failed its integrity check.")
        else:
            # Direct launcher calls take their own snapshot of the active configuration.
            from simulation_catalog import launch_plan, resolve_task
            task = resolve_task(preset, env.get("DOZO_SIM_TASK"))
            plan = launch_plan(preset, task, env.get("DOZO_SIM_METHOD"), env.get("DOZO_SIM_MODEL") or None)
        pin = logs / (run_id + ".launch.json")
        if not pinned_digest:
            save(pin, plan)
        if "grasp" in plan:
            env["DOZO_GRASP_CONFIG"] = str(pin)
        env["DOZO_GPU_INDEX"] = str(plan["execution"]["gpu_index"])
        task, method, settings = plan["task"], plan["method"], plan["execution"]
        report.update(task=task, method=method["label"], method_id=method["id"],
                      requested_model=plan["requested_model"], catalog_revision=plan["catalog_revision"],
                      launch_digest=digest(plan))
        if "template_revision" in plan:
            report["template_revision"] = plan["template_revision"]
        env["DOZO_ROOT"] = str(ROOT)
        config = logs / (run_id + ".config.json")
        save(config, plan["protocol"])
        env["DOZO_SIM_CONFIG"] = str(config)
        if method["models"]:
            report["model"] = plan["protocol"]["model"]
        save(state, report)
        run.parent.mkdir(parents=True, exist_ok=True)
        if preset == "isaac-grasp":
            control = ["--open-jaw", "--publish"] if method["id"] == "open-jaw" else []
            if method["id"] == "agentic_policy_base":
                control = ["--agentic-policy-base"]
            timeout = settings["isaac_timeout_s"]
            run_guarded([ROOT / "bin/dozo-container", ROOT / "deploy/isaac/live_grasp.py", run, *control],
                        run_id, env, locks, timeout=timeout, container=True)
        elif preset == "workcell":
            # The workcell runner limits the time of its render and exits with an error. Its container has the same name.
            run_guarded([ROOT / "runtime/.venv/bin/python", ROOT / "deploy/workcell_run.py", run],
                        run_id, {**env, "PYTHONPATH": str(ROOT / "deploy/workcell")}, locks, container=True)
        elif preset == "mujoco":
            control = ["--open-jaw"] if method["id"] == "open-jaw" else []
            timeout = settings.get("mujoco_timeout_s", 420)  # A pre-upgrade launch may be pinned.
            run_guarded([ROOT / ".mujoco-venv/bin/python", ROOT / "mujoco/grasp.py", run, *control,
                         "--seed", str(settings["seed"]), "--realtime", "--public", ROOT / "var/visualization/live"],
                        run_id, env, locks, timeout=timeout)
        else:
            raise ValueError("Unsupported simulation preset.")
        result = json.loads((run / "result.json").read_text())
        report.update(state="finished", outcome=outcome(result), result=str(run / "result.json"))
        if result.get("error"):
            raise RuntimeError(str(result["error"])[:240])
    except subprocess.CalledProcessError as exc:
        if exc.returncode == run_guard.STOP_CODES["cancelled"] and (logs / (run_id + ".cancel")).exists():
            report.update(state="cancelled")
        elif timeout is not None and exc.returncode == run_guard.STOP_CODES["timeout"]:
            report.update(state="failed", error=f"Simulation timed out after {timeout} s.")
        else:
            report.update(state="failed", error=f"Simulation exited with code {exc.returncode}. See run log.")
    except InvalidLaunch as exc:
        report.update(state="failed", error=str(exc))
    except Exception:
        traceback.print_exc()
        report.update(state="failed", error="Simulation failed. See run log.")
    finally:
        report["finished_at"] = time.time()
        try:
            seal(report, run)
        except (OSError, RuntimeError, ValueError):
            traceback.print_exc()
            report["state"] = "failed"
            report["recording_error"] = "The simulation recording could not be finalized. See run log."
            report.setdefault("error", report["recording_error"])
        # Commit the per-run record before updating the replaceable live status views.
        save(logs / (run_id + ".json"), report)
        save(state, report)
    return report["state"] == "finished"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("preset")
    parser.add_argument("id")
    args = parser.parse_args()
    raise SystemExit(0 if execute(args.preset, args.id) else 1)
