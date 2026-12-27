"""Exercise the gateway's workspace boundary across supported methods and five identities, including anonymous access.

Set DOZO_RECORD_ACCESS_MATRIX=1 to regenerate after reviewing an intentional contract change. A status
may indicate validation after authorization. Test these separately from the mid-write revocations in
test_write_routes, which send complete, valid application payloads.
"""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "web"), str(Path(__file__).parent)]
import access_gateway
import test_workcell_entry as fixture
import workspace_scope
from dozo.core import research_components
from dozo.core.records import write_json
from dozo.core.research_config import research_config
from dozo.scenes import SceneStore
from dozo.training import vla_runs
from listener_settings import ListenerControl
from preview_server import Handler
from resource_catalog import ResourceCatalog
from simulation_profile import configured_catalog
from telemetry_archive import TelemetryArchive
from write_routes import WRITES

SNAPSHOT = Path(__file__).with_name("access_matrix.json")
DETAILS = (
    "/api/runs/{run}/status", "/api/scenes/{scene}", "/api/scenes/{scene}/definition.json",
    "/api/scenes/files/{file}", "/api/scenes/runs/{recording}", "/api/data/versions/{version}",
    "/api/training/jobs/{job}", "/api/training/vla/runs/{vla}",
    "/api/training/checkpoints/{job}", "/api/training/checkpoints/{vla}",
)
READS = {
    *("/api/" + family + suffix for family in access_gateway.RESEARCH_API_FAMILIES for suffix in ("", "/unknown")),
    *("/api/" + path + "/unknown" for path in (
        "admin/hardware", "admin/listener", "workcell/admission", "hardware/instances", "scenes/runs",
        "training/jobs", "training/vla", "data/versions", "hardware/library", "integrations/adapters",
        "sim/catalog", "hub/imports", "runs/library", "admin/directory",
    )),
    *workspace_scope.LISTS, *DETAILS, *(path for path in workspace_scope.SHARED_READS if path.startswith("/api/")),
    "/api/runs/insights", "/api/sim/telemetry", "/api/training/checkpoints", "/api/research/workspace-defaults",
    "/api/scenes/templates", "/api/scenes/worlds", "/api/scenes/reconstructions", "/api/admin/hardware",
    "/api/access/resources", "/api/access/audit", "/api/home/layout", "/api/integrations/adapters",
    "/api/integrations/adapters/wheels", "/api/hub/imports", "/api/ra/sessions", "/api/workcell/admission",
    "/api/hardware/library", "/api/hardware/library/packages", "/api/hardware/instances", "/api/studies/catalog",
    "/api/mujoco/events", "/api/isaac-grasp/events", "/api/admin/listener", "/api/rsi/lines",
}
ACTIONS = {
    "access": "resource", "arena": "arena", "calibrations": "calibrate", "compute": "compute",
    "data": "dataset", "hardware": "hardware-library", "home": "home", "hub": "hub", "integrations": "adapter",
    "launch": "launch", "notifications": "notifications", "ra": "assistant", "research": "settings",
    "rsi": "rsi", "scenes": "scene", "studies": "study", "table": "refit", "training": "train",
    "workcell": "device-admission", "workcell-controls": "wrist-request",
}


class AccessMatrixTests(unittest.TestCase):
    call = fixture.WorkcellEntryTest.call

    def setUp(self):
        fixture.WorkcellEntryTest.setUp(self)
        self.enterContext(configured_catalog())
        self.enterContext(patch.object(Handler, "gpu_status", return_value={"ready": False, "message": "Offline"}))
        # Do not contact publishers, devices or assistant providers after the gateway grants access.
        self.enterContext(patch("access_gateway.relay_workcell", lambda h, actor: h.json_reply(200, {})))
        self.enterContext(patch("dozo.model_arena.leaderboards.start_pull", return_value={}))
        self.enterContext(patch("hub_api.ensure_worker"))
        self.enterContext(patch("dozo.training.gpu_devices.inventory", return_value=[]))
        (self.root / "logs").mkdir(exist_ok=True)
        policy = self.root / "configs/project/resource-access.json"
        policy.parent.mkdir(parents=True, exist_ok=True)
        policy.write_bytes((ROOT / "configs/project/resource-access.json").read_bytes())
        receipt = self.root / research_components.RECEIPT
        receipt.parent.mkdir(parents=True, exist_ok=True)
        write_json(receipt, {"schema_version": 1, "enabled": list(research_components.NAMES)})
        self.research.listener_control = ListenerControl(self.research, "127.0.0.1")
        self.research.telemetry = TelemetryArchive(self.root, "research")
        accounts = self.research.accounts
        self.catalog = ResourceCatalog(self.root, accounts)
        self.tokens = {"anonymous": None, "viewer": None, "editor": None, "other": None, "admin": self.admin}
        for workspace in ("alpha", "beta"):
            accounts.manage("admin", dict(action="create_workspace", id=workspace, name=workspace))
        accounts.select_workspace(self.admin, "alpha")
        for user in ("viewer", "editor", "other"):
            workspace = "beta" if user == "other" else "alpha"
            password = "temporary test password"
            accounts.manage("admin", dict(action="create_account", user=user, password=password))
            accounts.manage("admin", dict(action="grant_workspace", id=workspace, subject_type="user",
                                          subject=user, role="viewer" if user == "viewer" else "editor"))
            self.tokens[user] = accounts.sign_in(user, password)["token"]
            accounts.select_workspace(self.tokens[user], workspace)
        self.alpha = self.seed("alpha", "editor", "a")
        self.beta = self.seed("beta", "other", "b")
        # Also exercise successive requests from different identities on the same connection.
        self.client = HTTPConnection(*self.research.server_address, timeout=8)
        self.addCleanup(self.client.close)

    def seed(self, workspace, user, digit):
        """Use native stores and grants in both workspaces, including a dataset with a real parent run."""
        def grant(kind, key):
            self.catalog.record(kind, key, workspace, user)
            return key

        run = grant("run", "web-isaac-grasp-" + digit * 12)
        folder = self.root / "var/runs" / run
        folder.mkdir(parents=True)
        write_json(folder / "result.json", {"status": "grasp_passed", "model": "fixture"})
        (folder / "trajectory.jsonl").write_text("".join(
            json.dumps(dict(sim_time=i / 10, lift_mm=i, pads=2, table=False)) + "\n" for i in range(12)))

        def create(path, data):
            status, _, raw = self.call(self.research, path, "POST", token=self.tokens[user], data=data,
                                       headers={"X-Workcell-Action": ACTIONS[path.split("/")[2]],
                                                "X-Dozo-Config": research_config().revision})
            self.assertIn(status, (201, 202), raw)
            return json.loads(raw)["id"]

        version = create("/api/data/versions", {"name": workspace, "run_ids": [run]})
        job = create("/api/training/jobs", {"version_id": version, "epochs": 1})
        scene, file = SceneStore(self.root).library.save(
            {"name": workspace, "objects": []}, workspace=workspace, on_create=lambda key: grant("scene", key))
        recording = grant("scene-run", "scene-run-" + digit * 32)
        (self.root / "var/dozo/scenes/runs" / recording).mkdir(parents=True)
        write_json(self.root / "var/dozo/scenes/runs" / recording / "job.json",
                   dict(id=recording, scene_id=scene["id"], state="completed", created_at=1, mode="preview", engine="mujoco"))
        vla = grant("vla", "vla-" + digit * 32)
        vla_runs.run_path(self.root, vla).mkdir(parents=True)
        profile, configs = {"metrics": []}, {"fixture": {}}
        revision = vla_runs.digest([profile, configs])
        vla_runs.pin_catalog(self.root, profile, configs, revision)
        write_json(vla_runs.run_path(self.root, vla) / "config.json", configs["fixture"])
        write_json(vla_runs.run_path(self.root, vla) / "job.json",
                   dict(id=vla, state="failed", kind="finetune", created_at=1, updated_at=1,
                        config_revision=revision, config_digest=vla_runs.digest(configs["fixture"]),
                        has_checkpoint=False, name="fixture", recipe="fixture", suite=None))
        return dict(run=run, version=version, job=job, scene=scene["id"], file=file["id"], recording=recording, vla=vla)

    def request(self, route, user):
        method, template = route.split()
        family = template.split("/")[2]
        params = {**self.alpha, "request": "a" * 32, "device": "bench", "adapter": "cartesian-gain",
                  "asset": "lab-mug", "digest": "a" * 64, "session": "a" * 32, "import": "a" * 32,
                  "trial": "a" * 32, "family": "a" * 32, "calibration": "a" * 32, "sweep": "a" * 32,
                  "line": "a" * 32, "campaign": "a" * 32}
        if template == "/api/scenes/runs/{run}/cancel":
            params["run"] = self.alpha["recording"]
        if family == "training":
            params["run"] = self.alpha["vla"]
        if template == "/api/scenes/files/{scene}":
            params["scene"] = self.alpha["file"]
        if family == "integrations":
            params["version"] = "1.0.0"
        action = ACTIONS.get(family, "")
        if family == "runs":
            action = template.rsplit("/", 1)[-1]
        if template.startswith("/api/hardware/observations/"):
            action = "observation"
        if template == "/api/research/workspace-defaults":
            action = "train"
        headers = {"Origin": f"http://127.0.0.1:{self.research.server_port}",
                   "X-Dozo-Workspace": "beta" if user == "other" else "alpha",
                   "X-Workcell-Action": action, "Content-Type": "application/json"}
        if self.tokens[user]:
            headers["Cookie"] = "dozo_session=" + self.tokens[user]
        self.client.request(method, template.format(**params), headers=headers)
        with self.client.getresponse() as response:
            status, raw = response.status, response.read()
        if user == "anonymous":
            self.assertIn(status, (401, 404))
        if template in DETAILS and user == "other":
            self.assertEqual(status, 404)
        if method in ("POST", "PUT") and user == "viewer" and status < 400:
            # A viewer can create a personal assistant session, but cannot change a workspace record.
            self.assertEqual(template, "/api/ra/sessions")
        if method == "GET" and template in workspace_scope.LISTS and status == 200:
            foreign = self.alpha if user == "other" else self.beta
            for key in foreign.values():
                self.assertNotIn(key.encode(), raw)
        self.assertLess(status, 500)
        return status

    def test_access_matrix(self):
        record = os.getenv("DOZO_RECORD_ACCESS_MATRIX") == "1"
        expected = {} if record else json.loads(SNAPSHOT.read_text())
        routes = sorted({f"{method} {path}" for path in READS for method in ("GET", "HEAD")} | set(WRITES))
        if not record:
            self.assertCountEqual(expected, routes)
        matrix = {}
        for route in routes:
            matrix[route] = {}
            for user in self.tokens:
                with self.subTest(route=route, user=user):
                    status = self.request(route, user)
                    matrix[route][user] = status
                    if not record:
                        self.assertEqual(status, expected[route][user])
        if record and all(len(row) == len(self.tokens) for row in matrix.values()):
            rows = [f"  {json.dumps(route)}: {json.dumps(row)}" for route, row in matrix.items()]
            SNAPSHOT.write_text("{\n" + ",\n".join(rows) + "\n}\n")
