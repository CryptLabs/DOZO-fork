"""A busy workbench releases its request slots when ordinary reads finish."""

from contextlib import closing, suppress
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection, IncompleteRead
from http.server import BaseHTTPRequestHandler
import json
from pathlib import Path
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "web"), str(ROOT / "scripts"), str(Path(__file__).parent)]
import security_policy
import test_workcell_entry as fixture
from preview_server import RequestTrace
from workbench_http import UnfinishedLimit, WorkbenchHTTPServer


class ListenerTest(unittest.TestCase):
    def test_busy_response_and_recovery(self):
        entered = threading.Event()
        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/first":
                    entered.set()
                    release.wait(5)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        with patch(
            "workbench_http.read_policy", return_value={"http_read_timeout_s": 10, "http_max_connections": 1}
        ):
            server = WorkbenchHTTPServer(("127.0.0.1", 0), Handler)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        first = HTTPConnection(*server.server_address, timeout=5)

        def status():
            conn = HTTPConnection(*server.server_address, timeout=5)
            try:
                conn.request("GET", "/")
                return conn.getresponse().status
            finally:
                conn.close()

        try:
            first.request("GET", "/first")
            self.assertTrue(entered.wait(3))
            self.assertEqual(status(), 503)
            release.set()
            self.assertEqual(first.getresponse().status, 200)
            self.assertTrue(server.worker_slots.acquire(timeout=3))
            server.worker_slots.release()
            self.assertEqual(status(), 200)
        finally:
            release.set()
            first.close()
            server.shutdown()
            server.server_close()
            server_thread.join(3)


class PendingRequestTest(unittest.TestCase):
    """A client that never finishes its request headers cannot take the listener from everybody else."""

    def serve(self, **limits):
        entered, release = threading.Event(), threading.Event()

        class Handler(RequestTrace, BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/slow":
                    entered.set()
                    release.wait(10)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.do_GET()

        policy = {"http_read_timeout_s": 30, "http_max_connections": 8, "http_header_timeout_s": 1,
                  "http_max_pending_per_client": 3, **limits}
        with patch("workbench_http.read_policy", return_value=policy):
            server = WorkbenchHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(release.set)
        return server, entered

    def connect(self, server, data=b""):
        client = socket.create_connection(server.server_address, timeout=8)
        self.addCleanup(client.close)
        client.sendall(data)
        return client

    def test_dripped_headers_end_at_one_deadline(self):
        server, _ = self.serve()
        client = self.connect(server, b"GET / HTTP/1.0\r\nX: ")
        started = time.monotonic()
        closed = None
        while closed is None and time.monotonic() - started < 6:
            try:
                client.sendall(b"a")
                client.settimeout(.2)
                if client.recv(1) == b"":
                    closed = time.monotonic() - started
            except TimeoutError:
                pass
            except OSError:
                closed = time.monotonic() - started
        self.assertIsNotNone(closed, "Each byte restarted the deadline")
        self.assertLess(closed, 3)

    def test_unfinished_requests_of_one_client_leave_slots_for_others(self):
        server, _ = self.serve(http_header_timeout_s=30)
        held = [self.connect(server) for _ in range(3)]
        with closing(HTTPConnection(*server.server_address, timeout=5)) as conn:
            conn.request("GET", "/")
            self.assertEqual(conn.getresponse().status, 503)
        self.assertTrue(server.worker_slots.acquire(blocking=False))
        server.worker_slots.release()
        held.pop().close()
        deadline = time.monotonic() + 5
        status = None
        while status != 200 and time.monotonic() < deadline:
            with closing(HTTPConnection(*server.server_address, timeout=5)) as conn:
                conn.request("GET", "/")
                status = conn.getresponse().status
        self.assertEqual(status, 200)

    def test_complete_requests_of_one_address_are_not_capped(self):
        # Users behind one tunnel share an address. Only the listener limit applies once their headers arrived.
        server, _ = self.serve(http_max_connections=6, http_header_timeout_s=30)
        clients = [self.connect(server, b"GET /slow HTTP/1.0\r\n\r\n")]
        for _ in range(4):
            deadline = time.monotonic() + 5
            while server.pending_requests("127.0.0.1") and time.monotonic() < deadline:
                time.sleep(.01)
            clients.append(self.connect(server, b"GET /slow HTTP/1.0\r\n\r\n"))
        with closing(HTTPConnection(*server.server_address, timeout=5)) as conn:
            conn.request("GET", "/")
            self.assertEqual(conn.getresponse().status, 200)

    def test_the_header_deadline_does_not_cut_a_body_that_keeps_arriving(self):
        server, _ = self.serve()
        client = self.connect(server, b"POST / HTTP/1.0\r\nContent-Length: 6\r\n\r\n")
        for _ in range(6):
            time.sleep(.3)
            client.sendall(b"a")
        self.assertIn(b" 200 ", client.recv(200))

    def test_shipped_and_older_policies(self):
        shipped = json.loads(security_policy.CONFIG.read_text())
        added = {"http_header_timeout_s", "http_max_pending_per_client"}
        self.assertLessEqual(added, set(shipped))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "security.json"
            # An operator file saved before these settings existed keeps working with the shipped values.
            path.write_text(json.dumps({key: value for key, value in shipped.items() if key not in added}))
            self.assertEqual(security_policy.read_policy(path), shipped)
            for key in added:
                path.write_text(json.dumps({**shipped, key: 0}))
                with self.assertRaisesRegex(ValueError, key):
                    security_policy.read_policy(path)


class UnfinishedBodyTest(unittest.TestCase):
    """A body that needs no session falls under the same two limits as the headers in front of it."""

    call = fixture.WorkcellEntryTest.call
    scheme = "http"

    def setUp(self):
        fixture.WorkcellEntryTest.setUp(self)
        self.research.header_timeout, self.research.max_pending = 1, 3

    def connect(self, path, length, data=b"", **headers):
        """Send complete headers and ``data``, the start of a body of ``length`` bytes."""
        client = socket.create_connection(self.research.server_address, timeout=8)
        self.addCleanup(client.close)
        address = f"127.0.0.1:{self.research.server_port}"
        lines = {"Host": address, "Content-Type": "application/json", "Content-Length": length, **headers}
        head = f"POST {path} HTTP/1.0\r\n" + "".join(f"{name}: {value}\r\n" for name, value in lines.items()) + "\r\n"
        client.sendall(head.encode() + data)
        return client

    def sign_in(self, length=4000, data=b"{", **headers):
        return self.connect("/api/auth/login", length, data,
                            Origin=f"{self.scheme}://127.0.0.1:{self.research.server_port}", **headers)

    def wait_until_pending(self, count):
        deadline = time.monotonic() + 5
        while self.research.pending_requests("127.0.0.1") != count and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(self.research.pending_requests("127.0.0.1"), count)

    def drip(self, client, seconds):
        """Send a byte every 0.2 s and return how long the gateway kept the request open."""
        started = time.monotonic()
        while time.monotonic() - started < seconds:
            try:
                client.sendall(b" ")
                client.settimeout(.2)
                client.recv(1)
                break  # A reply or the end of the connection. Either one ends the request.
            except TimeoutError:
                pass
            except OSError:
                break
        return time.monotonic() - started

    def test_a_dripped_body_without_a_session_ends_at_one_deadline(self):
        for path in ("/api/auth/login", "/api/auth/logout", "/api/compute/agent/join", "/api/compute/agent/heartbeat"):
            with self.subTest(path=path):
                headers = {"Origin": f"{self.scheme}://127.0.0.1:{self.research.server_port}"} if "auth" in path else {}
                self.assertLess(self.drip(self.connect(path, 4000, b"{", **headers), 5), 3)
        self.wait_until_pending(0)

    def test_unfinished_bodies_of_one_client_leave_slots_for_others(self):
        self.research.header_timeout = 30
        held = [self.sign_in() for _ in range(3)]
        self.wait_until_pending(3)
        refused = self.sign_in()
        try:
            answer = refused.recv(200)
        except OSError:
            answer = b""
        self.assertIn(answer[:12], (b"HTTP/1.0 503", b""))
        held.pop().close()
        self.wait_until_pending(2)
        body = json.dumps({"user": "admin", "password": "temporary test password"}).encode()
        self.assertIn(b" 200 ", self.sign_in(len(body), body).recv(200))

    def test_a_body_can_take_the_last_place_after_the_listener_admitted_its_headers(self):
        self.research.header_timeout = 30
        admitted, await_body = threading.Event(), self.research.await_body

        def observed(client_address):
            await_body(client_address)
            admitted.set()

        with patch.object(self.research, "await_body", observed):
            waiting = self.connect("/api/auth/login", 4000, Origin=f"{self.scheme}://127.0.0.1:{self.research.server_port}")
            self.assertTrue(admitted.wait(5))
        self.assertEqual(self.research.pending_requests("127.0.0.1"), 1)
        self.research._pending.update({("127.0.0.1", 1), ("127.0.0.1", 2)})
        self.assertRaises(UnfinishedLimit, self.research.await_body, ("127.0.0.1", 3))
        self.research.await_body(("203.0.113.5", 3))
        waiting.close()

    def test_a_body_that_starts_while_the_listener_counts_does_not_exceed_the_limit(self):
        server, real = self.research, threading.Lock()

        class Interleaved:
            """Another request starts its body at the first moment at which the lock is free again."""
            started = False

            def __enter__(self):
                real.acquire()

            def __exit__(self, *_):
                real.release()
                if not self.started:
                    self.started = True
                    with suppress(UnfinishedLimit):
                        server.await_body(("127.0.0.1", 9))

        server._pending.update({("127.0.0.1", 1), ("127.0.0.1", 2)})
        with patch.object(server, "_pending_lock", Interleaved()), patch("socketserver.ThreadingMixIn.process_request"):
            server.process_request(Mock(), ("127.0.0.1", 3))
        self.assertEqual(server.pending_requests("127.0.0.1"), 3)

    def test_uploads_with_a_session_or_a_machine_key_keep_the_inactivity_rule(self):
        accounts = self.research.accounts
        accounts.manage("admin", {"action": "create_workspace", "id": "lab", "name": "Lab"})
        accounts.select_workspace(self.admin, "lab")
        client = self.connect("/api/access/files?name=notes.txt", 8, b"", **{
            "Origin": f"{self.scheme}://127.0.0.1:{self.research.server_port}", "Content-Type": "text/plain",
            "Cookie": "dozo_session=" + self.admin, "X-Workcell-Action": "resource"})
        from compute_api import registry
        compute = registry(self.research)
        key = compute.join(compute.create_join("admin", "Bench", compute.config["kinds"][0], {})["code"],
                           {"hostname": "bench"})["key"]
        body = b'{"sample": {}}  '
        machine = self.connect("/api/compute/agent/heartbeat", len(body), body[:8], Authorization="Bearer " + key)
        for index in range(8):
            time.sleep(.2)
            client.sendall(b"a")
            machine.sendall(body[8 + index:9 + index])
        for sender in (client, machine):
            self.assertRegex(sender.recv(200).decode(), r"\AHTTP/1.1 20[01] ")


class UnfinishedBodyTLSTest(UnfinishedBodyTest):
    scheme = "https"

    def setUp(self):
        super().setUp()
        from cryptography.hazmat.primitives.asymmetric import ec
        from provision_gateway_tls import issue, key_bytes, pem

        now, key = datetime.now(timezone.utc), ec.generate_private_key(ec.SECP256R1())
        authority = issue("Lab", key, now, now + timedelta(days=1), depth=0)
        host_key = ec.generate_private_key(ec.SECP256R1())
        certificate = issue("127.0.0.1", host_key, now, now + timedelta(days=1), authority, key, hosts=["127.0.0.1"])
        chain = self.root / "server.pem"
        chain.write_bytes(pem(certificate) + key_bytes(host_key))
        self.trust = ssl.create_default_context(cadata=pem(authority).decode())
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(chain)
        self.research.approved_tls_origins = {f"https://127.0.0.1:{self.research.server_port}"}
        self.research.research_tls_context = context

    def connect(self, path, length, data=b"", **headers):
        plain = socket.create_connection

        def connect(address, timeout):
            return self.trust.wrap_socket(plain(address, timeout=timeout), server_hostname="127.0.0.1")

        with patch.object(socket, "create_connection", connect):
            try:
                return super().connect(path, length, data, **headers)
            except OSError:  # The listener closes a refused TLS connection before the handshake.
                client = socket.socketpair()
                client[1].close()
                self.addCleanup(client[0].close)
                return client[0]


class AccountClientTest(unittest.TestCase):
    def test_default_admin_uses_only_a_named_operator_device(self):
        from session import trusted_operator_client

        network = {
            "research": {"host": "10.250.32.41"},
            "workcell": {"host": "10.250.32.52"},
            "operator_clients": ["10.250.32.87", "10.250.32.41", "10.250.32.52", "127.0.0.1"],
        }
        with patch("session.site", return_value={"network": network}):
            self.assertTrue(trusted_operator_client("10.250.32.87"))
            for address in ("10.250.32.86", "10.250.32.41", "10.250.32.52", "127.0.0.1"):
                self.assertFalse(trusted_operator_client(address))


class RequestHostTest(unittest.TestCase):
    def test_wildcard_listener_checks_the_accepted_socket_address_and_port(self):
        import os
        from types import SimpleNamespace
        from unittest.mock import Mock
        from access_gateway import valid_host
        from preview_server import Handler

        request = SimpleNamespace(
            headers={},
            connection=Mock(),
            client_address=("192.168.1.8", 51000),
            server=SimpleNamespace(
                server_address=("0.0.0.0", 8769),
                server_port=8769,
                operators={"192.168.1.8"},
                gateway_role="research",
                gateway_nodes={"research": {"host": "10.250.32.41", "port": 8769}},
            ),
        )
        request.resource_scope = SimpleNamespace(editor=True, admin=False)
        request.connection.getsockname.return_value = ("192.168.1.4", 8769)
        with patch.dict(os.environ, {"DOZO_RESEARCH_ORIGIN": "https://lab.example"}):
            for host, allowed in (
                ("192.168.1.4:8769", True),
                ("10.250.32.41:8769", True),
                ("lab.example", True),
                ("localhost:8973", True),
                ("127.0.0.1:8973", True),
                ("192.168.1.4:8768", False),
                ("192.168.1.8:8769", False),
                ("0.0.0.0:8769", False),
                ("other.example:8769", False),
            ):
                with self.subTest(host=host):
                    request.headers = {"Host": host, "Origin": "http://" + host, "X-Workcell-Action": "launch"}
                    self.assertEqual(valid_host(request, "research"), allowed)
                    self.assertEqual(Handler.operator_request(request, "launch"), allowed)

        request.server.server_address = ("::", 8769, 0, 0)
        for address, host, allowed in (
            ("::ffff:192.168.1.4", "192.168.1.4:8769", True),
            ("fd00::4", "[fd00::4]:8769", True),
            ("fd00::4", "[fd00::8]:8769", False),
            ("fd00::4", "[fd00::4]:8768", False),
            ("fd00::4", "[::]:8769", False),
            ("::1", "[::1]:8769", True),
        ):
            with self.subTest(address=address, host=host):
                request.connection.getsockname.return_value = (address, 8769, 0, 0)
                request.headers = {"Host": host, "Origin": "http://" + host, "X-Workcell-Action": "launch"}
                self.assertEqual(valid_host(request, "research"), allowed)
                self.assertEqual(Handler.operator_request(request, "launch"), allowed)

        host = "192.168.1.4:8769"
        request.connection.getsockname.return_value = ("192.168.1.4", 8769)
        request.headers = {"Host": host, "Origin": "http://other.example", "X-Workcell-Action": "launch"}
        self.assertFalse(Handler.operator_request(request, "launch"))
        request.headers["Origin"] = "http://" + host
        self.assertFalse(Handler.operator_request(request, "restore"))
        request.server.operators.clear()
        self.assertTrue(Handler.operator_request(request, "launch"))
        request.resource_scope.editor = False
        self.assertFalse(Handler.operator_request(request, "launch"))
        request.resource_scope = None
        self.assertFalse(Handler.operator_request(request, "launch"))


class ReusedConnectionTest(unittest.TestCase):
    """One gateway connection may carry requests from different accounts, or no account at all."""

    setUp = fixture.WorkcellEntryTest.setUp
    home = "/api/home/layout"

    def connect(self):
        client = HTTPConnection(*self.research.server_address, timeout=4)
        self.addCleanup(client.close)
        return client

    def read(self, client, path=None, *, method="GET", signed_in=True, **headers):
        if signed_in:
            headers["Cookie"] = "dozo_session=" + self.admin
        client.request(method, path or self.home, headers=headers)
        response = client.getresponse()
        body = response.read()
        return response, body

    def test_short_http_replies_do_not_wait_for_a_delayed_header_ack(self):
        original = fixture.Research.parse_request
        observed = []

        def parse(handler):
            observed.append(bool(handler.connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY)))
            return original(handler)

        with patch.object(fixture.Research, "parse_request", parse):
            client = self.connect()
            for _ in range(2):
                self.assertEqual(self.read(client)[0].status, 200)
        self.assertEqual(observed, [True, True])

    def test_identity_does_not_survive_on_a_kept_connection(self):
        client = self.connect()
        first, _ = self.read(client)
        self.assertEqual((first.status, first.version), (200, 11))
        port = client.sock.getsockname()[1]
        second, _ = self.read(client, signed_in=False)
        self.assertEqual(second.status, 401)
        self.assertEqual(client.sock.getsockname()[1], port)
        self.assertNotEqual(first.headers["X-Request-ID"], second.headers["X-Request-ID"])

    def test_request_attributes_are_cleared(self):
        client = self.connect()
        parse = fixture.Research.parse_request
        seen = []

        def observed(handler):
            seen.append(set(vars(handler)))
            handler.private_marker = True
            return parse(handler)

        with patch.object(fixture.Research, "parse_request", observed):
            self.assertEqual(self.read(client, "/api/scenes")[0].status, 200)
            self.assertIsNotNone(client.sock)
            self.assertEqual(self.read(client, method="HEAD")[0].status, 200)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[1], seen[0])
        self.assertFalse(seen[1] & {"actor", "resource_scope", "sends_video", "private_marker"})

    def test_only_bodyless_reads_with_unambiguous_framing_are_reused(self):
        for method, headers in (
            ("POST", {}), ("PUT", {}), ("GET", {"Content-Length": "2"}),
            ("HEAD", {"Transfer-Encoding": "chunked"}), ("GET", {"Connection": "keep-alive, close"}),
        ):
            with self.subTest(method=method, headers=headers):
                response, _ = self.read(self.connect(), method=method, **headers)
                self.assertEqual(response.headers["Connection"], "close")
        client = self.connect()
        client.putrequest("GET", self.home)
        client.putheader("Content-Length", "0")
        client.putheader("Content-Length", "1")
        client.endheaders()
        response = client.getresponse()
        self.assertEqual(response.headers["Connection"], "close")
        response.read()

    def test_continue_does_not_frame_the_final_response(self):
        client = self.connect()
        response, _ = self.read(client, method="POST", Expect="100-continue")
        self.assertEqual(response.headers["Connection"], "close")
        self.assertGreaterEqual(response.status, 400)

    def test_reply_without_length_closes(self):
        response, _ = self.read(self.connect(), "/api/isaac-grasp/events", method="HEAD")
        self.assertEqual(response.status, 200)
        self.assertIsNone(response.headers["Content-Length"])
        self.assertEqual(response.headers["Connection"], "close")

    def test_missing_length_is_safe_only_for_empty_statuses(self):
        def reply(handler):
            handler.send_response(int(handler.path[1:]))
            handler.end_headers()

        client = self.connect()
        with patch.object(fixture.Research, "do_GET", reply):
            for status in (204, 304, 200):
                response, body = self.read(client, "/" + str(status))
                self.assertEqual((response.status, body), (status, b""))
                self.assertEqual(response.headers["Connection"], "close" if status == 200 else None)

    def test_truncation_closes_before_another_response(self):
        directory = self.root / "workbench/assets"
        directory.mkdir(parents=True)
        path = directory / "live.js"
        path.write_bytes(b"initial")
        send_headers = fixture.Research.end_headers

        def truncate(handler):
            path.write_bytes(b"a")
            send_headers(handler)

        with patch.object(fixture.Research, "end_headers", truncate), self.assertRaises(IncompleteRead) as result:
            self.read(self.connect(), "/workbench/assets/live.js")
        self.assertEqual(result.exception.partial, b"a")

    def test_error_page_closes_the_connection(self):
        response, _ = self.read(self.connect(), "/workbench/assets/missing.js")
        self.assertEqual(response.status, 404)
        self.assertEqual(response.headers["Connection"], "close")

    def test_range_error_has_a_length(self):
        directory = self.root / "workbench/assets"
        directory.mkdir(parents=True)
        (directory / "small.js").write_bytes(b"test")
        from workbench_http import send_file

        def send(handler):
            send_file(handler, directory / "small.js", allow_ranges=True)

        with patch.object(fixture.Research, "do_GET", send):
            client = self.connect()
            response, _ = self.read(client, Range="bytes=10-20")
            self.assertEqual((response.status, response.headers["Content-Length"]), (416, "0"))
            self.assertIsNotNone(client.sock)
            self.assertEqual(self.read(client, Range="bytes=0-1")[1], b"te")

    def test_dripped_headers_of_a_second_request_end_at_one_deadline(self):
        self.research.header_timeout = 1
        client = self.connect()
        self.read(client)
        self.assertIsNotNone(client.sock)
        client.sock.sendall(b"GET / HTTP/1.1\r\nX: ")
        elapsed = UnfinishedBodyTest.drip(self, client.sock, 5)
        self.assertGreater(elapsed, .5)
        self.assertLess(elapsed, 3)

    def test_an_idle_kept_connection_ends_quietly(self):
        self.research.read_timeout = 1
        client = self.connect()
        with self.assertNoLogs("dozo.http", level="WARNING"):
            self.read(client)
            self.assertIsNotNone(client.sock)
            started = time.monotonic()
            self.assertEqual(client.sock.recv(32), b"")
            self.assertTrue(.5 < time.monotonic() - started < 3)

    def test_one_address_keeps_at_most_half_its_limit_idle(self):
        self.research.max_pending = 6
        for i in range(6):
            response, _ = self.read(self.connect())
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Connection"], None if i < 3 else "close")
        self.assertEqual(self.research.pending_requests("127.0.0.1"), 3)

    def test_a_growing_file_does_not_spill_into_the_next_reply(self):
        directory = self.root / "workbench/assets"
        directory.mkdir(parents=True)
        path = directory / "live.js"
        path.write_bytes(b"initial")
        send_headers = fixture.Research.end_headers

        def append(handler):
            with path.open("ab") as stream:
                stream.write(b"more")
            send_headers(handler)

        client = self.connect()
        with patch.object(fixture.Research, "end_headers", append):
            self.assertEqual(self.read(client, "/workbench/assets/live.js")[1], b"initial")
        self.assertIsNotNone(client.sock)
        self.assertEqual(self.read(client)[0].status, 200)
