from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dozo.scenes.evaluation_matrix import commit, report
from dozo.scenes.world_skills import matched_effect
from dozo.scenes.tasks import execution_contract, GraspYellowCube, SweepLeftReturn
from dozo.robot_learning.registry import methods


class PairedEvaluationTests(unittest.TestCase):
    def test_comment_change_keeps_the_evaluator_identity(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from dozo.scenes.evaluation_matrix import _source_digest
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "example.py"
            source.write_text('"Old"\ndef f():\n    "Doc"\n    return 42\n')
            before = _source_digest(source)
            source.write_text('# test\n"New"\ndef f():\n    "New"\n    return 42\n')
            self.assertEqual(before, _source_digest(source))
            source.write_text('def f():\n    return 43\n')
            self.assertNotEqual(before, _source_digest(source))

    def test_planned_denominator_includes_all_24_cells(self):
        worlds = ["reference", "v1", "v2"]
        family = {"id":"family", "scene_id":"fixed", "events":[], "task_id": GraspYellowCube.id,
                  "worlds":[{"id":w,"accepted":True} for w in worlds]}
        for w in worlds[1:]:
            family["events"].append({"event":"materialized", "receipt":{"world_id":w, "scene_id":w}})
        models = [{"checkpoint_id":"vla-"+x*32, "checkpoint_digest":x*64} for x in ("a","b")]
        matrix = commit(family, worlds, models, ["isaac","mujoco"],[4,5], False)
        family["events"].append({"event":"matrix", "receipt":matrix})
        for i in range(24):
            family["events"].append({"event":"evaluation_reserved","receipt":{"run_id":str(i),
                "matrix_cell":{"matrix_id":matrix["matrix_id"],"index":i}}})
            if i > 0:
                family["events"].append({"event":"evaluation","receipt":{"run_id":str(i),"task_success":None if i==1 else i%2==0}})
        stats = report(family,matrix["matrix_id"],lambda r:"interrupted" if r=="0" else "completed")
        self.assertEqual([stats[k] for k in ("planned","attempted","interrupted","scored","successes")],[24,24,1,22,11])

    def test_a_changed_verdict_or_backend_stops_a_new_matrix_and_leaves_a_stored_one(self):
        from dozo.data.integrity import digest_json
        from dozo.scenes import evaluation_matrix
        family = {"id":"family", "scene_id":"fixed", "events":[], "task_id": GraspYellowCube.id,
                  "worlds":[{"id":"reference","accepted":True}]}
        weights = {"checkpoint_id":"vla-"+"a"*32, "checkpoint_digest":"a"*64}
        current = commit(family, ["reference"], [weights], ["mujoco"], [4], False)
        # A matrix from an earlier release has no marker and covers the first four files only.
        original = evaluation_matrix.file_hash
        stored = {k:v for k,v in current.items() if k not in ("matrix_id","evaluator_schema")}
        stored["evaluator"] = digest_json([original(Path(evaluation_matrix.__file__).with_name(name))
                                           for name in ("tasks.py","grasp_evidence.py","policy_rollout.py","policy_artifacts.py")])
        stored["matrix_id"] = digest_json(stored)
        v2 = dict(current, evaluator_schema="dozo.scene.evaluator.v2",
                  evaluator=evaluation_matrix.evaluator_revision("dozo.scene.evaluator.v2"))
        v2.pop("matrix_id")
        v2["matrix_id"] = digest_json(v2)
        family["events"] = [{"event":"matrix","receipt":matrix} for matrix in (current, v2, stored)]

        def bind(matrix, changed):
            plan = {"settings":{"base_start_offset_rad":[0,0]}, "world_binding":{"world_id":"reference"}, "scene":{"id":"fixed"},
                    "engine":"mujoco", "checkpoint":{"id":weights["checkpoint_id"],"digest":weights["checkpoint_digest"]},
                    "grasp":{"scene":{"home_arm_rad":[0.]*5}}}
            method = "_source_digest" if matrix is current else "file_hash"
            original = getattr(evaluation_matrix, method)
            with patch.object(evaluation_matrix, method,
                              side_effect=lambda path: "0"*64 if str(path).endswith(changed) else original(path)):
                evaluation_matrix.bind_cell(family, plan, {"matrix_id":matrix["matrix_id"],"index":0})
            return plan["matrix_cell"]
        for matrix in (current, v2, stored):
            self.assertEqual(bind(matrix,"no file")["index"],0)
            with self.assertRaisesRegex(ValueError,"frozen matrix cell"):
                bind(matrix,"scenes/tasks.py")
        for name in ("simulation/grasp_settings.py","scenes/capture.py","scenes/world_camera.py",
                     "mujoco/authored_scene.py","mujoco/model.py","isaac/authored_scene.py","isaac/roarm_scene.py",
                     "isaac/scene_materials.py"):
            with self.subTest(changed=name):
                with self.assertRaisesRegex(ValueError,"frozen matrix cell"):
                    bind(current,name)
                self.assertEqual(bind(stored,name)["index"],0)

    def test_engine_backends_are_found_in_the_installed_layout(self):
        from dozo.scenes import evaluation_matrix
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root/"runtime").mkdir()
            with patch.object(evaluation_matrix, "PACKAGE_ROOT", root/"runtime"):
                self.assertEqual(evaluation_matrix.backend("mujoco") + evaluation_matrix.backend("isaac"),
                                 [root/"mujoco/authored_scene.py", root/"mujoco/model.py", root/"deploy/isaac/authored_scene.py",
                                  root/"deploy/isaac/roarm_scene.py", root/"deploy/isaac/scene_materials.py"])

    def test_handover_waits_for_the_precommitted_denominator(self):
        from dozo.scenes.evaluation_matrix import promotion
        ref = {"checkpoint_id":"m", "checkpoint_digest":"a"*64, "task_id":GraspYellowCube.id}
        cells = [dict(ref, world_id="held", scene_id="s", engine=e) for e in ("isaac","mujoco")]
        matrix_id = "b"*64
        matrix = {"event":"matrix", "receipt":{"matrix_id":matrix_id, "required_success_fraction":.5, "cells":cells}}
        family = {"events":[matrix]}
        for i in range(2):
            family["events"].append({"event":"evaluation_reserved","receipt":dict(cells[i], run_id=str(i),
                                    matrix_cell={"matrix_id":matrix_id,"index":i})})
        family["events"].append({"event":"evaluation","receipt":dict(cells[0],run_id="0",task_success=True,report_sha256="c"*64,
                                                                     evaluation_protocol="paired-world-v1")})
        seen = []
        self.assertIsNone(promotion(family,ref,seen.append))
        self.assertEqual(seen,[])
        family["events"].append({"event":"evaluation","receipt":dict(cells[1],run_id="1",task_success=False,report_sha256="d"*64,
                                                                     evaluation_protocol="paired-world-v1")})
        q = promotion(family,ref,seen.append)["qualification"]
        self.assertEqual((q["successes"],q["scored"],q["planned"]),(1,2,2))
        self.assertEqual(len(seen),2)
        matrix["receipt"]["required_success_fraction"]=1
        self.assertIsNone(promotion(family,ref,seen.append))

    def test_independent_card_comparison_matches_resets_and_budgets(self):
        plan={"splits":{"heldout":[{"id":"first"},{"id":"second"}]},"profile":{"repetitions":2}}
        treatment={**plan,"prior_skill":{"card_id":"prior","source_sha256":"b"*64}}
        freeze={"models":{"baseline":{"dataset_sha256":"a"*64},
                          "improved":{"expert_trials":["base","correction"]},"random_control":{"expert_trials":["base","random"]}}}
        control={"id":"control","trials":[dict(partition="heldout",model=m,world=w,repetition=i,metrics={"task_success":False})
                 for i in (0,1) for w in ("first","second") for m in ("improved","random_control")]}
        candidate=deepcopy(control)
        candidate["id"]="candidate"
        def effect():
            return matched_effect(candidate,control,treatment,plan,freeze,freeze)
        self.assertEqual(effect()["paired_success_difference"],0)
        candidate["trials"][0]["metrics"]["task_success"]=True
        self.assertEqual(effect()["paired_success_difference"],.25)
        candidate["trials"].pop(0)
        with self.assertRaisesRegex(ValueError,"incomplete"):
            effect()

    def test_capabilities_match_native_executor_and_station(self):
        registered = methods()
        for task in (SweepLeftReturn,GraspYellowCube):
            spec=execution_contract(registered["openvla"],task.id)
            self.assertEqual(spec["engines"],["isaac","mujoco"])
            self.assertEqual(spec["station"],task is GraspYellowCube)
        trajectory=execution_contract(registered["world_learning"],GraspYellowCube.id)
        self.assertEqual(trajectory["engines"],["mujoco"])
        self.assertFalse(trajectory["station"])
        dynamics=next(s for s in registered.values() if s["interface"]=="state_dynamics_v1")
        self.assertEqual(execution_contract(dynamics)["executor"],"offline_prediction")
        from dozo.scenes.policy_registry import eligibility
        self.assertEqual(eligibility({"kind":"dynamics"})["contract"]["executor"],"offline_prediction")
        self.assertFalse(eligibility({"kind":"foundation","model_id":"unknown"})["compatible"])
