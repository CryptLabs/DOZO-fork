"""The same gateway failure should reach a browser document and an API client with its real status."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO, StringIO
import logging
import sqlite3
from functools import partial
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import gzip
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "web"), str(ROOT)]
from preview_server import Handler, wait_for_release_acceptance
from dozo.core.service_logging import ServiceFormatter, http_log


class HTTPErrorResponses(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.build = root / "workbench"
        self.build.mkdir()
        (self.build / "index.html").write_text(
            '<!doctype html><html><head><script src="/workbench/assets/app.js"></script></head>'
            '<body><div id="root"></div></body></html>'
        )
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=tmp.name))
        self.server.launch_root = root
        self.server.gateway_role = "research"
        self.server.allow_unauthenticated_fixture = True
        self.server.handle_error = Mock()
        self.output = StringIO()
        stream = logging.StreamHandler(self.output)
        stream.setFormatter(ServiceFormatter("gateway"))
        self.addCleanup(http_log.setLevel, http_log.level)
        self.addCleanup(http_log.removeHandler, stream)
        http_log.addHandler(stream)
        http_log.setLevel(logging.INFO)
        self.addCleanup(self.server.server_close)
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, **headers):
        with closing(HTTPConnection(*self.server.server_address, timeout=3)) as conn:
            conn.request(method, path, headers=headers)
            with conn.getresponse() as response:
                return response.status, response.headers, response.read()

    def test_busy_database_answers_503(self):
        with patch("study_api.serve_studies", side_effect=sqlite3.OperationalError("database is locked")):
            status, headers, body = self.request("GET", "/api/studies/catalog")
        self.assertEqual((status, headers["Retry-After"]), (503, "1"))
        self.assertEqual(headers.get_content_type(), "application/json")
        self.assertIn("error", json.loads(body))
        self.assertNotIn(b"locked", body)

    def test_access_log_keeps_the_status_and_omits_search_terms(self):
        def read(i):
            status, headers, _ = self.request("GET", f"/docs/en/private-{i}.html?search=unpublished",
                                              **{"X-Request-ID": "untrusted", "Authorization": "Bearer private"})
            self.assertEqual(status, 404)
            return headers["X-Request-ID"]

        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(read, range(4)))
        self.server.shutdown()
        self.assertEqual(len(set(ids)), 4)
        lines = self.output.getvalue()
        self.assertNotRegex(lines, "unpublished|private|untrusted|Bearer")
        events = [json.loads(line) for line in lines.splitlines()]
        self.assertCountEqual([event["request_id"] for event in events], ids)
        for event in events:
            self.assertEqual((event["route"], event["status"], event["method"]), ("/docs", 404, "GET"))
            self.assertGreaterEqual(event["wait_ms"], 0)
            self.assertGreaterEqual(event["duration_ms"], event["handler_ms"])
            self.assertGreaterEqual(event["handler_ms"], 0)

    def test_only_the_shipped_pages_may_run_scripts(self):
        docs = self.server.launch_root / "workbench/docs/en"
        docs.mkdir(parents=True)
        (docs / "start.html").write_text("<!doctype html><title>Guide</title>")
        (self.server.launch_root / "workbench/assets").mkdir()
        (self.server.launch_root / "workbench/assets/reader.js").write_text("")
        (self.server.launch_root / "mujoco.html").write_text("<!doctype html><title>Viewer</title>")
        (self.server.launch_root / "status.json").write_text("{}")
        html = {"Accept": "text/html"}
        for path, status, media in (("/workbench/", 200, "text/html"), ("/docs/en/start.html", 200, "text/html"),
                                    ("/mujoco.html", 200, "text/html"), ("/missing", 404, "text/html"),
                                    ("/workbench/assets/reader.js", 200, "text/javascript"),
                                    ("/workbench/site.js", 200, "text/javascript")):
            with self.subTest(path=path):
                code, headers, _ = self.request("GET", path, **html)
                self.assertEqual((code, headers.get_content_type(), headers["Content-Disposition"]), (status, media, None))
                self.assertNotIn("sandbox", headers["Content-Security-Policy"])
        for path in ("/status.json", "/api/launch", "/api/unknown", "/api/studies/runs/none/files/page.html"):
            with self.subTest(path=path):
                policy = self.request("GET", path, **html)[1]["Content-Security-Policy"].split("; ")
                self.assertIn("sandbox", policy)
                self.assertIn("default-src 'none'", policy)
        # The replay of a run opens in its own tab. Its player needs the media, and still runs no script.
        (self.server.launch_root / "preview.mp4").write_bytes(b"video")
        _, headers, _ = self.request("GET", "/preview.mp4", **html)
        self.assertEqual(headers["Content-Type"], "video/mp4")
        policy = headers["Content-Security-Policy"].split("; ")
        self.assertEqual(policy[-2:], ["default-src 'none'", "media-src 'self'"])
        self.assertNotIn("sandbox", policy)

    def test_early_disconnect_and_timeout_are_distinct_from_success(self):
        def broken_reply(handler, path, actor):
            handler.wfile.write = Mock(side_effect=[None, BrokenPipeError()])
            handler.json_reply(200, {"ok": True})

        for failure in (broken_reply, TimeoutError("private timeout detail")):
            connection = Mock()
            connection.getsockname.return_value = self.server.server_address
            connection.makefile.return_value = BytesIO(b"GET /api/studies/catalog HTTP/1.0\r\nHost: localhost:8000\r\n\r\n")
            with patch("study_api.serve_studies", side_effect=failure):
                self.server.RequestHandlerClass(connection, ("127.0.0.1", 1), self.server)
        lines = self.output.getvalue()
        self.assertNotIn("private", lines)
        events = [json.loads(line) for line in lines.splitlines()]
        self.assertEqual([(e["status"], e["outcome"]) for e in events], [(200, "disconnected"), (None, "timeout")])

    def test_release_acceptance_uses_the_same_bounded_diagnostics(self):
        marker = self.server.launch_root / "var/dozo/releases/.https-acceptance"
        marker.parent.mkdir(parents=True)
        marker.write_text('"pending"')
        connection = Mock()
        connection.makefile.return_value = BytesIO(b"GET /docs/private?token=secret HTTP/1.0\r\n\r\n")

        def accept_once():
            marker.unlink()
            self.server.RequestHandlerClass(connection, ("127.0.0.1", 1), self.server)

        with patch.object(self.server, "handle_request", side_effect=accept_once):
            wait_for_release_acceptance(self.server, self.server.launch_root)
        event = json.loads(self.output.getvalue())
        self.assertEqual((event["route"], event["status"]), ("/docs", 503))
        self.assertNotRegex(self.output.getvalue(), "private|secret|127.0.0.1")
        self.assertIn(event["request_id"].encode(), connection.sendall.call_args_list[0].args[0])

    def test_telemetry_and_study_catalog_negotiate_gzip_on_large_responses(self):
        from telemetry_archive import TelemetryArchive
        self.server.telemetry = TelemetryArchive(self.server.launch_root, "research")
        data = {"samples": [{"time": i, "load": None} for i in range(500)]}
        with patch.object(self.server.telemetry, "snapshot", return_value=data), \
                patch("study_api.serve_studies", side_effect=lambda h, path, actor: h.json_reply(200, data)):
            for path in ("/api/sim/telemetry", "/api/studies/catalog"):
                status, headers, wire = self.request("GET", path, **{"Accept-Encoding": "gzip"})
                self.assertEqual((status, headers["Content-Encoding"], headers["Vary"]), (200, "gzip", "Accept-Encoding"))
                self.assertEqual(json.loads(gzip.decompress(wire)), data)
                status, raw, body = self.request("GET", path, **{"Accept-Encoding": "gzip;q=0"})
                self.assertIsNone(raw["Content-Encoding"])
                self.assertEqual(gzip.decompress(wire), body)
                self.assertLess(len(wire), len(body))
                if path.endswith("catalog"):
                    status, _, body = self.request("GET", path, **{"If-None-Match": headers["ETag"]})
                    self.assertEqual((status, body), (304, b""))
                else:
                    self.assertIn("no-store", headers["Cache-Control"])

    def test_missing_files_and_negotiated_document(self):
        path = "/docs/en/missing.html?private=unrelated"
        status, headers, body = self.request("GET", path, Accept="text/html")
        self.assertEqual(status, 404)
        self.assertEqual(headers.get_content_type(), "text/html")
        self.assertIn(b'<meta name="dozo-http-status" content="404">', body)
        self.assertIn(b'/workbench/assets/app.js', body)
        self.assertNotIn(b'unrelated', body)
        self.assertIn("no-store", headers["Cache-Control"])
        head_status, head_headers, head = self.request("HEAD", path, Accept="text/html")
        self.assertEqual((head_status, head_headers["Content-Length"], head), (404, str(len(body)), b""))
        for url, accept in (
                (path, "application/json,text/html;q=0.3"), (path, "text/html;q=0,*/*;q=0.8"),
                ("/workbench/assets/missing.js", "text/html"), ("/workbench/model/missing.stl", "text/html"),
                ("/api/unknown", "text/html")):
            with self.subTest(url=url, accept=accept):
                status, headers, body = self.request("GET", url, Accept=accept)
                self.assertEqual((status, headers.get_content_type()), (404, "application/json"))
                self.assertIn("error", json.loads(body))
        (self.build / "index.html").unlink()
        status, _, body = self.request("GET", path, Accept="text/html")
        self.assertEqual(status, 404)
        self.assertIn(b'<a href="/workbench/">Open workbench</a>', body)

    def test_unhandled_application_error_has_no_exception_detail(self):
        with patch("preview_server.access_gateway.allow", side_effect=RuntimeError("private database detail")):
            for path, mime in (("/docs/en/start.html", "text/html"), ("/api/test", "application/json")):
                with self.subTest(path=path):
                    status, headers, body = self.request("GET", path, Accept="text/html")
                    self.assertEqual((status, headers.get_content_type()), (500, mime))
                    self.assertNotIn(b"private database detail", body)
                    self.assertNotIn(b'dozo-updating', body)
        self.server.shutdown()
        self.server.handle_error.assert_not_called()
        lines = self.output.getvalue()
        self.assertNotIn("private database detail", lines)
        events = [json.loads(line) for line in lines.splitlines()]
        errors = [e for e in events if e.get("error_type") == "RuntimeError"]
        self.assertEqual(len(errors), 2)
        self.assertTrue(all(e["frames"] for e in errors))
        self.assertCountEqual([e["request_id"] for e in errors],
                              [e["request_id"] for e in events if e.get("status") == 500])


class SystemFailureTests(unittest.TestCase):
    sentence = "Records are unavailable. See the service log."
    busy = "The service is busy. Try again in a moment."

    def failure(self, exc):
        from workbench_http import fault_reply

        handler = Mock()
        handler.json_reply.side_effect = lambda status, data, **kw: (status, data, dict(kw.get("response_headers", ())))
        return fault_reply(handler, exc, self.sentence)

    def test_each_system_failure_has_one_status(self):
        from subprocess import TimeoutExpired
        cases = (
            (sqlite3.OperationalError("database is locked"), 503, self.busy),
            (sqlite3.DatabaseError("file is not a database"), 503, self.sentence),
            (PermissionError(13, "Permission denied", "/srv/site/var/files.json"), 503, self.sentence),
            (FileNotFoundError(2, "No such file", "/srv/site/var/files.json"), 503, self.sentence),
            (IsADirectoryError(21, "Is a directory", "/srv/site/var/files.json"), 503, self.sentence),
            (TimeoutExpired(["/srv/site/helper"], 30), 503, self.sentence),
            (PermissionError("Editor access is required."), 403, "Editor access is required."),
            (FileNotFoundError("Unknown scene."), 404, "Unknown scene."),
            (TimeoutError("The simulator did not answer."), 503, "The simulator did not answer."),
        )
        for exc, status, message in cases:
            with self.subTest(error=exc):
                with patch.object(http_log, "exception"):
                    code, reply, headers = self.failure(exc)
                self.assertEqual((code, reply), (status, {"error": message}))
                self.assertEqual(headers, {"Retry-After": "1"} if message == self.busy else {})

    def test_host_paths_stay_on_the_host(self):
        for err in (PermissionError, FileNotFoundError, IsADirectoryError):
            with self.subTest(error=err), self.assertLogs("dozo.http", "ERROR") as logs:
                _, reply, _ = self.failure(err(13, "Disk error", "/srv/site/file"))
                self.assertNotIn("/srv", str(reply))
            self.assertIn("/srv/site/file", "".join(logs.output))

    def test_busy_database_asks_for_a_retry(self):
        with self.assertLogs("dozo.http", "ERROR"):
            self.assertEqual(self.failure(sqlite3.OperationalError("locked"))[2], {"Retry-After": "1"})


class RequestBodyTests(unittest.TestCase):
    def read(self, raw, optional=False, **headers):
        from email.message import Message
        from json_request import request_body
        message = Message()
        message["Content-Type"] = "application/json; charset=utf-8"
        message["Content-Length"] = str(len(raw))
        for name, value in headers.items():
            message[name] = value
        return request_body(Mock(headers=message, rfile=BytesIO(raw)), 100, optional=optional)

    def test_rejects_duplicate_fields_at_every_depth(self):
        with self.assertRaisesRegex(ValueError, "Duplicate JSON field"):
            self.read(b'{"x":{"a":1,"a":2}}')

    def test_rejects_non_finite_numbers(self):
        for literal in (b"NaN", b"Infinity", b"-Infinity", b"1e999"):
            with self.subTest(literal=literal), self.assertRaisesRegex(ValueError, "finite"):
                self.read(b'{"x":' + literal + b'}')

    def test_only_optional_requests_may_be_empty(self):
        self.assertEqual(self.read(b"", optional=True), {})
        for payload in (b"", b"[]", b"null", b" ", b"{}" * 51):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.read(payload)

    def test_rejects_ambiguous_framing(self):
        for headers in ({"Content-Length":"2"}, {"Transfer-Encoding":"chunked"}):
            with self.subTest(headers=headers), self.assertRaises(ValueError):
                self.read(b"{}", **headers)
