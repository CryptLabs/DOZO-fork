"""A write whose author loses editor access while its request is read must leave the workspace as it was."""
from contextlib import contextmanager
import copy
import fcntl
import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "web"), str(ROOT / "tests")]
import arena_exchange
import fixture_study_coin_flip as coin
import research_api
import scene_api
import study_api
import test_workcell_entry as fixture
from dozo.core.records import write_json
from dozo.core.research_config import research_config
from dozo.data import DatasetStore
from dozo.robot_learning.evaluation import study_records, study_registry, study_runs
from dozo.scenes import SceneStore
from dozo.training import vla_runs
from dozo.training.queue import TrainingQueue
from resource_catalog import ResourceCatalog

RUN = "web-isaac-grasp-0123456789ab"
VLA = "vla-" + "1" * 32


class WriteAuthorityTests(unittest.TestCase):
    call = fixture.WorkcellEntryTest.call

    def setUp(self):
        fixture.WorkcellEntryTest.setUp(self)
        self.accounts = self.research.accounts
        self.catalog = ResourceCatalog(self.root, self.accounts)
        self.accounts.manage("admin", dict(action="create_workspace", id="alpha", name="alpha"))
        self.accounts.manage("admin", dict(action="create_account", user="member", password="temporary test password"))
        self.grant("editor")
        self.token = self.accounts.sign_in("member", "temporary test password")["token"]
        self.accounts.select_workspace(self.token, "alpha")

    def grant(self, role):
        self.accounts.manage("admin", dict(action="grant_workspace", id="alpha", subject_type="user", subject="member", role=role))

    def request(self, path, body=None, action="", method="POST", **headers):
        status, _, raw = self.call(self.research, path, method, token=self.token, data=body,
                                   headers={"X-Workcell-Action": action, "X-Dozo-Workspace": "alpha", **headers})
        return status, json.loads(raw)

    @contextmanager
    def revoked(self, module, name, role):
        """Change the role after the gateway admitted the request and before the write commits."""
        original = getattr(module, name)

        def then_revoke(*args, **kwargs):
            result = original(*args, **kwargs)
            self.grant(role)
            return result

        try:
            with patch.object(module, name, then_revoke):
                yield
        finally:
            self.grant("editor")

    def check(self, send, state, module, name="request_body"):
        """``send`` is refused without effect while access goes, and works once it is back."""
        before = copy.deepcopy(state())
        for role in (None, "viewer"):
            with self.subTest(role=role):
                with self.revoked(module, name, role):
                    status, reply = send()
                self.assertEqual(status, 403, reply)
                self.assertEqual(set(reply), {"error"})
                self.assertEqual(state(), before)
        status, reply = send()
        self.assertIn(status, (200, 201), reply)
        self.assertNotEqual(state(), before)

    def studies(self):
        source = self.root / "studies.json"
        write_json(source, coin.registry())
        self.enterContext(patch.object(study_registry, "SOURCE", source))
        self.enterContext(patch.object(study_runs, "dispatch", return_value=[]))

        def write(route, body=None):
            return self.request("/api/studies/" + route, body, "study",
                                **{"X-Dozo-Study-Config": study_registry.catalog(self.root, "alpha")[2]})
        return write

    def waiting(self):
        with patch.object(study_runs, "_start", side_effect=study_runs.ConfigChanged("busy")):
            return study_runs.launch(self.root, "alpha", "member", {"study_id": "coin-flip", "phase": "pilot", "queue": True})["id"]

    def test_study_notes_registry_runs_and_sweeps(self):
        write = self.studies()
        run = self.waiting()
        notes = study_records.run_folder(self.root, run) / "notes.json"
        with self.subTest("notes"):
            self.check(lambda: write(f"runs/{run}/notes", {"note": "late", "tags": [], "base_revision": 0}), notes.is_file, study_api)
        with self.subTest("archive"):
            study_registry.save_study(self.root, "alpha", "member", dict(coin.STUDY, id="mine"), None)
            self.check(lambda: write("registry", {"action": "archive", "id": "mine", "archived": True, "base_revision": 1}),
                       lambda: study_registry.workspace_studies(self.root, "alpha")["mine"]["archived"], study_api)
        with self.subTest("cancel"):
            self.check(lambda: write(f"runs/{run}/cancel"),
                       lambda: study_records.detail(self.root, "alpha", run)["state"], study_api, "_unowned")
        with self.subTest("sweep"):
            sweep = study_runs.create_sweep(self.root, "alpha", "member", {
                "study_id": "coin-flip", "phase": "pilot", "vary": {"seed": [1, 2]}})["id"]
            self.check(lambda: write(f"sweeps/{sweep}/cancel", {}),
                       lambda: study_records.sweep_detail(self.root, "alpha", sweep)["state"], study_api)

    def test_scene_file_changes(self):
        store = SceneStore(self.root)
        record, file = store.library.save({"name": "Bench", "objects": []}, workspace="alpha",
                                          on_create=lambda key: self.catalog.record("scene", key, "alpha", "member"))
        self.check(lambda: self.request("/api/scenes/files/" + file["id"], {"action": "trash", "version": file["version"]}, "scene",
                                        **{"X-Dozo-Config": store.catalog(True)["revision"]}),
                   lambda: SceneStore(self.root).library.file(file["id"])["trashed"], scene_api)

    def test_archived_inputs_block_publication_after_preparation(self):
        """Archive a source after input validation but before the derived grant is reserved."""
        config = research_config()
        headers = {"X-Dozo-Config": config.revision, "X-Dozo-VLA-Config": vla_runs.catalog()[2]}
        folder = self.root / "var/runs" / RUN
        folder.mkdir(parents=True)
        (folder / "result.json").write_text('{"status":"grasp_passed","model":"fixture"}')
        (folder / "trajectory.jsonl").write_text("".join(
            json.dumps(dict(sim_time=i / 10, lift_mm=i, pads=2, table=False)) + "\n" for i in range(12)))
        self.catalog.record("run", RUN, "alpha", "member")
        self.catalog.record("vla", VLA, "alpha", "member")
        publish = ResourceCatalog.publishing

        def refuse(route, data, action, source, identity, kind):
            def archive(catalog, *args, **kwargs):
                self.catalog.change(source, identity, "archive", workspace="alpha", user="member")
                return publish(catalog, *args, **kwargs)

            with patch.object(ResourceCatalog, "publishing", archive):
                status, reply = self.request(route, data, action, **headers)
            self.assertEqual(status, 404, reply)
            self.assertTrue(self.catalog.entry(source, identity)["archived"])
            self.assertEqual(list(self.catalog.entries(kind=kind)), [(source, identity)] if source == kind else [])
            self.catalog.change(source, identity, "restore", workspace="alpha", user="member")

        data = {"name": "Dynamics", "run_ids": [RUN]}
        refuse("/api/data/versions", data, "dataset", "run", RUN, "dataset")
        status, version = self.request("/api/data/versions", data, "dataset", **headers)
        self.assertEqual(status, 201, version)
        refuse("/api/training/jobs", {"version_id": version["id"], "epochs": 1}, "train",
               "dataset", version["id"], "training")
        self.assertEqual(TrainingQueue(self.root, config).jobs(), [])

        def prepared(*args, on_create, **kwargs):
            on_create("vla-" + "2"*32)
            self.fail("A run with an archived parent was admitted.")

        with patch.object(vla_runs, "launch", prepared):
            refuse("/api/training/vla/runs", {"parent_id": VLA}, "train", "vla", VLA, "vla")

    def test_dataset_labels_recipes_and_training_jobs(self):
        config = research_config()
        folder = self.root / "var/runs" / RUN
        folder.mkdir(parents=True)
        (folder / "result.json").write_text('{"status":"grasp_passed","model":"fixture"}')
        (folder / "trajectory.jsonl").write_text("".join(
            json.dumps(dict(sim_time=i / 10, lift_mm=i, pads=2, table=False)) + "\n" for i in range(12)))
        self.catalog.record("run", RUN, "alpha", "member")

        def write(path, body, action, method="POST"):
            return self.request(path, body, action, method, **{"X-Dozo-Config": config.revision})

        status, version = write("/api/data/versions", {"name": "Dynamics", "run_ids": [RUN]}, "dataset")
        self.assertEqual(status, 201, version)
        base = "/api/data/versions/" + version["id"]
        data, queue = DatasetStore(self.root, config), TrainingQueue(self.root, config)
        with self.subTest("label"):
            self.check(lambda: write(f"{base}/annotations/{RUN}", {"label": {}, "status": "review", "revision": None}, "dataset", "PUT"),
                       lambda: data.annotations(version["id"]), research_api)
        with self.subTest("augmentation"):
            off = {"enabled": False}
            recipe = {"image": {"crop": {**off, "min_scale": .9}, "color_jitter": {**off, "strength": .2, "hue": .05},
                                "camera_shift": {**off, "pixels": 8}, "noise": {**off, "sigma": .01}, "background": off},
                      "trajectory": {"action_noise": {**off, "sigma": .02}, "temporal_stride": {**off, "max_stride": 2},
                                     "mirror": off},
                      "language": {"paraphrase": {"enabled": True, "variants": ["Grasp the block."]}}, "copies": 4, "seed": 7}
            self.check(lambda: write(base + "/augmentation", {"recipe": recipe, "revision": None}, "dataset", "PUT"),
                       lambda: data.augmentation(version["id"])[1], research_api)
        status, job = write("/api/training/jobs", {"version_id": version["id"], "epochs": 1}, "train")
        self.assertEqual(status, 202, job)
        for action in ("cancel", "retry"):
            with self.subTest(action):
                self.check(lambda: write(f"/api/training/jobs/{job['id']}/{action}", {}, "train"),
                           lambda: queue.get(job["id"])["state"], research_api)

    def test_foundation_run_and_its_checkpoint_card(self):
        folder = vla_runs.run_path(self.root, VLA)
        folder.mkdir(parents=True)
        now = time.time()
        job = dict(id=VLA, kind="finetune", state="running", has_checkpoint=False, created_at=now, updated_at=now,
                   name="fixture", recipe="fixture", suite=None, artifact_digest="a" * 64)
        write_json(folder / "job.json", job)
        self.catalog.record("vla", VLA, "alpha", "member")
        headers = {"X-Dozo-Config": research_config().revision, "X-Dozo-VLA-Config": vla_runs.catalog()[2]}
        with (folder / "owner.lock").open("a") as lease:
            fcntl.flock(lease, fcntl.LOCK_EX)
            self.check(lambda: self.request(f"/api/training/vla/runs/{VLA}/cancel", {}, "train", **headers),
                       (folder / "cancel.requested").exists, research_api)
        write_json(folder / "job.json", dict(job, state="completed", has_checkpoint=True))
        self.check(lambda: self.request("/api/training/checkpoints/" + VLA, {"changes": {"starred": True}, "digest": "a" * 64, "revision": 0},
                                        "train", "PUT", **headers),
                   (folder / "checkpoint-card.json").exists, research_api)

    def test_a_file_the_host_may_not_read_is_no_lost_access(self):
        self.accounts.manage("admin", dict(action="create_workspace", id="workcell", name="Workcell"))
        self.accounts.select_workspace(self.admin, "workcell")
        fault = PermissionError(13, "Permission denied", str(self.root / "record.json"))
        for where, path, token in (
                ("dozo.hub.imports.Imports.list", "/api/hub/imports", self.token),
                ("dozo.integrations.catalog.store", "/api/integrations/adapters", self.token),
                ("dozo.model_arena.submissions.list_receipts", "/api/arena/imports/submissions", self.token),
                ("dozo.scenes.worlds.WorldStore.list", "/api/scenes/worlds", self.token),
                ("workspace_scope.managed_rows", "/api/access/resources", self.token),
                ("hardware_library.snapshot", "/api/hardware/library", self.admin),
                ("compute_api.machines", "/api/compute/state", self.admin)):
            with self.subTest(path=path), patch(where, side_effect=fault) as failing:
                status, _, raw = self.call(self.research, path, token=token)
                self.assertTrue(failing.called)
                self.assertEqual(status, 503, raw)
                self.assertNotIn(str(self.root).encode(), raw)

    def test_arena_submission_credential(self):
        from dozo.model_arena import submissions
        self.check(lambda: self.request("/api/arena/imports/credentials/issue", {"name": "late"}, "arena"),
                   lambda: submissions.tokens(self.root, "alpha", "member"), arena_exchange, "_json")


if __name__ == "__main__":
    unittest.main()
