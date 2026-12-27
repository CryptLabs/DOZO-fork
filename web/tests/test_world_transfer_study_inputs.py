"""Connect real HTTP-created reconstruction and calibration artifacts to the sealed transfer partition."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_workspace_scope import Request, actor
from scene_api import serve_scenes
from workspace_scope import authorize
from dozo.robot_learning.policies.agentic_robotics.world_learning.world_learning_integration import sealed_cousins
from dozo.robot_learning.policies.agentic_robotics.world_learning.world_learning_protocol import commit
from dozo.core.paths import CONFIG_DIR
from dozo.scenes import SceneStore
from dozo.core.records import digest_json as digest
from dozo.scenes.world_study_transfer import handover_blocker, options, prepare, write_plans


class TransferInputs(unittest.TestCase):
    def handover(self, scenes, scene, stored):
        """The station gets no reconstructed target that failed, in the scene itself, an edit of it or a copy."""
        index = stored / "scenes" / (scene["id"] + ".json")
        failed = json.loads(index.read_text())["key"]
        passed = next(p.name for p in stored.iterdir() if p.name not in ("scenes", failed))
        moved = {"position_m": [.2, .1, .02]}

        def derived(origin, changed, how="copy_from"):
            objects = [dict(o, **changed) if o["id"] == "yellow" else o for o in origin["objects"]]
            row, _ = scenes.library.save({"name": "Derived", "objects": objects, how: origin["id"]}, workspace="alpha")
            self.assertEqual(row["reconstructed"], scene["reconstructed"])
            return row

        def blocker(row, workspace="alpha", target="yellow"):
            return handover_blocker(scenes, workspace, row, target)

        copy = derived(scene, moved)
        edited = derived(copy, moved | {"position_m": [.21, .1, .02]}, "base_scene")
        turned = derived(scene, {"rotation_deg": [0, 0, 20]})
        resized = derived(scene, {"scale": [1.05, 1, 1]})
        for row in (scene, copy, edited, turned, resized):
            self.assertIn("physics cuboid", blocker(row))
        self.assertIsNone(blocker(scene, target="arm"))
        index.write_text(json.dumps({"key": passed}))
        # A reconstruction with the same surface and another verdict says nothing about this one.
        for name in ("First", "Second", "Third"):
            twin, _ = scenes.library.save({"name": name, "objects": scene["objects"]}, workspace="alpha", reconstructed=scene["reconstructed"])
            (stored / "scenes" / (twin["id"] + ".json")).write_text(json.dumps({"key": failed}))
            self.assertIn("physics cuboid", blocker(derived(twin, moved)))
        for row in (scene, copy, edited):
            self.assertIsNone(blocker(row))
        for row in (turned, resized):
            self.assertIn("resized or turned", blocker(row))
        self.assertIn("not in this workspace", blocker(copy, workspace="other"))
        receipt = json.loads((stored / passed / "receipt.json").read_text())
        (stored / passed / "receipt.json").write_text(json.dumps(dict(receipt, origin="measured")))
        self.assertIn("has changed", blocker(copy))
        (stored / passed / "receipt.json").unlink()
        self.assertIn("not in this workspace", blocker(copy))
        index.write_text(json.dumps({"key": "../" + passed}))
        self.assertIn("Invalid reconstruction receipt", blocker(copy))

    def test_scoped_sources_and_frozen_native_plans(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scene_store = SceneStore(root)
            user = actor()
            def call(path, body):
                request = Request(root, path, "POST", body)
                request.headers["X-Dozo-Config"] = scene_store.revision()
                self.assertTrue(authorize(request, path, user, user["workspace"]))
                serve_scenes(request,path)
                self.assertIn(request.status, (200,201), request.body)
                return request
            result = call("/api/scenes/reconstructions", {"example":True})
            identity = result.body["scene"]["id"]
            tracks = json.loads((Path(__file__).resolve().parents[2] / "workbench/handbook/examples/world-transfer/sliding-tracks.json").read_bytes())
            fit = call("/api/scenes/worlds/physics-fit",tracks)
            scope = fit.resource_scope
            refs = options(root,scope)
            self.assertEqual([s["id"] for s in refs["scenes"]], [identity])
            calibration_id = fit.body["calibration_id"]
            self.assertEqual(refs["calibrations"][0]["calibration_id"],calibration_id)
            source = prepare(root,scope,identity,calibration_id)
            self.assertIn("yellow", source["reconstructed_meshes"])
            another = Request(root, "/api/scenes/worlds", "GET")
            self.assertTrue(authorize(another, another.path, actor(workspace="other"), "other"))
            self.assertEqual(options(root, another.resource_scope), {"scenes":[],"calibrations":[]})
            profile = json.loads((CONFIG_DIR/"robot_learning/policies/agentic_robotics/world_learning/world-learning.json").read_bytes())
            plan = {"scene":source["scene"],"target_id":"yellow","robot_id":"arm","settings":{}}
            (root/"reference-plan.json").write_text(json.dumps(plan))
            transfer = root/"transfer-input.json"
            transfer.write_text(json.dumps(source))
            commitment = commit(profile,plan,root,camera={"rgb_size_px":[320,240]})
            materialized = json.loads(write_plans(root).read_bytes())
            self.assertEqual(set(materialized["plans"]), {p["id"] for p in commitment["splits"]["integrated"]})
            for cousin in materialized["plans"].values():
                self.assertEqual(cousin["reconstructed_meshes"]["yellow"],source["reconstructed_meshes"]["yellow"])
            enlarged = json.loads(json.dumps(source))
            enlarged["reconstruction"]["objects"][0]["heldout"][0]["editor_proxy_iou"] = .66
            with self.assertRaisesRegex(ValueError, "physics cuboid"):
                sealed_cousins(plan, commitment, enlarged, enlarged["contact"]["observations"], enlarged["world_profile"],
                               calibration=enlarged["contact"]["fit"])
            # The launch refuses the same scene before it reserves the GPU.
            stored = scene_store.base / "reconstructions" / digest("alpha")
            receipt = enlarged["reconstruction"]
            (stored/digest(receipt)).mkdir()
            (stored/digest(receipt)/"receipt.json").write_text(json.dumps(receipt))
            (stored/"scenes"/(identity+".json")).write_text(json.dumps({"key":digest(receipt)}))
            with self.assertRaisesRegex(ValueError, "physics cuboid"):
                prepare(root,scope,identity,calibration_id)
            self.handover(scene_store, scene_store.get(identity), stored)
            source["contact"]["fit"]["sliding_friction"] = 0
            transfer.write_text(json.dumps(source))
            with self.assertRaisesRegex(ValueError,"changed"):
                write_plans(root)
