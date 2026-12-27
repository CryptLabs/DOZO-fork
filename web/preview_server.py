"""Serve the research gateway: sign-in, the workbench and the research APIs under ``--launch-root``.

Without ``--launch-root`` it runs as the camera preview service, which redirects page requests to the
research gateway and answers 404 to API requests.
"""
import argparse
import gzip
import json
import re
import sqlite3
import ssl
import threading
import time
import uuid
from contextlib import ExitStack
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

from workbench_http import (PRIVATE_REVALIDATE, PUBLIC_GUIDE, VENDOR_MODEL, BoundedHeaders, WorkbenchHTTPServer,
                            copy_body, is_document_navigation, send_http_error, wants_error_page)
import access_gateway
import api_routes
from session import research_can_edit
from workbench_project import load_project

load_project()

from dozo.core.service_logging import configure, http_log, request_id

# Only fixed route families enter the service journal. Never copy user-supplied path segments.
def request_route(path):
    path = path.partition("?")[0]
    if path in ("/api/sim/telemetry", "/api/studies/catalog", "/api/compute/state"):
        return path
    parts = path.split("/", 3)
    if len(parts) > 2 and parts[1] == "api":
        return "/api/" + (parts[2] if parts[2] in access_gateway.RESEARCH_API_FAMILIES else "other")
    return "/" + parts[1] if len(parts) > 1 and parts[1] in ("workbench", "docs") else "/"

HARDWARE_PACKAGE_MEDIA = re.compile(r"/api/hardware/library/(?:packages/[a-f0-9]{64}/files/.+|sources/[a-z0-9][a-z0-9-]{0,63}/image)\Z")
SCENE_PREVIEW_MEDIA = re.compile(r"/api/scenes/(?:asset-(?:material|mesh|thumbnail)|(?:scene-[0-9a-f]{64}/)?assets/[a-z][a-z0-9_-]{0,63}/thumbnail)\Z")

def json_encoding(header, size):
    weights = {}
    for offer in header.lower().split(","):
        coding, *params = offer.strip().split(";")
        quality = 1.0
        for param in params:
            name, sep, value = param.strip().partition("=")
            if name == "q" and sep:
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        weights[coding.strip()] = quality if 0 <= quality <= 1 else 0
    gzip_weight = weights.get("gzip", weights.get("*", 0))
    identity_weight = weights.get("identity", 0 if weights.get("*") == 0 else 1)
    if gzip_weight and (not identity_weight or size >= 4096 and gzip_weight >= weights.get("identity", 0)):
        return "gzip"
    return "identity" if identity_weight else None


class RequestTrace(BoundedHeaders):
    """Share request correlation and safe diagnostics with the sealed release entry."""

    # Headers and short JSON bodies are separate writes. Send both without waiting for a delayed ACK.
    disable_nagle_algorithm = True

    def log_error(self, fmt, *args):
        # BaseHTTPRequestHandler catches socket timeouts internally.
        if any(isinstance(arg, TimeoutError) for arg in args):
            self.response_outcome = "timeout"
        else:
            http_log.warning("HTTP protocol error")

    def handle_expect_100(self):
        # An interim response has neither a body nor a connection decision.
        self.send_response_only(100)
        BaseHTTPRequestHandler.end_headers(self)
        return True

    def send_response(self, code, message=None):
        # A domain error after headers cannot be reported as a second reply on this connection.
        if self.response_started:
            self.close_connection = True
            raise ConnectionAbortedError("Response already started")
        super().send_response(code, message)

    def send_header(self, keyword, value):
        if keyword.lower() == "content-length":
            if self.response_length is not None or not re.fullmatch(r"[0-9]{1,20}", value):
                self.close_connection = True
            else:
                self.response_length = int(value)
        elif keyword.lower() == "transfer-encoding":
            self.close_connection = True
        super().send_header(keyword, value)

    def _may_reuse(self):
        # Only requests known to have no body can safely leave the next byte to the parser.
        return (not self.close_connection and self.request_version == "HTTP/1.1"
                and self.command in ("GET", "HEAD") and not self.headers.defects
                and not self.workbench_error_document
                and self.headers.get_all("Content-Length", []) in ([], ["0"])
                and "Transfer-Encoding" not in self.headers
                and not any(token.strip().lower() == "close"
                            for value in self.headers.get_all("Connection", []) for token in value.split(","))
                and (self.response_length is not None or self.response_status in (204, 304))
                and hasattr(self.server, "keep") and self.server.keep(self.client_address))

    def end_headers(self):
        if not self._may_reuse():
            self.send_header("Connection", "close")
        if identity := request_id.get():
            self.send_header("X-Request-ID", identity)
        self.response_started = True
        super().end_headers()

    def parse_request(self):
        parsed = super().parse_request()
        if parsed:
            self.dispatch_started = time.monotonic()
        return parsed

    def log_request(self, code="-", size="-"):
        self.response_status = int(code)
        self.response_ready = time.monotonic()

    def handle_one_request(self):
        if not self.close_connection and not self.await_next_request():
            self.close_connection = True
            return
        # The same handler serves the whole connection. Keep only socket/setup state between requests.
        connection_state = vars(self).copy()
        token = request_id.set(uuid.uuid4().hex)
        started = time.monotonic()
        self.response_status = self.response_length = None
        self.dispatch_started = self.response_ready = None
        self.response_outcome = "complete"
        self.response_started = False
        self.workbench_error_document = False
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ssl.SSLEOFError):
            self.response_outcome = "disconnected"
            self.close_connection = True
        except Exception as exc:
            self.response_outcome = "failed"
            http_log.exception("Request failed")
            self.close_connection = True
            if not self.response_started and getattr(self, "headers", None) is not None:
                self._headers_buffer = []
                self.cache_header_set = False
                self.response_length = None
                if isinstance(exc, sqlite3.Error):
                    from workbench_http import fault_reply
                    fault_reply(self, exc, "Storage is unavailable.")
                else:
                    self.send_error(500)
        finally:
            try:
                if self.response_status is not None or self.response_outcome != "complete":
                    method = getattr(self, "command", None)
                    finished = time.monotonic()
                    # Browsers may preconnect seconds before sending the request headers.
                    dispatched = self.dispatch_started or started
                    http_log.info("HTTP request", extra={
                        "method": method if method in ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS") else "other",
                        "route": request_route(getattr(self, "path", "")), "status": self.response_status,
                        "wait_ms": round((dispatched - started) * 1000, 3),
                        "handler_ms": round(((self.response_ready or finished) - dispatched) * 1000, 3),
                        "duration_ms": round((finished - dispatched) * 1000, 3), "outcome": self.response_outcome,
                    })
            finally:
                request_id.reset(token)
                if not self.response_started or self.response_outcome != "complete":
                    self.close_connection = True
                if not self.close_connection:
                    vars(self).clear()
                    vars(self).update(connection_state)
                    self.close_connection = False


class Handler(RequestTrace, SimpleHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def copyfile(self, source, outputfile):
        # Legacy preview paths also use SimpleHTTPRequestHandler on files that can change.
        if self.response_length is None:
            return super().copyfile(source, outputfile)
        copy_body(self, source, self.response_length)

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        send_http_error(self, code)

    def do_GET(self):
        if not access_gateway.allow(self):
            return
        path = urlsplit(self.path).path
        root = self.server.launch_root
        if root is not None:
            route = api_routes.match(path)
            if route and route.scoped:
                return api_routes.handler(route)(self, path, getattr(self, "actor", None))
            from workbench_http import serve_build
            if serve_build(self, path, root / "workbench"):
                return
        if path not in access_gateway.LEGACY_PREVIEW_PATHS:
            return self.send_error(404)
        if self.command == "HEAD":
            return super().do_HEAD()
        return super().do_GET()

    def do_POST(self):
        if not access_gateway.allow(self):
            return
        path = urlsplit(self.path).path
        route = api_routes.match(path)
        if self.server.launch_root is None or not route or not route.scoped:
            return self.send_error(404)
        # Also enforce registered writes on the explicitly unsecured loopback fixture.
        from write_routes import match
        if not match(self.command, path):
            return self.send_error(404)
        return api_routes.handler(route)(self, path, getattr(self, "actor", None))

    do_PUT = do_POST

    def do_HEAD(self):
        # Capability checks and resource metadata must match a GET for the same URL.
        return self.do_GET()

    def json_reply(self, status, data, *, etag=None, response_headers=()):
        if status >= 400 and wants_error_page(self):
            return send_http_error(self, status, response_headers=response_headers)
        if hasattr(self, "actor") and not self.path.startswith(("/api/auth/", "/api/admin/", "/api/access/")):
            from workspace_scope import response
            data = response(self, status, data)
        payload = None
        tag = etag
        path = urlsplit(self.path).path
        route = api_routes.match(path)
        if tag is None and status == 200 and self.command in ("GET", "HEAD") and api_routes.has(route, "etag", path):
            import hashlib
            payload = json.dumps(data).encode()
            tag = '"' + hashlib.sha256(payload).hexdigest() + '"'
        if path == "/api/sim/telemetry":
            payload = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
        negotiates = status == 200 and self.command in ("GET", "HEAD") and api_routes.has(route, "gzip", path)
        encoding = None
        if negotiates:
            if payload is None:
                payload = json.dumps(data).encode()
            encoding = json_encoding(self.headers.get("Accept-Encoding", ""), len(payload))
            if not encoding:
                self.send_response(406)
                self.send_header("Vary", "Accept-Encoding")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        if negotiates and tag:
            # Both encodings represent the same authorized document. Weak validation avoids
            # compressing a body on conditional reads and permits byte differences between encoders.
            tag = "W/" + tag if not tag.startswith("W/") else tag
        validators = self.headers.get("If-None-Match", "")
        matches = validators == tag
        if negotiates and tag:
            matches = any(v.strip().removeprefix("W/") in ("*", tag.removeprefix("W/"))
                          for v in validators.split(","))
        if tag and matches:
            self.send_response(304)
            if negotiates:
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("ETag", tag)
            self.end_headers()
            return
        if payload is None:
            payload = json.dumps(data).encode()
        compressed = encoding == "gzip"
        if compressed:
            payload = gzip.compress(payload, compresslevel=4, mtime=0)
        self.send_response(status)
        for name, value in response_headers:
            self.send_header(name, value)
        if negotiates:
            self.send_header("Vary", "Accept-Encoding")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        if tag:
            self.send_header('ETag', tag)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ssl.SSLEOFError):
                # Domain handlers must not retry a response after its headers are sent.
                self.response_outcome = "disconnected"
                self.close_connection = True

    def gpu_status(self, refresh=False):
        server = self.server
        with server.gpu_mutex:
            if not refresh and time.monotonic() < server.gpu_expires:
                return server.gpu_state
            from dozo.training.numerical_cuda import device_status
            from simulation_catalog import EXECUTION
            state = device_status(EXECUTION['gpu_index'])
            server.gpu_state, server.gpu_expires = state, time.monotonic() + 4
            return state

    def do_OPTIONS(self):
        self.send_error(405)

    def operator_request(self, action):
        origin = self.headers.get('Origin', '')
        role = 'research' if getattr(self.server, 'gateway_role', None) == 'research' else None
        trusted_origin = origin == access_gateway.browser_origin(self)
        authorized = research_can_edit(self, admin_only=action == "settings")
        if action == "arena-preferences":
            authorized = authorized or getattr(self, "resource_scope", None) is not None
            action = "arena"
        if action == "assistant":
            # Every workspace member talks to RA; its tools check the member's role themselves.
            authorized = authorized or getattr(self, "resource_scope", None) is not None
        return (authorized and trusted_origin
                and access_gateway.valid_host(self, role) and self.headers.get('X-Workcell-Action') == action)

    def send_header(self, keyword, value):
        if keyword.lower() == "content-type":
            self.sends_video = value.startswith("video/")
        if keyword.lower() == "cache-control":
            self.cache_header_set = True
            if getattr(self.server, "gateway_role", None):
                path = urlsplit(self.path).path
                # Model geometry stays behind normal account checks, including on a 304.
                model_validation = value == PRIVATE_REVALIDATE and (VENDOR_MODEL.fullmatch(path) or SCENE_PREVIEW_MEDIA.fullmatch(path) or HARDWARE_PACKAGE_MEDIA.fullmatch(path))
                if not (access_gateway.is_public_build_file(path) or PUBLIC_GUIDE.fullmatch(path) or model_validation):
                    value = "private, no-store"
        super().send_header(keyword, value)

    def end_headers(self):
        if getattr(self.server, "gateway_role", None):
            access_gateway.headers(self)
        if not getattr(self, "cache_header_set", False):
            self.send_header("Cache-Control", "no-store")
        self.cache_header_set = False
        super().end_headers()


def wait_for_release_acceptance(server, launch_root):
    """Expose the sealed entry while the deployer checks the actual bound TLS socket."""
    marker = launch_root / "var/dozo/releases/.https-acceptance"
    if not marker.exists():
        return
    from workbench_http import send_file, serve_build
    release = json.loads(marker.read_bytes())
    directory = launch_root / "workbench"
    try:
        sealed_files = set(json.loads((directory / "bundle.json").read_bytes())["files"])
    except FileNotFoundError:
        sealed_files = set()

    class AcceptanceHandler(RequestTrace, BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            if self.path == "/workbench/" and not is_document_navigation(self):
                return serve_build(self, path, directory)
            if (path.startswith(("/workbench/assets/", "/workbench/model/", "/workbench/errors/"))
                    and access_gateway.is_public_build_file(path)
                    and path.removeprefix("/workbench/") in sealed_files):
                return send_file(self, directory / path.removeprefix("/workbench/"))
            self.send_error(503)

        do_HEAD = do_GET

        def end_headers(self):
            self.send_header("X-DOZO-Acceptance", release)
            access_gateway.headers(self)
            super().end_headers()

        def send_error(self, code, message=None, explain=None):
            # All other verbs and paths are unavailable until the real release is accepted.
            self.close_connection = True
            send_http_error(self, 503, "Release acceptance in progress.", updating=True)

    regular = server.RequestHandlerClass
    server.RequestHandlerClass = AcceptanceHandler
    server.timeout = 0.1
    try:
        while marker.exists():
            server.handle_request()
    finally:
        server.RequestHandlerClass = regular
        server.timeout = None


def serve_gateway(serve, launch_root):
    """Opening an idle WAL handle is optional. Each request still checks its own grants."""
    with ExitStack() as stack:
        if launch_root:
            from resource_catalog import ResourceCatalog
            try:
                stack.enter_context(ResourceCatalog(launch_root).keep_open())
            except (OSError, sqlite3.Error) as exc:
                http_log.warning("Resource catalog retention unavailable (%s)", type(exc).__name__)
        serve()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--site-service', choices=('research','camera-preview'))
    parser.add_argument('--bind')
    parser.add_argument('--port', type=int)
    parser.add_argument('--launch-root', type=Path)
    parser.add_argument('--operator', action='append', default=[])
    args = parser.parse_args()
    if args.site_service:
        from site_config import site
        net = site()["network"]
        if args.bind or args.port or args.operator:
            parser.error("Choose the site service or explicit connection settings")
        research = args.site_service == "research"
        node = net["research" if research else "workcell"]
        args.bind = node["listen_host"] if research else node["host"]
        if research and args.launch_root:
            from listener_settings import configured_host
            args.bind = configured_host(args.launch_root)
        args.port = node["port"] if research else net["camera_preview_port"]
        args.operator = [*net["operator_clients"], node["host"]] if research else []
    if not args.bind or not args.port:
        parser.error("Supply a site service or both --bind and --port")
    configure('gateway')
    root = args.root.resolve(strict=True)
    server = WorkbenchHTTPServer((args.bind, args.port), partial(Handler, directory=str(root)))
    from lab_tls import setup_listener
    scheme = setup_listener(server, research_root=args.launch_root)
    server.launch_root = args.launch_root
    server.active_listen_host = args.bind
    server.gateway_role = "research" if args.launch_root else "preview"
    # The installed gateway serves browser requests on one origin.
    server.operators = set(args.operator)
    if args.launch_root:
        wait_for_release_acceptance(server, args.launch_root)
        from accounts import Accounts
        server.accounts = Accounts(args.launch_root)
        from hardware_library import start_package_maintenance
        server.package_maintenance = start_package_maintenance(server.accounts, args.launch_root)
        from dozo.model_arena.snapshot import ArenaSnapshot
        server.arena_snapshot = ArenaSnapshot(args.launch_root)
        server.arena_snapshot.start()
        from dozo.training.checkpoints import warm_registry
        threading.Thread(target=warm_registry, args=(args.launch_root,), daemon=True, name="checkpoint-index").start()
        if (args.launch_root / "var/dozo/arena/leaderboards.sqlite3").is_file():
            from dozo.model_arena.jobs import kick
            kick(args.launch_root)
        if (args.launch_root / "var/dozo/hub/imports.sqlite3").is_file():
            from hub_api import ensure_worker
            ensure_worker(server)
    server.gpu_mutex = threading.Lock()
    server.gpu_expires = 0
    stop_telemetry = None
    stop_catalogs = None
    if args.launch_root:
        from dozo.assistant.store import start_catalog_maintenance
        stop_catalogs = start_catalog_maintenance(args.launch_root, before_scan=server.accounts.cleanup_assistant)
        from simulation_telemetry import research_sampler
        from telemetry_archive import TelemetryArchive
        server.telemetry = TelemetryArchive(args.launch_root, 'research')
        stop_telemetry = server.telemetry.start(research_sampler(args.launch_root))
        from hardware_instances import InstanceCollector
        server.instance_collector = InstanceCollector(server)
        server.instance_collector.thread.start()
        from notification_api import ensure_watcher
        ensure_watcher(server)
        from study_api import start_dispatcher, stop_dispatcher
        start_dispatcher(server)
        from rsi_api import start_driver, stop_driver
        start_driver(server)
    serve = server.serve_forever
    if args.site_service == "research" and args.launch_root:
        from listener_settings import ListenerControl
        server.listener_control = ListenerControl(server, args.bind)
        serve = server.listener_control.serve_forever
    http_log.info("%s listener on port %s", scheme.upper(), server.server_port)
    try:
        serve_gateway(serve, args.launch_root)
    except KeyboardInterrupt:
        pass
    finally:
        if args.launch_root:
            stop_driver(server)
            stop_dispatcher(server)
        if getattr(server, "package_maintenance", None):
            server.package_maintenance.set()
        if getattr(server, "arena_snapshot", None):
            server.arena_snapshot.stop.set()
        if stop_catalogs is not None:
            stop_catalogs.set()
        if getattr(server, "instance_collector", None):
            server.instance_collector.stop()
        if stop_telemetry is not None:
            stop_telemetry.set()
        if getattr(server, "hub_worker", None):
            server.hub_worker.stop()
        server.server_close()
