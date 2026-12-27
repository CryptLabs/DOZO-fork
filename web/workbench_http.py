"""Serve only the workbench build and named sensor files on the private lab network."""

import io
import json
import logging
import mimetypes
import os
import re
import socket
import ssl
import sqlite3
from subprocess import TimeoutExpired
import sys
import time
from contextlib import contextmanager
from http.client import responses
from http.server import ThreadingHTTPServer
from ipaddress import IPv6Address
from threading import BoundedSemaphore, Event, Lock, Thread
from urllib.parse import urlsplit

from security_policy import ADDED, read_policy

# The table of the host decides the type of every other suffix. Ubuntu 22.04 has no entry for WebP and macOS none for glTF.
for _suffix, _type in ((".webp", "image/webp"), (".glb", "model/gltf-binary")):
    mimetypes.add_type(_type, _suffix)

PUBLISHER_MARK = re.compile(r"/workbench/assets/publishers/[a-z0-9-]+-[0-9a-f]{10}\.webp")
BROWSER_LICENSES = "/workbench/assets/third-party-licenses.md"


APP_ENTRIES = frozenset(("/", "/login", "/workbench", "/workbench/", "/workbench/index.html"))
LEGACY_PREVIEW_PATHS = frozenset((
    "/", "/index.html", "/status.json", "/calibration.json", "/rgb.jpg", "/depth.jpg",
    "/isaac-workcell.json", "/isaac-reference.jpg", "/isaac-render.jpg", "/isaac-real.jpg", "/isaac-hover.jpg",
    "/isaac-grasp-status.json", "/isaac-grasp-replay.mp4", "/mujoco.html", "/mujoco-status.json",
    "/mujoco-live.jpg", "/mujoco-replay.mp4", "/cam_high.jpg", "/cam_left_wrist.jpg", "/cam_right_wrist.jpg",
    "/preview.mp4",
))
# The robot models and the error-page stills are public so the sign-in page and a session-ended page can draw their scenes.
PUBLIC_BUILD_FILE = re.compile(r"/workbench/(?:index\.html|site\.js|assets/[\w.-]+\.(?:js|css|woff2|glb)|model/(?:roarm\.urdf|(?:base_link|gripper_link|link[1-5])\.stl)|errors/\w+\.webp)\Z")

VENDOR_MODEL = re.compile(r"/workbench/model/[\w.-]+\.(?:urdf|stl)\Z")
HANDBOOK_FILE = re.compile(r"/workbench/handbook/(?:en|zh-CN)/[a-z][a-z0-9-]*\.json\Z")
PRIVATE_REVALIDATE = "private, no-cache, must-revalidate"
# The types a browser may show in place. None of them can run a script on this origin.
INLINE_TYPES = frozenset((
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "image/avif", "video/mp4", "video/webm",
    "model/gltf-binary", "application/json", "text/plain",
))


def is_public_build_file(path):
    return path == BROWSER_LICENSES or PUBLIC_BUILD_FILE.fullmatch(path) is not None or PUBLISHER_MARK.fullmatch(path) is not None


def is_application_path(path):
    """Whether the release ships what this path answers: a page, a file the pages load, or the user guide."""
    return (path in APP_ENTRIES or path in LEGACY_PREVIEW_PATHS and path.endswith(".html")
            or path == "/docs" or path.startswith("/docs/") or is_public_build_file(path))


def _accepts_html(handler, explicit=False):
    destination = handler.headers.get("Sec-Fetch-Dest", "")
    if destination not in ("", "document", "iframe", "frame"):
        return False
    accept = handler.headers.get("Accept", "*/*")
    weights = {}
    for media_range in accept.lower().split(","):
        media, *params = media_range.strip().split(";")
        weight = 1.0
        for param in params:
            name, _, value = param.strip().partition("=")
            if name == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        weights[media.strip()] = weight if 0 <= weight <= 1 else 0.0
    if explicit and not destination and "text/html" not in weights and handler.headers.get("Sec-Fetch-Mode") != "navigate":
        return False

    def preference(exact, family):
        for specificity, media in ((2, exact), (1, family), (0, "*/*")):
            if media in weights:
                return weights[media], specificity
        return 0.0, 0

    html = preference("text/html", "text/*")
    return html[0] > 0 and html >= preference("application/json", "application/*")


def is_document_navigation(handler):
    """Distinguish an explicit browser navigation from a release probe or an ordinary fetch."""
    return _accepts_html(handler, explicit=True)


def wants_error_page(handler):
    """Only document requests get the application. API and asset clients always get JSON."""
    path = handler.path.partition("?")[0]
    if path == "/api" or path.startswith(("/api/", "/workbench/assets/", "/workbench/model/",
                                          "/workbench/errors/", "/workbench/handbook/", "/docs/assets/",
                                          "/docs/examples/")):
        return False
    mime, encoding = mimetypes.guess_type(path)
    return not encoding and mime in (None, "text/html", "application/xhtml+xml") and _accepts_html(handler)


def _error_document(handler, status, updating):
    # Reuse the sealed entry's absolute bundle links. Never interpolate request or exception text.
    head = b'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>DOZO</title>'
    root = getattr(handler.server, "launch_root", None)
    if root is not None:
        try:
            entry = (root / "workbench/index.html").read_bytes()
            prefix, end, _ = entry.partition(b"</head>")
            if end:
                head = prefix
        except OSError:
            pass
    title = "DOZO is updating" if updating else responses.get(status, "Request failed")
    marker = f'<meta name="dozo-http-status" content="{int(status)}">'
    if updating:
        marker += '<meta name="dozo-updating" content="true">'
    return head + (marker + '</head><body><div id="root"><main class="auth-wait">'
                   f'<strong>DOZO</strong><h1>{int(status)} · {title}</h1>'
                   '<a href="/workbench/">Open workbench</a></main></div></body></html>').encode()


def send_http_error(handler, status, message=None, *, updating=False, response_headers=()):
    """Keep the status and recovery UI at the requested URL, including for signed-out visitors."""
    # BaseHTTPRequestHandler may reject the request before setting its path or parsing headers.
    if not hasattr(handler, "headers"):
        handler.headers = handler.MessageClass()
    if not hasattr(handler, "path"):
        handler.path = ""
    status = int(status)
    if wants_error_page(handler):
        body = _error_document(handler, status, updating)
        content_type = "text/html; charset=utf-8"
        handler.workbench_error_document = True
    else:
        body = json.dumps({"error": message or responses.get(status, "Request failed")}).encode()
        content_type = "application/json"
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Vary", "Accept, Sec-Fetch-Dest")
    handler.send_header("Cache-Control", "private, no-store")
    for name, value in response_headers:
        handler.send_header(name, value)
    if status == 405 and content_type.startswith("text/html"):
        handler.send_header("Allow", "GET, HEAD")
    handler.end_headers()
    if handler.command != "HEAD":
        try:
            handler.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            handler.response_outcome = "disconnected"
    return False


class _HeaderReader(io.RawIOBase):
    """Read a connection against one deadline until ``deadline`` is cleared. Single bytes do not extend it."""

    def __init__(self, raw, connection, deadline):
        self.raw, self.connection, self.deadline = raw, connection, deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        if self.deadline is not None:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("The request did not arrive in time")
            self.connection.settimeout(remaining)
        return self.raw.readinto(buffer)

    def close(self):
        self.raw.close()
        super().close()


class BoundedHeaders:
    """Request handler part that ends a request whose line and headers do not arrive in ``http_header_timeout_s``.

    It tells the listener when a pending connection has finished its headers. Kept sockets count again
    between requests. The inactivity deadline of the listener applies to the body and
    the reply, except for a body that is read under ``anonymous_body``. On a server without these limits it does
    nothing.
    """

    def setup(self):
        super().setup()
        limit = getattr(self.server, "header_timeout", None)
        self._header_reader = None
        if limit is not None:
            self._listener = self.client_address.listener
            self._header_reader = _HeaderReader(self.rfile.detach(), self.connection, time.monotonic() + limit)
            self.rfile = io.BufferedReader(self._header_reader)

    def await_next_request(self):
        """Wait quietly between requests. Start a new total header deadline at the next byte."""
        if self._header_reader is None:
            return False
        try:
            self.connection.settimeout(self.server.read_timeout)
            if not self.rfile.peek(1):
                return False
        except OSError:
            return False
        # Applying a new listen address must also retire the old address's idle connections.
        if self._listener is not self.server.socket or self._listener.fileno() < 0:
            return False
        self._header_reader.deadline = time.monotonic() + self.server.header_timeout
        return True

    def parse_request(self):
        parsed = super().parse_request()
        if self._header_reader is not None:
            self._header_reader.deadline = None
            self.connection.settimeout(self.server.read_timeout)
            self.server.headers_received(self.client_address)
            # Only a complete request can be admitted. A partial request line on a reused
            # connection must not authorize a dispatch after a change of listening address.
            with self.server.listener_lock:
                if self._listener is not self.server.socket or self._listener.fileno() < 0:
                    self.close_connection = True
                    return False
        return parsed


class UnfinishedLimit(Exception):
    """One client address already has as many unfinished requests as ``http_max_pending_per_client`` allows."""

    def __init__(self):
        super().__init__("Too many unfinished requests from this address. Try again in a moment.")


@contextmanager
def anonymous_body(handler):
    """Read the body of a request that has shown neither a session nor a key.

    Its headers were free for anybody to send, so the body is bounded like them. It has to arrive within another
    ``http_header_timeout_s``, and until then the request counts toward ``http_max_pending_per_client``.
    Raises ``UnfinishedLimit`` when the address has no room left, and ``TimeoutError`` at the deadline.
    """
    reader = getattr(handler, "_header_reader", None)
    if reader is None:  # The server has no such limits.
        yield
        return
    server = handler.server
    server.await_body(handler.client_address)
    reader.deadline = time.monotonic() + server.header_timeout
    try:
        yield
    finally:
        reader.deadline = None
        handler.connection.settimeout(server.read_timeout)
        server.headers_received(handler.client_address)


class _AcceptedAddress(tuple):
    """The normal IPv4/IPv6 address tuple, with the socket that accepted it before TLS or worker setup."""

    def __new__(cls, address, listener):
        peer = super().__new__(cls, address)
        peer.listener = listener
        return peer


class WorkbenchHTTPServer(ThreadingHTTPServer):
    # Several tabs can reconnect camera feeds, geometry files and telemetry together.
    request_queue_size = 256

    def __init__(self, server_address, RequestHandlerClass, bind_and_activate=True):
        policy = read_policy()
        self.read_timeout = policy["http_read_timeout_s"]
        self.worker_slots = BoundedSemaphore(policy["http_max_connections"])
        self.header_timeout = policy.get("http_header_timeout_s", ADDED["http_header_timeout_s"])
        self.max_pending = policy.get("http_max_pending_per_client", ADDED["http_max_pending_per_client"])
        self._pending = set()
        self._pending_lock = Lock()
        self.listener_lock = Lock()
        self._pollers = []
        self._poll_lock = Lock()
        self._closing = Event()
        self.research_tls_context = None
        host = server_address[0]
        self.dual_stack = host == "*" and socket.has_dualstack_ipv6()
        if host == "*":
            host = "::" if self.dual_stack else "0.0.0.0"
            server_address = (host, server_address[1])
        if ":" in host:
            self.address_family = socket.AF_INET6
        super().__init__(server_address, RequestHandlerClass, bind_and_activate)

    def start_poller(self, name, poll, interval):
        """Keep polling across listener rebinds and stop on final server close."""
        def loop():
            while not self._closing.is_set():
                poll()
                if self._closing.wait(interval()):
                    break

        with self._poll_lock:
            if self._closing.is_set():
                return None
            thread = Thread(target=loop, daemon=True, name=name)
            thread.start()
            self._pollers.append(thread)
            return thread

    def server_close(self):
        with self._poll_lock:
            self._closing.set()
        super().server_close()
        for thread in self._pollers:
            thread.join()

    def server_bind(self):
        if self.address_family == socket.AF_INET6:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, int(not self.dual_stack))
        super().server_bind()

    def get_request(self):
        connection, client = super().get_request()
        connection.settimeout(self.read_timeout)
        if self.dual_stack:
            mapped = IPv6Address(client[0]).ipv4_mapped
            if mapped is not None:
                client = (str(mapped), client[1])
        # ListenerControl pauses the accept loop before replacing this socket.
        return connection, _AcceptedAddress(client, self.socket)

    def pending_requests(self, host):
        """Connections waiting for a request, unfinished headers or an anonymous body from ``host``."""
        with self._pending_lock:
            return sum(client[0] == host for client in self._pending)

    def headers_received(self, client_address):
        with self._pending_lock:
            self._pending.discard(client_address)

    def _reserve(self, client_address, *, idle=False):
        """Count one more unfinished request. False when its address already has as many as it may."""
        with self._pending_lock:
            limit = self.max_pending // 2 if idle else self.max_pending
            free = sum(client[0] == client_address[0] for client in self._pending) < limit
            if free:
                self._pending.add(client_address)
            return free

    def keep(self, client_address):
        """Reserve an idle slot, leaving at least half the address quota available to new arrivals."""
        return not self._closing.is_set() and self._reserve(client_address, idle=True)

    def await_body(self, client_address):
        """Count a request again while its body arrives."""
        if not self._reserve(client_address):
            raise UnfinishedLimit

    def process_request(self, request, client_address):
        refused = None
        if not self._reserve(client_address):
            refused = "Unfinished request limit reached by one client"
        elif not self.worker_slots.acquire(blocking=False):
            self.headers_received(client_address)
            refused = "Connection limit reached"
        if refused:
            logging.getLogger("dozo.http").warning(refused)
            try:
                if self.research_tls_context is None and not isinstance(request, ssl.SSLSocket):
                    request.setblocking(False)
                    request.send(b"HTTP/1.0 503 Service Unavailable\r\nRetry-After: 1\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.headers_received(client_address)
            self.worker_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            try:
                if self.research_tls_context is not None:
                    # Both protocols share this port. Only a completed TLS handshake can reach the app.
                    deadline = time.monotonic() + self.read_timeout
                    first = request.recv(1, socket.MSG_PEEK)
                    if first != b"\x16":  # Initial TLS handshake record (ClientHello).
                        if first.isalpha():
                            from http_upgrade import redirect_plain_http
                            redirect_plain_http(request, self.approved_tls_origins, deadline)
                        self.shutdown_request(request)
                        return
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.shutdown_request(request)
                        return
                    request.settimeout(remaining)
                    request = self.research_tls_context.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
                if isinstance(request, ssl.SSLSocket):
                    request.do_handshake()
                    request.settimeout(self.read_timeout)
            except OSError as exc:
                logging.getLogger("dozo.http").warning("Connection setup failed (%s)", type(exc).__name__)
                self.shutdown_request(request)
                return
            super().process_request_thread(request, client_address)
        finally:
            self.headers_received(client_address)
            self.worker_slots.release()


SYSTEM_FAILURES = (OSError, sqlite3.Error, TimeoutExpired)


def storage_fault(handler, sentence, status=503, *, exc=None):
    """Answer a fixed ``sentence`` for the current exception and log the exception.

    The message of a system error, or of a helper process that timed out, names paths of this host. Errors that
    the code raises itself have no errno, and their message is written for the operator.
    """
    exc = exc or sys.exc_info()[1]
    if not isinstance(exc, ConnectionError):  # The client left. Nothing on this host failed.
        logging.getLogger("dozo.http").exception("Storage access failed", exc_info=exc)
    return handler.json_reply(status, {"error": sentence})


def fault_reply(handler, exc, sentence, *, permission_status=403):
    """Separate operating-system faults from the domain errors deliberately written for an operator.

    A machine stops reporting on a rejected credential, so its authentication failure retains HTTP 401.
    A disk-level PermissionError must never signal that credential failure.
    """
    if isinstance(exc, sqlite3.OperationalError):
        logging.getLogger("dozo.http").exception("Database operation failed", exc_info=exc)
        return handler.json_reply(503, {"error": "The service is busy. Try again in a moment."},
                                  response_headers=(("Retry-After", "1"),))
    if isinstance(exc, (sqlite3.Error, TimeoutExpired)) or exc.errno is not None:
        return storage_fault(handler, sentence, exc=exc)
    if isinstance(exc, PermissionError):
        return handler.json_reply(permission_status, {"error": str(exc) or "Access is required."})
    if isinstance(exc, FileNotFoundError):
        return handler.json_reply(404, {"error": str(exc) or "Record not found."})
    return handler.json_reply(503, {"error": str(exc) or sentence})


def send_file(handler, path, mime=None, immutable=False, compressed=False, verified_stream=None, allow_ranges=False, etag=None, cache_control=None):
    """Send one file. A study run, an imported package or a simulator can have written it.

    Outside the shipped application and guide, only ``INLINE_TYPES`` open in the browser. Every other file is a
    download, and a type taken from its name alone becomes ``application/octet-stream``. The disposition names
    no file, so the name of the address or of the link's ``download`` attribute stays. Images, videos and
    loaders on a page ignore the disposition.
    """
    try:
        encoded = (
            compressed
            and "gzip" in handler.headers.get("Accept-Encoding", "")
            and path.with_suffix(path.suffix + ".gz").is_file()
        )
        stream = verified_stream if verified_stream is not None else (path.with_suffix(path.suffix + ".gz") if encoded else path).open("rb")
    except OSError:
        handler.send_error(404)
        return
    with stream:
        size = os.fstat(stream.fileno()).st_size
        start, end = 0, size - 1
        partial = False
        ranged = allow_ranges or path.suffix == ".mp4"
        if ranged and handler.headers.get("Range"):
            interval = re.fullmatch(r"bytes=(\d*)-(\d*)", handler.headers["Range"])
            if interval and any(interval.groups()):
                left, right = interval.groups()
                start = int(left) if left else max(0, size - int(right))
                end = min(int(right), size - 1) if left and right else size - 1
                partial = True
            if not partial or not 0 <= start <= end < size:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{size}")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
        handler.send_response(206 if partial else 200)
        if ranged:
            handler.send_header("Accept-Ranges", "bytes")
        if partial:
            handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if encoded:
            handler.send_header("Content-Encoding", "gzip")
        if compressed:
            handler.send_header("Vary", "Accept-Encoding")
        content_type = mime or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if (content_type.partition(";")[0] not in INLINE_TYPES
                and not is_application_path(urlsplit(getattr(handler, "path", "")).path)):
            content_type = mime or "application/octet-stream"
            handler.send_header("Content-Disposition", "attachment")
        handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(end - start + 1))
        if etag:
            handler.send_header("ETag", etag)
        handler.send_header(
            "Cache-Control",
            cache_control or ("private, max-age=31536000, immutable" if immutable else "no-store"),
        )
        handler.end_headers()
        if handler.command != "HEAD":
            if partial:
                stream.seek(start)
            copy_body(handler, stream, end - start + 1)


def copy_body(handler, stream, remaining):
    """A file may grow or shrink after stat. Never send later bytes or reuse a truncated response."""
    try:
        while remaining:
            block = stream.read(min(remaining, 65536))
            if not block:
                handler.close_connection = True
                handler.response_outcome = "failed"
                return
            handler.wfile.write(block)
            remaining -= len(block)
    except (BrokenPipeError, ConnectionResetError):
        handler.response_outcome = "disconnected"
        handler.close_connection = True


PUBLIC_GUIDE = re.compile(
    r"/docs/(?:index\.html|(?:en|zh-CN)/(?:[a-z][a-z0-9-]*\.html|search\.json)"
    r"|assets/[A-Za-z0-9_.-]+\.(?:css|js|mjs)|assets/fonts/[a-z0-9-]+\.woff2"
    r"|examples/world-transfer/(?:(?:scene|capture|metadata|sliding-tracks|contact-tracks|pendulum-tracks|charuco-settings|charuco-demo-settings)\.json|(?:rgb|depth|charuco-board)\.png|(?:provenance|pendulum-license)\.txt|charuco-demo\.avi))\Z"
)

def serve_public_guide(handler, url, directory):
    """Serve only the generated publishable guide. Private operator data stays behind the gateway."""
    if url == "/docs":
        handler.send_response(302)
        handler.send_header("Location", "/docs/")
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return
    url = "/docs/index.html" if url == "/docs/" else url
    if not PUBLIC_GUIDE.fullmatch(url):
        return handler.send_error(404)
    path = directory / url.removeprefix("/")
    return serve_revalidated_file(handler, path, "public, max-age=0, must-revalidate")


def serve_revalidated_file(handler, path, cache_control):
    """Recheck access on every visit. Unchanged shipped files need no response body."""
    try:
        stat = path.stat()
    except OSError:
        return handler.send_error(404)
    # An atomic release can replace the file while preserving its size and mtime.
    tag = f'W/"{stat.st_ino:x}-{stat.st_ctime_ns:x}-{stat.st_size:x}"'
    if handler.headers.get("If-None-Match") == tag:
        handler.send_response(304)
        handler.send_header("ETag", tag)
        handler.send_header("Cache-Control", cache_control)
        handler.send_header("Vary", "Accept-Encoding")
        handler.end_headers()
        return
    send_file(handler, path, compressed=True, etag=tag, cache_control=cache_control)


def serve_build(handler, url, directory):
    if url == "/workbench/site.js":
        from site_config import public_site
        role = "research" if getattr(handler.server, "launch_root", None) is not None else "workcell"
        profile = public_site(role)
        if role == "research":
            from dozo.core.research_components import flags, installed
            profile["research_components"] = flags(installed(handler.server.launch_root))
            from dozo.core.research_config import ConfigError, research_config
            # The research pages poll at these cadences before the workspace defaults answer, so the
            # first answer does not restart their reads. They are site settings; workspaces do not override them.
            try:
                profile["research_ui"] = research_config().public()["ui"]
            except ConfigError:
                pass
        profile["gateway"] = bool(getattr(handler.server, "gateway_role", None))
        body = ("window.dozoSite=" + json.dumps(profile, separators=(",", ":")) + ";").encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "text/javascript; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        if handler.command != "HEAD":
            handler.wfile.write(body)
    elif url in ("/workbench/", "/workbench/index.html"):
        send_file(handler, directory / "index.html")
    elif url.startswith("/workbench/handbook/"):
        if HANDBOOK_FILE.fullmatch(url):
            send_file(handler, directory / url.removeprefix("/workbench/"), "application/json; charset=utf-8", compressed=True)
        else:
            handler.send_error(404)
    elif url == BROWSER_LICENSES or VENDOR_MODEL.fullmatch(url):
        serve_revalidated_file(handler, directory / url.removeprefix("/workbench/"), PRIVATE_REVALIDATE)
    elif re.fullmatch(r"/workbench/errors/\w+\.webp", url):
        # Error-page stills: shown before sign-in and when WebGL or motion is unavailable.
        serve_revalidated_file(handler, directory / url.removeprefix("/workbench/"), PRIVATE_REVALIDATE)
    elif PUBLISHER_MARK.fullmatch(url) or re.fullmatch(r"/workbench/assets/[\w.-]+\.(?:js|css|woff2|glb)", url):
        send_file(
            handler,
            directory / url[len("/workbench/") :],
            immutable="/assets/" in url,
            compressed=True,
        )
    else:
        return False
    return True
