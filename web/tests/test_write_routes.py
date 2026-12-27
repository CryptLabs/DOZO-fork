"""Every write route rechecks the role of its author where it stores the change.

``WRITES`` lists the routes the gateway serves. Each one is sent here through the real gateway, and the role goes
away while the body is still arriving. The write must be refused and leave no trace in the installation. The same
request must then work once the role is back, so that a refusal for another reason cannot pass as this one.
"""
from base64 import b64encode
from contextlib import contextmanager
import fcntl
import hashlib
import io
import importlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "web"), str(ROOT / "tests"), str(Path(__file__).parent)]
import fixture_study_coin_flip as coin
import test_adapter_registry as adapter_fixture
import test_physical_episode_delivery as delivery_fixture
import test_workcell_entry as fixture
import test_world_study_api as study_fixture
import test_write_authority as authority_fixture
import write_routes
from dozo.core.records import write_json
from dozo.core.research_config import research_config
from dozo.data.integrity import digest_json
from dozo.robot_learning.evaluation import study_registry, study_runs
from dozo.scenes import SceneStore
from dozo.scenes.worlds import WorldStore
from dozo.training import vla_runs
from preview_server import Handler
from resource_catalog import ResourceCatalog

WORLDS = "/api/scenes/worlds"
EXAMPLES = ROOT / "workbench/handbook/examples/world-transfer"
# The test that covers each route. A test must send every route that this table assigns to it.
COVERED = {
    "test_scenes": (
        "POST /api/scenes", "POST /api/scenes/files/{scene}", "POST /api/scenes/templates", "POST /api/scenes/runs",
        "POST /api/scenes/runs/{run}/cancel",
        "POST /api/scenes/reconstructions"),
    "test_scene_assets_need_an_administrator": (
        "POST /api/scenes/assets/download", "POST /api/scenes/assets/register", "POST /api/scenes/assets/{asset}/install"),
    "test_simulation_launch": ("POST /api/launch", "POST /api/runs/{run}/cancel"),
    "test_world_families_and_evidence": (
        "POST /api/scenes/worlds", "POST /api/scenes/worlds/pendulum-fit", "POST /api/scenes/worlds/physics-fit",
        "POST /api/scenes/worlds/{family}/measured-reference", "POST /api/scenes/worlds/{family}/materialize",
        "POST /api/scenes/worlds/{family}/matrix", "POST /api/scenes/worlds/{family}/evaluation",
        "POST /api/scenes/worlds/{family}/position-check", "POST /api/scenes/worlds/{family}/station-protocol",
        "POST /api/scenes/worlds/{family}/handover"),
    "test_physical_trials": (
        "POST /api/scenes/worlds/{family}/trial-plan", "POST /api/scenes/worlds/{family}/physical-trial",
        "POST /api/scenes/worlds/{family}/physical-assessment", "POST /api/scenes/worlds/{family}/trials/{trial}/frame",
        "POST /api/scenes/worlds/{family}/trials/{trial}/finalize",
        "POST /api/scenes/worlds/{family}/trials/{trial}/release",
        "POST /api/scenes/worlds/{family}/trials/{trial}/revision"),
    "test_world_studies": (
        "POST /api/scenes/worlds/studies/jobs", "POST /api/scenes/worlds/studies/jobs/{campaign}/cancel"),
    "test_data_and_training": (
        "POST /api/data/versions", "PUT /api/data/versions/{version}/annotations/{run}",
        "PUT /api/data/versions/{version}/augmentation", "POST /api/training/jobs",
        "POST /api/training/jobs/{job}/cancel", "POST /api/training/jobs/{job}/retry",
        "PUT /api/research/workspace-defaults"),
    "test_foundation_runs": (
        "POST /api/training/vla/runs", "POST /api/training/vla/runs/{run}/cancel", "PUT /api/training/checkpoints/{run}"),
    "test_site_settings_need_an_administrator": (
        "PUT /api/research/config", "PUT /api/research/node-reclamation", "POST /api/admin/listener",
        "POST /api/admin/listener/apply", "POST /api/compute/settings", "POST /api/compute/machines",
        "POST /api/admin/hardware", "POST /api/workcell/admission", "POST /api/hardware/library"),
    "test_hardware_packages_stay_unlisted": ("POST /api/hardware/library/packages",),
    "test_studies": (
        "POST /api/studies/runs", "POST /api/studies/sweeps", "POST /api/studies/registry",
        "POST /api/studies/runs/{run}/notes", "POST /api/studies/sweeps/{sweep}/pause",
        "POST /api/studies/sweeps/{sweep}/resume", "POST /api/studies/sweeps/{sweep}/cancel",
        "POST /api/studies/sweeps/{sweep}/stop"),
    "test_arena_sources": ("POST /api/arena/pull", "POST /api/arena/stop", "POST /api/arena/review"),
    "test_arena_workspace": (
        "POST /api/arena/preferences", "POST /api/arena/imports/preview", "POST /api/arena/imports/save",
        "POST /api/arena/imports/refresh", "POST /api/arena/imports/remove", "POST /api/arena/imports/jobs",
        "POST /api/arena/imports/jobs/upload", "POST /api/arena/imports/jobs/table",
        "POST /api/arena/imports/papers/save", "POST /api/arena/imports/credentials/issue",
        "POST /api/arena/imports/credentials/revoke", "POST /api/arena/imports/submissions/review"),
    "test_assistant": (
        "POST /api/ra/settings", "POST /api/ra/plan-access", "POST /api/ra/keys", "POST /api/ra/models/refresh",
        "POST /api/ra/sessions", "POST /api/ra/sessions/{session}/turns", "POST /api/ra/sessions/{session}/stop",
        "POST /api/ra/sessions/{session}/approvals", "POST /api/ra/sessions/{session}/rename",
        "POST /api/ra/sessions/{session}/delete", "POST /api/ra/sessions/{session}/fork"),
    "test_adapters_imports_and_files": (
        "POST /api/integrations/adapters", "POST /api/integrations/adapters/wheels",
        "POST /api/integrations/adapters/wheels/{digest}/delete",
        "POST /api/integrations/adapters/{adapter}/{version}/archive",
        "POST /api/integrations/adapters/{adapter}/{version}/restore",
        "POST /api/integrations/adapters/{adapter}/{version}/delete", "POST /api/hub/imports",
        "POST /api/hub/imports/{import}/cancel", "POST /api/hub/imports/{import}/delete", "POST /api/access/files",
        "POST /api/access/resources"),
    "test_workcell_records": ("POST /api/hardware/observations/{device}", "POST /api/calibrations"),
}
# Routes whose own suite already takes the role away in the middle of the work.
ELSEWHERE = {
    "POST /api/training/foundation/datasets":
        "test_hub_imports.HubImportTest.test_revoked_editor_cannot_publish_a_validated_binding",
    "POST /api/calibrations/{calibration}/capture":
        "test_calibration_workflow.CalibrationWorkflowTest.test_downgrade_during_capture_discards_staged_frames",
    "POST /api/calibrations/{calibration}/mark":
        "test_calibration_workflow.CalibrationWorkflowTest.test_record_verify_resume_accept_and_export",
    "POST /api/calibrations/{calibration}/accept":
        "test_calibration_workflow.CalibrationWorkflowTest.test_record_verify_resume_accept_and_export",
    "POST /api/studies/runs/{run}/cancel":
        "test_write_authority.WriteAuthorityTests.test_study_notes_registry_runs_and_sweeps",
    **{"POST /api/rsi/lines" + route: "test_rsi_api.RsiApiTests.test_access_is_checked_again_after_reading_a_request_or_revision"
       for route in ("", *("/{line}/" + action for action in
                           ("pause", "resume", "cancel", "approve", "decline", "retry", "rollback")))},
}
NO_RECHECK = {
    **{route: "takes no body, so nothing arrives after the role check" for route in (
        "POST /api/runs/{run}/trash", "POST /api/runs/{run}/restore", "POST /api/table/refit",
        "POST /api/workcell-controls/{request}/prepare", "POST /api/workcell-controls/{request}/cancel")},
    **{route: "changes only the account's own record, which needs no role" for route in (
        "POST /api/notifications/read", "POST /api/notifications/dismiss", "POST /api/notifications/preferences",
        "POST /api/home/layout")},
    "POST /api/integrations/adapters/{adapter}/{version}/predict": "stores nothing",
}
# Rows that a refused request, or the change of the role itself, may add: access, audit and measured state.
VOLATILE = {"sessions", "audit", "attempts", "user_grants", "accounts", "samples", "transitions", "sqlite_sequence"}
# Files that a store prepares before its record: bytes stored by their digest and marks of a first use.
PREPARED = ("var/dozo/config/research/", "var/dozo/datasets/objects/", "var/dozo/studies/live-runs-v1/initialized")


class Body:
    """The body of a request. ``started`` runs when a handler first reads it, after every check of the headers."""

    def __init__(self, raw, started):
        self._raw, self._started = raw, started

    def read(self, *args):
        started, self._started = self._started, None
        if started:
            started()
        return self._raw.read(*args)

    def __getattr__(self, name):
        return getattr(self._raw, name)


class WriteRouteTests(unittest.TestCase):
    call = fixture.WorkcellEntryTest.call

    def setUp(self):
        fixture.WorkcellEntryTest.setUp(self)
        self.accounts = self.research.accounts
        self.catalog = ResourceCatalog(self.root, self.accounts)
        self.workspace, self.sent, self.arriving = "alpha", set(), None
        for name in ("alpha", "workcell"):
            self.manage(action="create_workspace", id=name, name=name)
        for user in ("member", "reader", "chief"):
            self.manage(action="create_account", user=user, password="temporary test password")
        self.tokens = {user: self.accounts.sign_in(user, "temporary test password")["token"]
                       for user in ("member", "reader", "chief")}
        self.select("alpha")
        (self.root / "logs").mkdir(exist_ok=True)
        parse = Handler.parse_request

        def parse_request(handler):
            accepted = parse(handler)
            if accepted and handler.command in ("POST", "PUT") and self.arriving:
                handler.rfile = Body(handler.rfile, self.arriving)
            return accepted

        self.enterContext(patch.object(Handler, "parse_request", parse_request))

    def tearDown(self):
        if self._testMethodName in COVERED:
            self.assertEqual(self.sent, set(COVERED[self._testMethodName]))

    def manage(self, **body):
        return self.accounts.manage("admin", body)

    def grant(self, user, role):
        self.manage(action="grant_workspace", id=self.workspace, subject_type="user", subject=user, role=role)

    def demote(self, admin):
        with self.accounts.transaction() as db:
            db.execute("UPDATE accounts SET admin=? WHERE user='chief'", (admin,))

    def select(self, workspace):
        """Everyone works in ``workspace``: an editor, a viewer and an administrator who is also an editor there."""
        self.workspace = workspace
        for user, role in (("member", "editor"), ("reader", "viewer"), ("chief", "editor")):
            self.grant(user, role)
            self.accounts.select_workspace(self.tokens[user], workspace)
        self.demote(1)

    def snapshot(self):
        """Every stored record of the installation: file digests and database rows."""
        state = {}
        for path in sorted(self.root.rglob("*")):
            name = str(path.relative_to(self.root))
            if not path.is_file() or name.endswith((".lock", "-wal", "-shm", "-journal")) or "/.locks/" in name:
                continue
            with path.open("rb") as stream:
                if stream.read(16) != b"SQLite format 3\0":
                    raw = path.read_bytes()
                    if not raw and name.endswith(".sqlite3"):
                        continue  # A background thread has just created its database, which holds no record yet.
                    if raw != b"{}" and not name.startswith(PREPARED):
                        state[name] = hashlib.sha256(raw).hexdigest()
                    continue
            with sqlite3.connect(path, timeout=10) as db:
                for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                    if table not in VOLATILE:
                        state[name, table] = sorted(map(repr, db.execute(f'SELECT * FROM "{table}"').fetchall()))
            db.close()
        return {key: rows for key, rows in state.items() if rows}

    def send(self, user, method, path, body, action, headers):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        from http.client import HTTPConnection
        connection = HTTPConnection(*self.research.server_address, timeout=30)
        try:
            connection.request(method, path, raw, {
                "Origin": f"http://127.0.0.1:{self.research.server_port}", "Content-Type": "application/json",
                "Cookie": "dozo_session=" + self.tokens[user], "X-Workcell-Action": action,
                "X-Dozo-Workspace": self.workspace, **headers})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def write(self, path, body, action, *, needs="editor", method="POST", changes=True, state=None, **headers):
        """Send one write that loses ``needs`` while its body arrives, then send it with the role in place."""
        route = write_routes.match(method, path.partition("?")[0])
        self.assertIn(route, COVERED[self._testMethodName])
        self.sent.add(route)
        user = {"editor": "member", "member": "reader", "admin": "chief"}[needs]
        losses = {"editor": (None, "viewer"), "member": (None,), "admin": ("no administrator",)}[needs]
        state = state or self.snapshot
        before = state()
        for loss in losses:
            with self.subTest(route=route, body=str(body)[:60], needs=needs, becomes=loss):
                arrived = []

                def lose():
                    self.demote(0) if needs == "admin" else self.grant(user, loss)
                    arrived.append(True)

                self.arriving = lose
                try:
                    status, reply = self.send(user, method, path, body, action, headers)
                finally:
                    self.arriving = None
                    self.demote(1) if needs == "admin" else self.grant(user, "editor" if needs == "editor" else "viewer")
                self.assertTrue(arrived, "the handler did not read the body")
                if status != 409 or "workspace changed" not in reply["error"]:
                    self.assertIn(status, (403, 404), reply)
                self.assertEqual(state(), before)
        status, reply = self.send(user, method, path, body, action, headers)
        self.assertIn(status, (200, 201, 202), (route, reply))
        if changes:
            self.assertNotEqual(state(), before, route)
        return reply

    # The list itself

    def test_every_write_route_is_accounted_for(self):
        known = [route for routes in COVERED.values() for route in routes] + [*ELSEWHERE, *NO_RECHECK]
        self.assertCountEqual(known, write_routes.WRITES)
        for where in ELSEWHERE.values():
            module, case, name = where.split(".")
            self.assertTrue(callable(getattr(getattr(importlib.import_module(module), case), name, None)), where)
        for name in COVERED:
            self.assertTrue(callable(getattr(self, name, None)), name)

    def test_the_gateway_refuses_a_write_that_is_not_listed(self):
        for method, path, expected in (("POST", "/api/scenes/runs/late", 404), ("POST", "/api/studies/late", 404),
                                       ("PUT", "/api/ra/keys", 405), ("POST", "/api/hub/imports/late/again", 404)):
            with self.subTest(path=path):
                status, reply = self.send("chief", method, path, {}, "", {})
                self.assertEqual((status, set(reply)), (expected, {"error"}))
        # A new route of a handler stays unreachable until it is listed, and the test above then asks for its case.
        listed = tuple(route for route in write_routes.WRITES if route != "POST /api/ra/sessions")
        patterns = {route: write_routes._PATTERNS[route] for route in listed}
        with patch.object(write_routes, "_PATTERNS", patterns):
            self.assertEqual(self.send("chief", "POST", "/api/ra/sessions", {"title": "x"}, "assistant", {})[0], 404)

    # Scenes and world transfer

    @property
    def scene_headers(self):
        return {"X-Dozo-Config": SceneStore(self.root).catalog(True)["revision"]}

    def new_scene(self, name="Bench", objects=()):
        record, file = SceneStore(self.root).library.save(
            {"name": name, "objects": list(objects)}, workspace=self.workspace,
            on_create=lambda key: self.catalog.record("scene", key, self.workspace, "member"))
        return record, file

    def test_scenes(self):
        record, file = self.new_scene()
        draft = {"name": "Second", "objects": []}
        self.write("/api/scenes", draft, "scene", **self.scene_headers)
        edit = {"name": "Bench", "objects": [{"id": "arm", "asset_id": "roarm-m3", "position_m": [0, 0, 0],
                                              "rotation_deg": [0, 0, 0], "scale": [1, 1, 1]}]}
        self.write("/api/scenes", {**edit, "base_scene": record["id"], "file_version": file["version"]}, "scene",
                   **self.scene_headers)
        file = SceneStore(self.root).library.file(file["id"])
        self.write("/api/scenes/files/" + file["id"], {"action": "trash", "version": file["version"]}, "scene",
                   **self.scene_headers)
        from simulation_catalog import get_catalog
        from simulation_profile import configured_catalog
        self.enterContext(configured_catalog())
        example = dict(preset="mujoco", task="yellow_cube_grasp", method="open-jaw", model=None, seed=27)
        self.write("/api/scenes/templates", {"name": "Control", "expected": None, "example": example,
                                             "catalog_revision": get_catalog()["revision"]}, "scene", **self.scene_headers)

        def launch(root, body, gpu_status, *, on_create, **options):
            identity = "scene-run-" + "4" * 32
            on_create(identity)
            folder = root / "var/dozo/scenes/runs" / identity
            folder.mkdir(parents=True)
            write_json(folder / "job.json", dict(id=identity, state="running", mode="preview", engine="mujoco"))
            return {"id": identity}

        with patch("dozo.scenes.runtime.launch", launch):
            run = self.write("/api/scenes/runs", {"scene_id": record["id"], "engine": "mujoco", "mode": "preview"},
                             "scene", **self.scene_headers)
        with (self.root / "var/dozo/scenes/runs" / run["id"] / "owner.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.write("/api/scenes/runs/" + run["id"] + "/cancel", {}, "scene", **self.scene_headers)
        # The source bytes of a reconstruction are stored by their digest before the scene that lists them.
        listed = lambda: [SceneStore(self.root).library.list(), self.catalog.entries("alpha", "scene")]
        self.write("/api/scenes/reconstructions", {"example": True}, "scene", state=listed, **self.scene_headers)

    def test_scene_assets_need_an_administrator(self):
        source = dict(id="lab-mug", label="Lab mug", repository="lab/mugs", revision="a" * 40, package="mug",
                      entrypoint="mug.usd", license="cc-by-4.0", size_m=[.1, .1, .1])
        register = {key: value for key, value in source.items()}
        self.write("/api/scenes/assets/register", register, "scene", needs="admin", **self.scene_headers)

        def fetch(source, name, upstream, package, timeout):
            path = package / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"#usda")
            return dict(path=name, size=5, sha256=hashlib.sha256(b"#usda").hexdigest())

        def inspect(command, **options):
            Path(command[4]).write_text("o mug")
            Path(command[5]).write_text('{"size_m": [0.1, 0.1, 0.1]}')
            return subprocess.CompletedProcess(command, 0)

        interpreter = self.root / "python"
        interpreter.touch()
        self.enterContext(patch("dozo.scenes.assets.tree", return_value={"mug.usd": {}}))
        self.enterContext(patch("dozo.scenes.assets.fetch_blob", fetch))
        self.enterContext(patch("dozo.scenes.assets.reuse_source_blob", return_value=None))
        self.enterContext(patch("dozo.scenes.assets.subprocess.run", inspect))
        self.enterContext(patch.object(SceneStore, "inspector_python", interpreter))
        self.write("/api/scenes/assets/lab-mug/install", {}, "scene", needs="admin", **self.scene_headers)
        other = {**source, "id": "lab-bowl", "label": "Lab bowl", "package": "bowl"}
        with patch("dozo.scenes.discovery.library_preview", return_value=dict(installable=True, asset_id=None, source=other)):
            self.write("/api/scenes/assets/download", {"repository": "lab/mugs", "revision": "a" * 40, "package": "bowl"},
                       "scene", needs="admin", **self.scene_headers)

    def test_simulation_launch(self):
        from simulation_catalog import get_catalog
        from simulation_profile import configured_catalog
        self.enterContext(configured_catalog())
        with patch.object(Handler, "gpu_status", return_value={"ready": True}), patch("launch_api.subprocess.Popen"):
            run = self.write("/api/launch", {"preset": "mujoco"}, "launch",
                             **{"X-Dozo-Sim-Config": get_catalog()["revision"]})
        with (self.root / "logs/web-simulation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.write("/api/runs/" + run["id"] + "/cancel", {}, "cancel")

    def worlds(self):
        """The scene, capture and stored evidence of the delivery fixture, in the workspace of the station."""
        self.select("workcell")
        self.enterContext(patch.object(study_fixture.jobs.gpu_devices, "inventory", return_value=[]))
        self.base = WORLDS
        record, _ = self.new_scene("Desk", [
            {"id": oid, "asset_id": aid, "position_m": xyz, "rotation_deg": [0, 0, 0], "scale": [1, 1, 1]}
            for oid, aid, xyz in (("arm", "roarm-m3", [0, 0, 0]), ("yellow", "cube", [0.26, 0, 0]))])
        self.scene = record["id"]
        image = io.BytesIO()
        delivery_fixture.api_fixture.Image.new("RGB", (4, 4)).save(image, format="PNG")
        self.body = {"scene_id": self.scene, "name": "Measured test", "robot_id": "arm", "target_id": "yellow",
                     "support_id": "@ground", "task_id": "roarm.grasp-yellow-cube-hold.v1",
                     "capture": {"device_id": "workcell-d455", "origin": "simulated", "captured_at": "2026-11-26T10:00:00Z",
                                 "intrinsics": [[4, 0, 2], [0, 4, 2], [0, 0, 1]],
                                 "rgb_png": b64encode(image.getvalue()).decode()}}
        return delivery_fixture.PhysicalDeliveryTest.prepared(self)

    def world(self, path, body, **options):
        return self.write(path if path.startswith("/api") else f"{self.path}/{path}", body, "scene",
                          **options, **self.scene_headers)

    def test_world_families_and_evidence(self):
        store, prepared, _, package = self.worlds()
        receipts = {event["event"]: event["receipt"] for event in prepared["events"]}
        for name in ("pendulum", "sliding"):
            route = "pendulum-fit" if name == "pendulum" else "physics-fit"
            self.world(f"{WORLDS}/{route}", json.loads((EXAMPLES / f"{name}-tracks.json").read_bytes()))
        family = self.world(WORLDS, {**self.body, "name": "Late family"})
        self.path = f"{WORLDS}/{family['id']}"
        self.world("materialize", {"world_id": "variant-001", "revision": family["revision"]})

        family = store.create(SceneStore(self.root).get(self.scene), {
            **self.body, "name": "Second", "capture": {
                **self.body["capture"], "origin": "measured", "device_id": package["station_protocol"]["camera_id"],
                "camera_serial": package["station_protocol"]["camera_serial"],
                "robot_device_id": package["station_protocol"]["device_id"],
                "calibration_id": package["station_protocol"]["calibration_id"],
                "base_from_color": package["driver_base_from_color"]}})
        self.assertEqual(family["capture_digest"], package["capture_digest"])
        self.path = f"{WORLDS}/{family['id']}"
        score = receipts["evaluation"]
        model = {"id": score["checkpoint_id"], "task_id": family["task_id"]}
        vla_runs.run_path(self.root, score["checkpoint_id"]).mkdir(parents=True)
        self.enterContext(patch("world_transfer_api.pin", return_value=model))
        self.enterContext(patch("world_transfer_api.hardware_pair", return_value=(
            {"id": package["device_id"]}, {"id": "rgbd", "model_id": "realsense-d455"})))
        self.enterContext(patch("dozo.scenes.evaluation_matrix.reject_archived_attempts"))
        self.enterContext(patch("dozo.scenes.evaluation_matrix.require_station_horizon"))
        self.enterContext(patch("dozo.scenes.sealed_evaluation.validate"))
        family = self.world("matrix", {
            "revision": family["revision"], "worlds": ["reference"], "engines": ["mujoco", "isaac"], "reset_seeds": [10, 11],
            "checkpoints": [{"checkpoint_id": score["checkpoint_id"], "checkpoint_digest": "9" * 64}], "station_budget": True})
        chosen = {"world_id": "reference", "run_id": score["run_id"]}
        evaluated = {"id": "evaluated scene"}
        with patch("world_transfer_api._native_evaluation", return_value=(score, {"scene": evaluated}, None)):
            family = self.world("evaluation", {**chosen, "revision": family["revision"]})
            with patch("dozo.scenes.world_reference.check_position", return_value=receipts["position_check"]):
                family = self.world("position-check", {"revision": family["revision"], "observation_family_id": family["id"],
                                                       "annotation": "cube_top_face_center"})
            family = self.world("station-protocol", {"revision": family["revision"], "protocol": package["station_protocol"]})
            with patch("world_transfer_api.make_package", return_value=package) as made, patch("world_transfer_api.calibration"), \
                    patch("world_transfer_api.handover_blocker", return_value="failed views") as views, \
                    patch("dozo.scenes.evaluation_matrix.promotion"):
                family = self.world("handover", {**chosen, "revision": family["revision"], "device_id": package["device_id"]})
            self.assertEqual(views.call_args.args[1:], (self.workspace, evaluated, family["target_id"]))
            self.assertEqual(made.call_args.kwargs["target_blocker"], "failed views")

        accepted, captured = self.measured(package)
        observed = store.create(SceneStore(self.root).get(self.scene), captured)
        self.path = f"{WORLDS}/{observed['id']}"
        with patch("site_config.site", return_value={"camera": {"serial": accepted["camera_serial"]}}), \
                patch("world_transfer_api.calibration", return_value=accepted), \
                patch("world_transfer_api.newer_calibration", return_value=None):
            self.world("measured-reference", {"annotation": "cube_top_face_center", "expected_revision": 1})

        # Outside the workspace of the station only an administrator may record its evidence.
        self.select("alpha")
        record, _ = self.new_scene("Desk", SceneStore(self.root).get(self.scene)["objects"])
        family = WorldStore(self.root, "alpha").create(record, {
            **self.body, "scene_id": record["id"], "capture": {**self.body["capture"], "origin": "measured",
                                     "device_id": package["station_protocol"]["camera_id"],
                                     "camera_serial": package["station_protocol"]["camera_serial"],
                                     "robot_device_id": package["station_protocol"]["device_id"],
                                     "calibration_id": package["station_protocol"]["calibration_id"],
                                     "base_from_color": package["driver_base_from_color"]}})
        self.path = f"{WORLDS}/{family['id']}"
        self.world("station-protocol", {"revision": 1, "protocol": package["station_protocol"]}, needs="admin")

    def measured(self, package):
        """An accepted calibration and a new depth capture of the same scene that uses it."""
        transform = [[1, 0, 0, .27], [0, -1, 0, .03], [0, 0, -1, .27], [0, 0, 0, 1]]
        accepted = dict(id="a" * 24, revision=2, arm_binding="arm_A", camera_serial="123", validation_sha256="b" * 64,
                        base_from_color=transform)
        return accepted, {**self.body, "name": "Observed again", "capture": dict(
            device_id="rgbd", camera_serial="123", robot_device_id=package["device_id"], calibration_id=accepted["id"],
            origin="measured", captured_at="2026-11-27T12:34:56Z", intrinsics=[[100, 0, 1], [0, 100, 1], [0, 0, 1]],
            base_from_color=transform, target_pixel=[1, 1], rgb_png=delivery_fixture.png(),
            depth_png=delivery_fixture.png(True), depth_unit_m=.001,
            base_registration=delivery_fixture.base_registration(package["device_id"]))}

    def test_physical_trials(self):
        store, family, station, package = self.worlds()
        trial = f"{1:032x}"
        family = self.world("trial-plan", dict(
            package_sha256=package["package_sha256"], batch="Late batch", trial_id=trial, purpose="development",
            criterion="Independent lift review", steps=1, revision=family["revision"]))
        plan = next(event["receipt"] for event in family["events"] if event["event"] == "trial_planned")
        folder = self.root.parent / (self.root.name + "-outbox")
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        delivery_fixture.run_trial(package, station.station, station.infer, folder, 1, plan=plan)
        trace = json.loads((folder / "trial.json").read_text())
        family = self.world("physical-trial", dict(revision=family["revision"], trial=trace))
        for observation in trace["observations"] + [trace["terminal_observation"]]:
            raw = (folder / observation["file"]).read_bytes()
            sha = observation["image_sha256"]
            with store._db() as db:
                if db.execute("SELECT 1 FROM trial_frames WHERE sha=?", (sha,)).fetchone():
                    continue  # The fixture camera repeats its picture.
            self.world(f"trials/{trial}/frame", dict(sha256=sha, png=b64encode(raw).decode()))
        family = self.world(f"trials/{trial}/finalize", dict(revision=family["revision"]))
        family = self.world("physical-assessment", dict(
            revision=family["revision"], trial_id=trial, verdict="failure", note="Reviewed fixture",
            evidence_png=self.body["capture"]["rgb_png"]))
        family = self.world(f"trials/{trial}/release", dict(revision=family["revision"], reason="Inspect missed grasp"))
        accepted, captured = self.measured(package)
        observed = store.create(SceneStore(self.root).get(self.scene), captured)
        revised, scene = delivery_fixture.measured_reference(store, observed, "cube_top_face_center", 1, accepted)
        self.catalog.record("scene", scene["id"], "workcell", "member")
        self.world(f"trials/{trial}/revision", dict(revision=family["revision"], revised_family_id=revised["id"],
                                                    hypothesis="Remeasure target."))

    def test_world_studies(self):
        jobs = study_fixture.jobs
        self.run, self.scene = "scene-run-" + "1" * 32, "scene-" + "2" * 64
        for kind, key in (("scene", self.scene), ("scene-run", self.run)):
            self.catalog.record(kind, key, "alpha", "member")
        study_fixture.WorldStudyTests.recording(self)
        popen, held = subprocess.Popen, []

        def worker(args, *, pass_fds, **options):
            held.extend(os.dup(fd) for fd in pass_fds)  # A worker holds its lock and the lease while it runs.
            return popen([sys.executable, "-c", "pass"], **options)

        self.addCleanup(lambda: [os.close(fd) for fd in held])
        with patch.object(jobs.gpu_devices, "inventory", return_value=[dict(index=0, uuid="GPU-123", ready=True)]), \
                patch.object(jobs.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)), \
                patch.object(jobs.subprocess, "Popen", worker):
            job = self.world(WORLDS + "/studies/jobs", {"run_id": self.run})
        self.world(f"{WORLDS}/studies/jobs/{job['id']}/cancel", {})

    # Data, training and settings

    def test_data_and_training(self):
        config = research_config()
        run = authority_fixture.RUN
        folder = self.root / "var/runs" / run
        folder.mkdir(parents=True)
        (folder / "result.json").write_text('{"status":"grasp_passed","model":"fixture"}')
        (folder / "trajectory.jsonl").write_text("".join(
            json.dumps(dict(sim_time=i / 10, lift_mm=i, pads=2, table=False)) + "\n" for i in range(12)))
        self.catalog.record("run", run, "alpha", "member")
        headers = {"X-Dozo-Config": config.revision}
        version = self.write("/api/data/versions", {"name": "Dynamics", "run_ids": [run]}, "dataset", **headers)
        base = "/api/data/versions/" + version["id"]
        self.write(f"{base}/annotations/{run}", {"label": {}, "status": "review", "revision": None}, "dataset",
                   method="PUT", **headers)
        off = {"enabled": False}
        recipe = {"image": {"crop": {**off, "min_scale": .9}, "color_jitter": {**off, "strength": .2, "hue": .05},
                            "camera_shift": {**off, "pixels": 8}, "noise": {**off, "sigma": .01}, "background": off},
                  "trajectory": {"action_noise": {**off, "sigma": .02}, "temporal_stride": {**off, "max_stride": 2}, "mirror": off},
                  "language": {"paraphrase": {"enabled": True, "variants": ["Grasp the block."]}}, "copies": 4, "seed": 7}
        self.write(base + "/augmentation", {"recipe": recipe, "revision": None}, "dataset", method="PUT", **headers)
        job = self.write("/api/training/jobs", {"version_id": version["id"], "epochs": 1}, "train", **headers)
        for action in ("cancel", "retry"):
            self.write(f"/api/training/jobs/{job['id']}/{action}", {}, "train", **headers)
        self.write("/api/research/workspace-defaults", {"expected": None, "overrides": {"default_epochs": 3}}, "train",
                   method="PUT", **headers)

    def test_foundation_runs(self):
        headers = {"X-Dozo-Config": research_config().revision, "X-Dozo-VLA-Config": vla_runs.catalog()[2]}
        now = time.time()
        folder = vla_runs.run_path(self.root, authority_fixture.VLA)
        job = dict(id=authority_fixture.VLA, kind="finetune", state="running", has_checkpoint=False, created_at=now, updated_at=now,
                   name="fixture", recipe="fixture", suite=None, artifact_digest="a" * 64)

        def launch(root, body, revision, config, gpu_status, *, on_create, **options):
            on_create(job["id"])
            folder.mkdir(parents=True)
            write_json(folder / "job.json", job)
            return job

        with patch("research_api.vla_runs.launch", launch):
            self.write("/api/training/vla/runs", {"kind": "finetune"}, "train", **headers)
        with (folder / "owner.lock").open("a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            self.write(f"/api/training/vla/runs/{job['id']}/cancel", {}, "train", **headers)
        write_json(folder / "job.json", dict(job, state="completed", has_checkpoint=True))
        self.write("/api/training/checkpoints/" + job["id"], {"changes": {"starred": True}, "digest": "a" * 64, "revision": 0},
                   "train", method="PUT", **headers)

    def test_site_settings_need_an_administrator(self):
        from dozo.core import research_config as profile
        from dozo.core.node_policy import read_policy
        settings = self.root / "configs/research/workbench.json"
        settings.parent.mkdir(parents=True)
        settings.write_bytes(profile.CONFIG_PATH.read_bytes())
        self.enterContext(patch.object(profile, "CONFIG_PATH", settings))
        config = research_config()
        headers = {"X-Dozo-Config": config.revision}
        policy = read_policy(self.root)
        values = {key: value for key, value in policy.items() if key != "revision"}
        values = values.get("values", values)
        self.write("/api/research/node-reclamation", {"expected": policy["revision"], "values": values}, "settings",
                   needs="admin", method="PUT", **headers)
        self.write("/api/research/config", {"training": {"default_epochs": config.training.default_epochs + 1}}, "settings",
                   needs="admin", method="PUT", **headers)

        from site_config import FILE
        site = self.root / "configs/project/site.json"
        site.parent.mkdir(parents=True)
        document = json.loads(FILE.read_text())
        document["network"]["research"]["listen_host"] = "*"
        write_json(site, document)
        applied = []
        self.research.listener_control = SimpleNamespace(active_host="127.0.0.1", apply=applied.append)

        def listener():
            return json.loads(self.call(self.research, "/api/admin/listener", token=self.admin)[2])

        state = listener()
        self.write("/api/admin/listener", {"listen_host": "127.0.0.1"}, "", needs="admin", **{"X-Dozo-Config": state["revision"]})
        self.research.listener_control.active_host = "0.0.0.0"
        self.write("/api/admin/listener/apply", {}, "", needs="admin", state=lambda: list(applied),
                   **{"X-Dozo-Config": listener()["revision"]})

        from compute_api import registry
        compute = registry(self.research)
        window = {**compute.config["night_window"], "start_hour": 3}
        self.write("/api/compute/settings", {"revision": compute.config["revision"], "night_window": window}, "compute", needs="admin")

        def machines():
            with sqlite3.connect(compute.path) as db:
                rows = [db.execute(f"SELECT * FROM {table}").fetchall() for table in ("machines", "join_codes")]
            db.close()
            return rows, compute.hold()

        code = self.write("/api/compute/machines", {"action": "create_join", "name": "Bench", "kind": compute.config["kinds"][0], "rules": {}},
                          "compute", needs="admin", state=machines)["code"]
        compute.join(code, {"hostname": "bench"})
        machine, = compute.machines()
        self.write("/api/compute/machines", {"action": "pause", "id": machine["id"], "revision": machine["revision"], "paused": True},
                   "compute", needs="admin", state=machines)
        self.write("/api/compute/machines", {"action": "hold", "hold": True}, "compute", needs="admin", state=machines)
        self.write("/api/compute/machines", {"action": "remove", "id": machine["id"], "confirmation": machine["id"]},
                   "compute", needs="admin", state=machines)

        model = dict(action="save_model", id="load-cell", name="Load cell", manufacturer="Lab", category="Sensor", revision=None)
        self.write("/api/admin/hardware", model, "", needs="admin")
        admission = json.loads(self.call(self.research, "/api/workcell/admission", token=self.admin)[2])
        self.write("/api/workcell/admission", {"revision": admission["revision"], "devices": {**admission["devices"], "arm_B": False}},
                   "device-admission", needs="admin")
        entry = dict(action="save_entry", id="roarm-m3", revision=None, name="RoArm-M3", manufacturer="Waveshare",
                     category="Robot arm", kind="Arm", tags=["Desktop"], description="Lab arm.", license="Apache-2.0",
                     version="1.0", package=None, source=None)
        self.write("/api/hardware/library", entry, "hardware-library", needs="admin")

    def test_hardware_packages_stay_unlisted(self):
        import test_hardware_library as library
        # The bytes are stored by their digest while they arrive. The draft that names them is the record.
        def drafts():
            with self.accounts.transaction(write=False) as db:
                return [tuple(row) for row in db.execute("SELECT * FROM hardware_package_drafts")]
        archive = library.archive({"arm.urdf": b'<robot name="arm"><link name="base"/></robot>'})
        self.write("/api/hardware/library/packages", archive, "hardware-library", needs="admin", state=drafts,
                   **{"Content-Type": "application/zip"})

    # Studies

    def test_studies(self):
        source = self.root / "studies.json"
        write_json(source, coin.registry())
        self.enterContext(patch.object(study_registry, "SOURCE", source))
        self.enterContext(patch.object(study_runs, "dispatch", return_value=[]))
        self.enterContext(patch.object(study_runs, "_start", side_effect=study_runs.ConfigChanged("busy")))

        def write(route, body):
            return self.write("/api/studies/" + route, body, "study",
                              **{"X-Dozo-Study-Config": study_registry.catalog(self.root, "alpha")[2]})

        entry = {"study_id": "coin-flip", "phase": "pilot"}
        run = write("runs", {**entry, "queue": True})
        write(f"runs/{run['id']}/notes", {"note": "late", "tags": [], "base_revision": 0})
        for last in ("cancel", "stop"):
            sweep = write("sweeps", {**entry, "vary": {"seed": [1, 2]}})
            if last == "cancel":
                write(f"sweeps/{sweep['id']}/pause", {})
                write(f"sweeps/{sweep['id']}/resume", {})
            write(f"sweeps/{sweep['id']}/{last}", {})
        write("registry", {"action": "save", "study": dict(coin.STUDY, id="mine"), "base_revision": None})

    # Arena

    def test_arena_sources(self):
        from dozo.model_arena import leaderboards as arena
        chosen = arena.registry()["sources"][1]["id"]
        real = arena.start_pull

        def offline(url):
            raise OSError("offline")

        def start(root, by, **options):
            return real(root, by, fetch=offline, background=False, **options)

        with patch.object(arena, "start_pull", start):
            self.write("/api/arena/pull", {"sources": [chosen]}, "arena")
        with arena._pull_lease(self.root):
            state = arena.load_state(self.root)
            state["pull"] = {"id": "current", "state": "running", "sources": {}}
            arena.save_state(self.root, state)
            self.write("/api/arena/stop", {"pull_id": "current"}, "arena")
        self.write("/api/arena/review", {"decisions": [{"id": "seed:2", "accept": True}]}, "arena", needs="admin")

    def test_arena_workspace(self):
        from dozo.model_arena import imports, jobs, matrix, submissions
        self.enterContext(patch.object(jobs, "kick"))
        imported = "/api/arena/imports/"

        def write(route, body, **options):
            return self.write(imported + route, body, "arena", **options)

        self.write("/api/arena/preferences", {"full_list": True}, "arena", needs="member")

        def matrix_view(token):
            return json.loads(self.call(self.research, "/api/arena", token=self.tokens[token])[2])["matrix"]

        view = {"visible_benchmarks": ["libero/long"], "revision": matrix_view("reader")["revision"]}
        self.write("/api/arena/preferences", view, "arena", needs="member")
        shared = {"scope": "workspace", "visible_benchmarks": ["libero"], "revision": matrix_view("member")["revision"]}
        self.write("/api/arena/preferences", shared, "arena")
        table = b"policy,score\nPI test,25\nUnmapped,32\n"
        read = write("preview", {"source_url": "https://example.org/board.csv", "text": table.decode()})
        with imports._db(self.root) as db:
            db.execute("UPDATE previews SET kind='url' WHERE id=?", (read["preview_id"],))
        board = write("save", {
            "preview_id": read["preview_id"], "label": "Results", "metric": "Score", "protocol": "Protocol A", "unit": "points",
            "higher_is_better": True, "model_column": "policy", "score_column": "score", "mapping": {"PI test": "pi05"}})
        with patch.object(imports, "fetch_source", return_value=table):
            board = write("refresh", {"id": board["id"], "revision": board["revision"]})
        write("remove", {"id": board["id"], "revision": board["revision"]})

        document = "<html><table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td>2</td></tr></table></html>"
        job = write("jobs", {"source_url": "https://example.org/a.html", "text": document})
        write("jobs/upload", b"%PDF-1.4 fixture", **{"Content-Type": "application/pdf",
                                                    "X-Arena-Source": "https://example.org/paper.pdf"})
        with imports._db(self.root) as db:
            db.execute("UPDATE import_jobs SET state='ready',result=? WHERE id=?",
                       (json.dumps({"document": {"tables": [{}, {}]}}), job["id"]))
            db.execute("INSERT INTO previews VALUES(?,?,?,?,?,?)",
                       ("alpha", job["id"], time.time(), "https://example.org/a.html", "file", document.encode()))
        write("papers/save", {"job_id": job["id"], "title": "Citation"})
        write("jobs/table", {"id": job["id"], "table": 1})
        write("credentials/issue", {"name": "late"})
        key = submissions.tokens(self.root, "alpha", "member")[0]["id"]
        write("credentials/revoke", {"id": key})
        with imports._db(self.root) as db:
            columns = [row[1] for row in db.execute("PRAGMA table_info(agent_submissions)")]
            row = {**dict.fromkeys(columns, ""), "id": "5" * 32, "workspace": "alpha", "state": "pending_review", "created": time.time(),
                   "result": json.dumps({"cohort": {}}), "request": "{}", "digest": digest_json({})}
            db.execute(f"INSERT INTO agent_submissions VALUES({','.join('?' * len(columns))})", [row[name] for name in columns])
        with patch.object(submissions, "_receipt", dict):
            write("submissions/review", {"id": "5" * 32, "decision": "reject", "note": "Late review"})
        self.assertTrue(matrix.full_list(self.root, "reader", "alpha"))

    # Assistant

    def test_assistant(self):
        from dozo.assistant import conversations, runner, store
        from test_ra_api import start_with_providers_on
        start_with_providers_on(self)
        self.enterContext(patch("dozo.assistant.model_catalog.fetch", return_value=["test-model"]))

        def write(route, body, **options):
            return self.write("/api/ra/" + route, body, "assistant", **options)

        views = store.settings(self.root, "member", "alpha")
        write("settings", {"changes": {"workspace": {"values": views["workspace"]["values"], "revision": 0}}})
        mine = store.settings(self.root, "reader", "alpha")["personal"]
        write("settings", {"changes": {"account": {"values": mine["values"], "revision": 0}}}, needs="member")
        write("keys", {"provider": "flock", "key": "flock-fixture-key"})
        write("models/refresh", {"provider": "flock"})
        access = store.plan_access(self.root)
        write("plan-access", {"engine": "codex", "accounts": ["member"], "revision": access["revision"]}, needs="admin")

        chat = write("sessions", {"title": "Late question", "origin": "window"}, needs="member")
        path = "sessions/" + chat["id"]
        started, turn = [], SimpleNamespace(stop=lambda: started.append("stop"), decide=lambda *answer: started.append(answer))
        acted = lambda: list(started)
        with patch("ra_api.routes.turn", return_value=({"limits": {"spend_per_day_usd": 0}}, {"page_context": {"enabled": False}}, None)), \
                patch("ra_api.runner.status", return_value={"ready": True}), \
                patch("ra_api.runner.start", side_effect=lambda *args: started.append("start")):
            write(path + "/turns", {"text": "Hello"}, needs="member", state=acted)
        with patch("ra_api.runner.live", return_value=turn):
            write(path + "/approvals", {"id": "ap-1", "decision": "approve"}, needs="member", state=acted)
            write(path + "/stop", {}, needs="member", state=acted)
        write(path + "/rename", {"title": "Renamed"}, needs="member")
        conversations.append(self.root, "reader", "alpha", chat["id"], [{"type": "user", "text": "Hello"}])
        seq = conversations.read(self.root, "reader", "alpha", chat["id"])[1][-1]["seq"]
        write(path + "/fork", {"seq": seq}, needs="member")
        write(path + "/delete", {}, needs="member")
        self.assertIsNone(runner.live(chat["id"]))

    # Integrations, files and the workcell

    def test_adapters_imports_and_files(self):
        from dozo.integrations import wheel_worker

        def adapter(route, body, **options):
            return self.write("/api/integrations/adapters" + route, body, "adapter", **options)

        adapter("", adapter_fixture.SAMPLE)
        entry = adapter(adapter_fixture.RESOURCE + "/archive", {})["entry"]
        adapter(adapter_fixture.RESOURCE + "/restore", {})
        adapter(adapter_fixture.RESOURCE + "/archive", {})
        adapter(adapter_fixture.RESOURCE + "/delete", {"digest": entry["digest"]}, needs="admin")

        @contextmanager
        def worker(*args):
            yield None, dict(distribution="demo", version="1.0", runtimes=["example_v1"], manifests=[])

        files = [dict(name="demo-1-py3-none-any.whl", data=b64encode(b"fixture").decode())]
        with patch.object(wheel_worker, "image_id", return_value="sha256:" + "a" * 64), patch.object(wheel_worker, "worker", worker):
            digest = adapter("/wheels", {"files": files, "register_manifests": False})["installation"]["digest"]
        adapter(f"/wheels/{digest}/delete", {"digest": digest})

        with patch("hub_api.ensure_worker"):
            for action in ("cancel", "delete"):
                item = self.write("/api/hub/imports", {"kind": "model", "repository": "lab/" + action, "revision": "main"}, "hub")["import"]
                if action == "delete":
                    self.send("member", "POST", f"/api/hub/imports/{item['id']}/cancel", {}, "hub", {})
                self.write(f"/api/hub/imports/{item['id']}/{action}", {}, "hub")

        file = self.write("/api/access/files?name=notes.txt", b"measured", "resource", **{"Content-Type": "text/plain"})["file"]
        self.write("/api/access/resources", {"kind": "file", "id": file["id"], "action": "rename", "name": "late.txt"}, "resource")

    def test_workcell_records(self):
        self.select("workcell")
        policy = self.root / "configs/project/resource-access.json"
        policy.parent.mkdir(parents=True)
        policy.write_bytes((ROOT / "configs/project/resource-access.json").read_bytes())
        self.write("/api/calibrations", {"title": "Late session", "mode": "reported_tcp"}, "calibrate")
        for body in (dict(action="save_model", id="load-cell", name="Load cell", manufacturer="Lab", category="Sensor", revision=None),
                     dict(action="save_device", id="bench", name="Bench", model_id="load-cell", role="Scale", interface="Ethernet",
                          identifier="", observation="external:scale", revision=None)):
            self.assertEqual(self.send("chief", "POST", "/api/admin/hardware", body, "", {})[0], 200)
        fixture.WorkcellEntryTest.save_monitoring(self, **{"instance:bench": True})
        self.write("/api/hardware/observations/bench", dict(
            source="external:scale", sampled_at=time.time(), frame="bench", ttl_s=60,
            measurements={"mass": {"value": 0.42, "unit": "kg"}}), "observation")


if __name__ == "__main__":
    unittest.main()
