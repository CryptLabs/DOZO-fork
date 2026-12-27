"""Validate authored grasp selection, measured contact windows and open-jaw negative controls."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dozo.scenes import SceneStore, runtime
from dozo.scenes.grasp_evidence import HoldWindow, verify_control
from dozo.scenes.tasks import GraspYellowCube, SweepLeftReturn
from dozo.simulation.grasp_settings import grasp_result, hold_metrics
from dozo.simulation.recording import outcome


class GraspEvidenceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        scene = SceneStore(self.root).save({"name":"Target choice", "objects":[
            {"id": key,"asset_id": asset,"position_m":[x,0,0],"scale":[1,1,1],"rotation_deg":[0,0,0]}
            for key, asset, x in (("arm","roarm-m3",0),("a","cube",.25),("b","cube",.23))]})
        self.body = {"scene_id":scene["id"],"engine":"isaac","mode":"demonstrate","task_id":GraspYellowCube.id}
        self.plan = runtime.plan_run(self.root, {**self.body,"target_id":"a"})

    def test_visual_selector_identity_includes_provider_and_transport(self):
        from unittest.mock import patch
        from dozo.scenes.method_target import identity
        from dozo.robot_learning.policies.agentic_robotics.agentic_policy_base import (
            agentic_policy_providers, agentic_policy_transport,
        )
        original = identity("visual-target")["digest"]
        edited = self.root / "changed.py"
        edited.write_text("# New implementation")
        for module in (agentic_policy_providers, agentic_policy_transport):
            with patch.object(module, "__file__", str(edited)):
                self.assertNotEqual(identity("visual-target")["digest"], original)

    def test_target_decision_and_task_binding(self):
        for options in ({}, {"target_id":"missing"}, {"task_id":SweepLeftReturn.id,"target_id":"a"},
                        {"mode":"preview"},{"mode":"control","task_id":SweepLeftReturn.id}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                runtime.plan_run(self.root, {**self.body,**options})
        self.assertEqual(self.plan["target_id"],"a")
        self.assertEqual(self.plan["settings"]["physics_hz"], self.plan["grasp"]["isaac"]["physics_hz"])

    def test_complete_hold_matches_existing_simulation_scores_and_fields(self):
        # Synthetic evidence verifies the existing arithmetic independently of renderer or model behavior.
        for engine in ("isaac", "mujoco"):
            plan = runtime.plan_run(self.root, {**self.body, "engine": engine, "target_id": "a"})
            initial = .01
            for z, pads, table, status in ((.09, 2, False, "grasp_passed"), (.09, 1, False, "grasp_failed"),
                                          (.01, 2, False, "grasp_failed"), (.09, 2, True, "grasp_failed")):
                with self.subTest(engine=engine, z=z, pads=pads, table=table):
                    window = HoldWindow(plan, [initial, 0, True])
                    with self.assertRaisesRegex(ValueError, "incomplete"):
                        grasp_result(window.metrics())
                    for _ in range(window.window.maxlen // window.interval_steps):
                        window.extend([[z, pads, table]] * window.interval_steps)
                    steps = len(window.window)
                    lift = 1000 * (z - initial)
                    measured = [(lift, pads, table)] * steps
                    expected = dict(status=status, minimum_hold_lift_mm=lift, bilateral_hold_fraction=float(pads == 2),
                                    table_contact_steps=steps if table else 0, hold_steps=steps, hold_seconds=steps / window.hz)
                    self.assertEqual(grasp_result(window.metrics()), expected)
                    legacy = grasp_result(hold_metrics(plan["grasp"]["evaluation"], measured, steps * (1 / window.hz)))
                    self.assertEqual(legacy, dict(expected, hold_seconds=steps * (1 / window.hz)))
                    self.assertEqual(outcome(legacy), status)
                    self.assertNotIn("error", legacy)

    def test_each_native_step_in_full_window_counts(self):
        window = HoldWindow(self.plan,[.01,0,True])
        self.assertIsNone(window.metrics()["task_success"])
        samples = [[.09, 2, False]] * window.interval_steps
        for _ in range(self.plan["settings"]["fps"]):
            window.extend(samples)
        self.assertTrue(window.metrics()["task_success"])
        samples[-1] = [.09,2,True]
        window.extend(samples)
        self.assertFalse(window.metrics()["task_success"])
        with self.assertRaises(ValueError):
            window.extend(samples[:-1])
        with self.assertRaises(ValueError):
            HoldWindow(self.plan,[.01,0,False])

    def test_open_jaw_failure_rescored_and_cannot_be_promoted_to_pass(self):
        settings=self.plan["settings"]
        opened=self.plan["grasp"]["motion"]["open_jaw_rad"]
        settings["demo_frames"]=settings["fps"]
        window=HoldWindow(self.plan,[.01,0,True])
        rows=[]
        for i in range(settings["demo_frames"]):
            samples=[[.01,0,True]]*window.interval_steps
            window.extend(samples)
            rows.append(dict(frame=i,episode=settings["episodes"][0]["id"],target_joints_rad=[0]*5+[opened],
                action=[0]*6+[-1],target_id="a",grasp_initial=window.initial,grasp_samples=samples,
                state={"body_centers_m":{"a":[0,0,.01]}}))
        (self.root/"trace.jsonl").write_text("".join(json.dumps(r)+"\n" for r in rows))
        report=dict(frames=len(rows),task_id=GraspYellowCube.id,target_id="a",control="open_jaw",metrics=window.metrics())
        self.assertFalse(report["metrics"]["task_success"])
        verify_control(self.root,self.plan,report)
        report["metrics"]["task_success"]=True
        with self.assertRaisesRegex(ValueError,"native measurements"):
            verify_control(self.root,self.plan,report)
