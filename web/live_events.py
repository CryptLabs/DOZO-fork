"""Live event streams from the simulator with continuing workspace checks."""
import json
import os
from pathlib import Path
import time

from session import principal


def serve(handler, path, actor):
    if handler.path not in ("/api/mujoco/events", "/api/isaac-grasp/events"):
        return handler.send_error(404)
    return grasp_events(handler, path.split("/")[2])


def grasp_events(handler, preset, run_id=None):
    root = Path(handler.directory)
    event = root / f'{preset}-event.json'
    legacy = root / f'{preset}-status.json'
    handler.connection.settimeout(8)
    handler.send_response(200)
    handler.send_header('Content-Type', 'text/event-stream')
    handler.send_header('X-Accel-Buffering', 'no')
    handler.end_headers()
    if handler.command == 'HEAD':
        return
    last = None
    heartbeat = 0
    checked = time.monotonic()
    try:
        while True:
            if hasattr(handler, "actor") and time.monotonic() - checked >= 2:
                current = principal(handler)
                if not current or handler.actor.get("workspace") != current.get("workspace"):
                    return
                if current["admin"] != handler.actor["admin"]:
                    return
                if run_id and not handler.resource_scope.allowed("run", run_id):
                    return
                if run_id is None and not current["admin"]:
                    return
                checked = time.monotonic()
            path = event if event.exists() else legacy
            try:
                stamp = path.stat().st_mtime_ns
            except FileNotFoundError:
                stamp = None
            now = time.monotonic()
            if (path, stamp) != last:
                if stamp is None:
                    payload = b'null'
                else:
                    with path.open('rb') as src:
                        stamp = os.fstat(src.fileno()).st_mtime_ns
                        # Old status files contain pretty-printed JSON.
                        payload = src.read().replace(b'\n', b' ')
                # The publisher reuses a file across runs. A new run may belong to another workspace.
                if stamp is not None and (run_id or getattr(handler, "resource_scope", None)):
                    try:
                        row = json.loads(payload)
                    except (ValueError, UnicodeDecodeError):
                        row = None
                    source = row.get("run") if isinstance(row, dict) else None
                    if (not isinstance(source, str) or (run_id is not None and source != run_id)
                            or (run_id is None and not handler.resource_scope.allowed("run", source))):
                        payload = b'null'
                handler.wfile.write(b'data: ' + payload + b'\n\n')
                handler.wfile.flush()
                last = (path, stamp)
                heartbeat = now
            elif now - heartbeat >= 2:
                handler.wfile.write(b'event: heartbeat\ndata: {}\n\n')
                handler.wfile.flush()
                heartbeat = now
            time.sleep(0.2)
    except (ConnectionError, TimeoutError) as exc:
        handler.response_outcome = "timeout" if isinstance(exc, TimeoutError) else "disconnected"
        handler.close_connection = True
