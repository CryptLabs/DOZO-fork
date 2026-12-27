"""Catalog and simulation launches on the research host."""
from contextlib import ExitStack
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid

from json_request import request_body
from session import research_can_edit
from workbench_runs import current_job, index_lock


def publish_submission(logs, run):
    """Keep each accepted run's chosen task even if its child never starts."""
    from dozo.core.records import write_json
    for path in (logs / (run['id'] + '.json'), logs / 'web-simulation.json'):
        write_json(path, run)


def launch_status(handler):
    data, _, _ = current_job(handler.server.launch_root)
    from workspace_scope import can_publish_observations, workcell_capture_enabled
    edit = research_can_edit(handler)
    may_record = edit and can_publish_observations(handler)
    # Scene runs reserve the GPU unless MuJoCo renders on the CPU (dozo.scenes.runtime).
    cpu_mujoco = os.environ.get("MUJOCO_GL", "egl").lower() == "osmesa"
    return dict(run=data, gpu=handler.gpu_status(), operator=edit, can_record_workcell=may_record,
                workcell_capture_enabled=workcell_capture_enabled(handler) if may_record else None,
                mujoco_cpu_render=cpu_mujoco)


def serve_catalog(handler, path, actor):
    from simulation_catalog import get_catalog
    return handler.json_reply(200, get_catalog())


def serve(handler, path, actor):
    if handler.command in ("GET", "HEAD"):
        return handler.json_reply(200, launch_status(handler))
    if not handler.operator_request("launch"):
        return handler.json_reply(403, {"error": "This change requires an authorized workspace role and a same-origin request."})
    root = handler.server.launch_root
    length = handler.headers.get('Content-Length', '')
    if not length.isdigit() or not 0 < int(length) <= 512:
        return handler.json_reply(400, {'error': 'Invalid request size'})
    try:
        from simulation_catalog import ModelConfigurationError, get_catalog, launch_plan, resolve_task, digest
        revision = handler.headers.get("X-Dozo-Sim-Config")
        if revision != get_catalog()["revision"]:
            return handler.json_reply(409 if revision else 428, {"error": "Reload the simulation catalog and review the current settings."})
        body = request_body(handler, 512)
        if set(body) == {"template_revision"}:
            from dozo.core.workspace_settings import WorkspaceSettings
            from dozo.data.integrity import IntegrityError
            from simulation_catalog import saved_example_plan
            ctx = getattr(handler, "resource_scope", None)
            versions = WorkspaceSettings(root, ctx.workspace if ctx else "legacy")
            template_revision = body["template_revision"]
            if not isinstance(template_revision, str) or not re.fullmatch("[0-9a-f]{64}", template_revision):
                raise ValueError("Invalid example revision")
            try:
                saved = versions.get("simulation", template_revision)
            except KeyError:
                return handler.json_reply(404, {"error":"Unknown workspace template."})
            except IntegrityError as exc:
                return handler.json_reply(409, {"error":str(exc)})
            plan = saved_example_plan(saved, template_revision)
            preset, task, model = plan["preset"], plan["task"], plan["requested_model"]
        else:
            if body.keys() - {"preset", "task", "method", "model"}:
                raise ValueError("Unknown launch parameter")
            preset = body['preset']
            task = resolve_task(preset, body.get('task'))
            model = body.get('model')
            plan = launch_plan(preset, task, body.get('method'), model)
        method = plan['method']
    except ModelConfigurationError as exc:
        return handler.json_reply(400, {'error': str(exc)})
    except (KeyError, TypeError, ValueError):
        return handler.json_reply(400, {'error': 'Unsupported simulation task, method or model.'})
    if hasattr(handler, "actor"):
        from workspace_scope import check_launch
        if not check_launch(handler, preset):
            return
    from dozo.training.gpu_devices import acquire_lease
    logs = root / 'logs'
    with ExitStack() as stack:
        locks = []
        try:
            for name in ('web-simulation', 'simulation-gpu', 'simulation-preview'):
                lock = stack.enter_context((logs / (name + '.lock')).open('a'))
                acquire_lease(lock)
                locks.append(lock.fileno())
        except BlockingIOError:
            return handler.json_reply(409, {'error': 'A simulation or camera publisher is already running.'})
        gpu = handler.gpu_status(refresh=True)
        if not gpu['ready']:
            return handler.json_reply(409, {'error': gpu['message']})
        from workspace_scope import native_publication
        with index_lock(logs), native_publication(handler, "run") as reserve:
            run_id = 'web-' + preset + '-' + uuid.uuid4().hex[:12]
            try:
                reserve(run_id)
            except PermissionError:
                return handler.json_reply(403, {"error": "Workspace access changed before launch."})
            log_path = logs / (run_id + '.log')
            log = stack.enter_context(log_path.open('x'))
            run = dict(id=run_id, preset=preset, task=task, method_id=method['id'],
                       method=method['label'], requested_model=model, model=plan['protocol']['model'], state='starting', log=str(log_path))
            run.update(catalog_revision=plan["catalog_revision"], launch_digest=digest(plan))
            if "template_revision" in plan:
                run["template_revision"] = plan["template_revision"]
            with (logs / (run_id + '.launch.json')).open('x') as pin:
                json.dump(plan, pin, allow_nan=False)
                pin.flush()
                os.fsync(pin.fileno())
            publish_submission(logs, run)
        try:
            child = subprocess.Popen([sys.executable, root / 'deploy/web_run.py', preset, run_id],
                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                pass_fds=tuple(locks), env={**os.environ, 'DOZO_SIM_RESERVED':'1',
                'DOZO_SIM_LOCK_FDS':','.join(map(str,locks)), 'DOZO_SIM_TASK':task,
                'DOZO_SIM_METHOD':method['id'], 'DOZO_SIM_MODEL':model or '', 'DOZO_LAUNCH_DIGEST':run['launch_digest']})
        except OSError:
            from dozo.simulation.recording import seal
            logging.getLogger("dozo.http").exception("Simulation launch failed")
            message = "The simulation could not start. See the service log."
            run.update(state='failed', finished_at=time.time(), error=message)
            seal(run, root / 'var/runs' / run_id)
            publish_submission(logs, run)
            return handler.json_reply(503, {'error': message})
        threading.Thread(target=child.wait, daemon=True).start()
    return handler.json_reply(202, run)
