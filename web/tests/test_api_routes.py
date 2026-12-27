"""Keep route boundaries, workspace policy, cache validators and the write registry in agreement."""
import inspect
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import api_routes as api
from write_routes import WRITES, match


class RouteTests(unittest.TestCase):
    def test_longest_prefix_wins(self):
        self.assertEqual(api.match("/api/scenes/runs/x").prefix, "/api/scenes/runs")
        self.assertIsNone(api.match("/api/scenesx"))
        self.assertFalse(api.has(api.match("/api/scenes"), "etag", "/api/scenesx"))
        self.assertEqual(len({r.prefix for r in api.ROUTES}), len(api.ROUTES))
        for path in ("/api/hardware/instances/unknown", "/api/admin/listener/unknown",
                     "/api/workcell/admission/unknown", "/api/admin/hardware/unknown"):
            self.assertIsNone(api.match(path))
        # Only the dedicated enrollment endpoints can run before a browser session check.
        self.assertFalse(api.match("/api/compute/agent").own_auth)
        self.assertFalse(api.match("/api/compute/agent.py/extra").own_auth)
        self.assertTrue(api.match("/api/compute/agent/join").own_auth)

    def test_dispatched_handlers_resolve(self):
        for route in api.ROUTES:
            with self.subTest(route=route.prefix):
                handler = api.handler(route)
                self.assertTrue(callable(handler))
                inspect.signature(handler).bind(None, route.prefix, None)

    def test_family_names(self):
        self.assertEqual(api.FAMILIES | {"tasks", "workcell-controls"}, set(
            "access admin arena auth calibrations compute data hardware home hub integrations isaac-grasp launch "
            "mujoco notifications ra research rsi runs scenes sim studies tasks training v1 workcell workcell-controls".split()))

    def test_logs_identify_families_without_record_ids(self):
        from preview_server import request_route

        for route in api.ROUTES:
            family = "/api/" + route.prefix.split("/")[2]
            with self.subTest(prefix=route.prefix):
                self.assertEqual(request_route(route.prefix + "/private-key?account=user"), family)
        self.assertEqual(request_route("/api/private-key"), "/api/other")

    def test_every_write_has_a_route(self):
        forwarded = set()
        for entry in WRITES:
            path = re.sub(r"\{[a-z]+\}", "sample", entry.split()[1])
            route = api.match(path)
            if route is None:
                forwarded.add(entry)
            else:
                self.assertFalse(route.own_auth, entry)
        self.assertEqual(forwarded, {"POST /api/table/refit", "POST /api/workcell-controls/{request}/prepare",
                                     "POST /api/workcell-controls/{request}/cancel"})
        for path in api.CREATE:
            self.assertIsNotNone(match("POST", path), path)

    def test_cache_and_compression_rules(self):
        compressed = {"/api/arena", "/api/studies/catalog", "/api/sim/telemetry", "/api/scenes/runs",
                      "/api/studies/runs", "/api/training/vla", "/api/training/jobs",
                      "/api/training/checkpoints", "/api/rsi/lines"}
        checks = set(compressed)
        for row in api.ROUTES:
            checks.update(row.prefix + suffix for suffix in ("", "/unknown", *row.etag, *row.gzip) if suffix != "*")
        for path in sorted(checks):
            with self.subTest(path=path):
                route = api.match(path)
                self.assertEqual(api.has(route, "gzip", path), path in compressed)
                cacheable = path.startswith(("/api/arena", "/api/data/", "/api/scenes", "/api/training/",
                                             "/api/runs", "/api/research/", "/api/hub/imports",
                                             "/api/integrations/adapters", "/api/studies/", "/api/rsi/")) or path in {
                    "/api/admin/directory", "/api/sim/catalog", "/api/access/resources", "/api/access/audit",
                    "/api/ra/sessions", "/api/hardware/library"}
                self.assertEqual(api.has(route, "etag", path), cacheable)
