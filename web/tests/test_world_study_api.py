"""Exercise the HTTP ownership boundary, frozen trial evidence and process admission."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from io import BytesIO

import numpy as np
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_workspace_scope import Request, actor
from dozo.core.records import write_json
from dozo.scenes import SceneStore, world_study_jobs as jobs
from dozo.scenes.world_studies import publish, studies
from dozo.robot_learning.policies.agentic_robotics.world_learning.world_learning_protocol import commit, digest
from resource_catalog import ResourceCatalog
from scene_api import serve_scenes
from workspace_scope import authorize
from world_study_api import BASE


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


NATIVE = {"scene":{"id":"native-reference"}, "settings":{"physics_hz":100, "fps":10},
          "grasp":{"motion":{"hold_seconds":1.0},
                   "evaluation":{"min_lift_mm":50., "max_table_contact_steps":0, "min_bilateral_fraction":.95}}}


def fixture(folder, plan=NATIVE):
    folder.mkdir()
    cfg = dict(seed=3, base_examples=1, development_layouts=1, corrective_examples=1,
               heldout_layouts=1, integrated_layouts=1, repetitions=1)
    write_json(folder / "reference-plan.json", plan)
    write_json(folder / "world-learning.json", cfg)
    split = commit(cfg, plan, folder)
    models = {}
    for model in ("baseline", "improved", "random_control"):
        h = put(folder / (model + ".npz"), model.encode())
        dataset = put(folder / (model + "-demonstrations.npz"), (model+" dataset").encode())
        models[model] = dict(file=model+".npz", sha256=h, dataset_sha256=dataset)
    skill = dict(description="Acquire a corrective observation of the miss.", applicability="Stationary cube.",
                 development_passed=1, development_total=1, qualified=True, checkpoint_sha256=models["improved"]["sha256"])
    fields = dict(models=models, commitment_sha256=split["sha256"], skill=skill, agent={"diagnosis":"Missed cuboid."})
    write_json(folder / "freeze.json", fields)
    fingerprint = hashlib.sha256((folder / "freeze.json").read_bytes()).hexdigest()
    write_json(folder / "heldout-reserved.json", dict(freeze_sha256=fingerprint, layouts=split["splits"]["heldout"]))
    trials = []
    for part in ("development", "heldout"):
        for model in (models if part == "heldout" else ("baseline","improved")):
            case = f"{part}-000"
            rel = f"trials/{part}/{model}/{case}-0"
            trial = dict(folder=rel, partition=part, world=case, repetition=0, model=model,
                         checkpoint_sha256=models[model]["sha256"], replay=rel+"/replay.mp4")
            for field,ext in (("replay","mp4"), ("trace","npz"), ("native_scene","xml")):
                path = ("scene" if field == "native_scene" else field) + "." + ext
                trial[field+"_sha256"] = put(folder/rel/path, (field+case+model).encode())
            success = model != "baseline"
            rows = np.empty((10,10,3))
            rows[:] = [0.125,2,0] if success else [0,0,1]
            stream = BytesIO()
            np.savez(stream,native_hold_samples=rows,initial_grasp_sample=np.array([0.,0,1.]))
            trial["trace_sha256"] = put(folder/rel/"trace.npz",stream.getvalue())
            trial["metrics"] = dict(task_success=success,minimum_hold_lift_mm=125. if success else 0.,
                                    hold_seconds=1.,hold_steps=100,bilateral_hold_fraction=float(success),
                                    table_contact_steps=0 if success else 100)
            write_json(folder / rel / "result.json", trial)
            trials.append(trial)
    receipt = dict(schema="dozo.world-learning.study.v1", trials=trials, freeze_sha256=fingerprint,
                   partitions_completed=["heldout"], **fields)
    write_json(folder / "results.json", receipt)
    return receipt


class WorldStudyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.alice = actor()
        self.viewer = actor("v", "alpha", "viewer")
        self.bob = actor("bob","beta")
        self.catalog = ResourceCatalog(self.root)
        self.run = "scene-run-" + "1"*32
        self.scene = "scene-" + "2"*64
        for kind, key in (("scene",self.scene),("scene-run",self.run)):
            self.catalog.record(kind,key,"alpha","alice")

    def request(self, principal, url, body=None):
        request = Request(self.root,url,"GET" if body is None else "POST",b"" if body is None else body)
        request.headers["X-Dozo-Config"] = SceneStore(self.root).revision()
        if authorize(request,url,principal,principal["workspace"]):
            serve_scenes(request,url)
        return request

    def test_unreadable_campaign_is_scoped_by_its_pinned_sources(self):
        run, scene = "scene-run-" + "3"*32, "scene-" + "4"*64
        self.catalog.record("scene-run", run, "beta", "bob")
        self.catalog.record("scene", scene, "beta", "bob")
        for i in range(3):
            identity = f"campaign-{i:032x}"
            folder = jobs.directory(self.root) / identity
            folder.mkdir(parents=True)
            item = dict(id=identity, workspace="alpha", scene_id=self.scene, recording=self.run, state="completed", created=i)
            if i < 2:
                write_json(folder / "job.json", item)
            else:
                item.update(workspace="beta", recording=run, scene_id=scene)
                write_json(folder / "sources.json", jobs._sources(item, identity))
                (folder / "job.json").write_text('{"sensitive":"payload"')
        with self.assertLogs(jobs.__name__, level="WARNING") as logs:
            alpha, beta = self.request(self.alice, BASE), self.request(self.bob, BASE)
            self.assertEqual((alpha.status, beta.status), (200, 200))
            self.assertEqual([j["created"] for j in alpha.body["jobs"]], [1, 0])
            self.assertEqual([j["state"] for j in beta.body["jobs"]], ["unreadable"])
            self.catalog.change("scene-run", run, "archive", user="bob", workspace="beta")
            self.assertEqual(self.request(self.bob, BASE).body["jobs"], [])
            (folder / "sources.json").unlink()
            self.assertEqual(self.request(self.bob, BASE).body["jobs"], [])
            admin = self.request(actor("admin", "legacy", admin=True), BASE)
            self.assertEqual([j["state"] for j in admin.body["jobs"]], ["unreadable"])
        self.assertIn(identity, str(logs.output))
        self.assertNotIn("payload", str(logs.output))

    def test_registry_idempotency_private_assets_and_grants(self):
        source = self.root/"native"
        fixture(source)
        key = publish(self.root,"alpha",source,"Frozen",scene_id=self.scene,source_run=self.run)
        self.assertEqual(key,publish(self.root,"alpha",source,"Same",scene_id=self.scene,source_run=self.run))
        self.assertEqual(len(self.request(self.viewer,BASE).body["studies"]),1)
        self.assertEqual(self.request(self.bob,BASE).body["studies"],[])
        detail = self.request(self.alice,BASE+"/"+key).body
        self.assertEqual(detail["scores"]["heldout"]["baseline"],dict(passed=0,total=1))
        self.assertEqual(detail["card"]["status"],"verified")
        asset = detail["trials"][-1]["native_scene"]
        self.assertEqual(self.request(self.bob,BASE+"/"+key+"/"+asset).status,404)
        result = self.request(self.viewer,BASE+"/"+key+"/"+asset)
        self.assertEqual(result.status,200)
        self.assertEqual(hashlib.sha256(result.wfile.getvalue()).hexdigest(),asset.split(".")[0])
        alternate = publish(self.root,"alpha",source,"Different grant",scene_id=self.scene,
                            source_run=self.run,transfer_scene_id="scene-"+"f"*64)
        self.assertNotEqual(alternate,key)
        self.assertEqual(self.request(self.viewer,BASE+"/"+alternate).status,404)
        self.assertEqual(self.request(self.viewer,BASE+"/jobs",{"run_id":self.run}).status,403)

    def test_publisher_rejects_partial_duplicate_changed_or_unbound_trial(self):
        folder = self.root/"evidence"
        r = fixture(folder)
        for trial_rows in (r["trials"][:-1], r["trials"]+[r["trials"][0]]):
            write_json(folder/"results.json",dict(r,trials=trial_rows))
            with self.assertRaisesRegex(ValueError,"every precommitted trial"):
                publish(self.root,"alpha",folder,"Incomplete")
        write_json(folder/"results.json",r)
        trial = r["trials"][-1]
        trial["metrics"]["minimum_hold_lift_mm"] += 1
        write_json(folder/trial["folder"]/"result.json",trial)
        write_json(folder/"results.json",r)
        with self.assertRaisesRegex(ValueError,"native contact trace"):
            publish(self.root,"alpha",folder,"Changed measurement")
        (folder/trial["replay"]).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"differs from the frozen study"):
            publish(self.root,"alpha",folder,"Changed bytes")
        self.assertEqual(studies(self.root,"alpha"),[])

    def recording(self, **fields):
        native = self.root / "var/dozo/scenes/runs" / self.run
        native.mkdir(parents=True)
        task = jobs.GraspYellowCube.id
        plan = {**dict(engine="mujoco",mode="demonstrate",scene={"id":self.scene},settings={"task_id":task}),**fields}
        write_json(native/"plan.json",plan)
        write_json(native/"job.json",dict(id=self.run,state="completed",mode="demonstrate",engine="mujoco",
                                         task_id=task,scene_id=self.scene,plan_digest=digest(plan)))
        (self.root/"logs").mkdir(exist_ok=True)
        for path in ("bin/codex",".mujoco-venv/bin/python",".openvla-venv/bin/python"):
            put(self.root/path,b"placeholder")
        return plan

    def launch_study(self, expected=202, **choice):
        """Launch, stop the worker at once, then commit and score the study as its stages would."""
        real_popen = subprocess.Popen
        with patch.object(jobs.gpu_devices,"inventory",return_value=[dict(index=0,uuid="GPU-123",ready=True)]), patch.object(
                jobs.subprocess,"run",return_value=subprocess.CompletedProcess([],0)), patch.object(
                jobs.subprocess,"Popen",side_effect=lambda args, **kwargs: real_popen([sys.executable,"-c","pass"], **kwargs)):
            reply = self.request(self.alice,BASE+"/jobs",dict(run_id=self.run,**choice))
        self.assertEqual(reply.status,expected,reply.body)
        if expected != 202:
            return reply.body["error"]
        folder = jobs.directory(self.root)/reply.body["id"]
        while jobs.status(folder)["state"] != "interrupted":
            time.sleep(.01)
        record = commit(json.loads((folder/"world-learning.json").read_bytes()),json.loads((folder/"reference-plan.json").read_bytes()),folder,
                        camera={"rgb_size_px":[320,240]})
        return folder, reply.body, record

    def test_launch_uses_worker_locks_even_if_an_old_job_is_broken(self):
        self.recording()
        folder = jobs.directory(self.root) / ("campaign-" + "a"*32)
        folder.mkdir(parents=True)
        (folder / "job.json").write_bytes(b"{")
        with (folder / "worker.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("already running", self.launch_study(409))
        self.launch_study()
        self.assertEqual((folder / "job.json").read_bytes(), b"{")

    def test_campaign_rechecks_grants_after_preflight(self):
        self.recording()

        def archive(*args, **kwargs):
            self.catalog.change("scene-run", self.run, "archive", user="alice", workspace="alpha")
            return subprocess.CompletedProcess([], 0)

        gpu = dict(index=0, uuid="GPU-123", ready=True)
        with patch.object(jobs.gpu_devices, "inventory", return_value=[gpu]), \
                patch.object(jobs.subprocess, "run", side_effect=archive), patch.object(jobs.subprocess, "Popen") as start:
            reply = self.request(self.alice, BASE+"/jobs", {"run_id": self.run})
            self.assertEqual(reply.status, 404, reply.body)
            start.assert_not_called()
        self.assertEqual(list(jobs.directory(self.root).glob("campaign-*")), [])

    def test_campaign_cancel_rechecks_sources_under_authority_lock(self):
        from contextlib import contextmanager

        @contextmanager
        def archive(_handler):
            self.catalog.change("scene", self.scene, "archive", user="alice", workspace="alpha")
            yield

        folder = jobs.directory(self.root) / ("campaign-" + "a"*32)
        folder.mkdir(parents=True)
        write_json(folder / "job.json", dict(id=folder.name, state="running", workspace="alpha",
                                             recording=self.run, scene_id=self.scene))
        with (folder / "worker.lock").open("a") as lock, patch("world_study_api.ownership_write", archive):
            fcntl.flock(lock, fcntl.LOCK_EX)
            reply = self.request(self.alice, BASE+"/jobs/"+folder.name+"/cancel", {})
            self.assertEqual(reply.status, 404, reply.body)
            self.assertFalse((folder / "cancel").exists())

    def test_a_study_waits_out_a_status_poll_but_not_another_run(self):
        self.recording()
        poll = (self.root / "logs/simulation-gpu.lock").open("a")
        self.addCleanup(poll.close)
        fcntl.flock(poll, fcntl.LOCK_SH)
        self.assertIn("reserved by another run", self.launch_study(409))
        clock = SimpleNamespace(monotonic=time.monotonic, sleep=lambda seconds: poll.close())
        with patch.object(jobs.gpu_devices, "time", clock):
            self.launch_study()

    def test_card_study_reuses_the_layouts_of_its_control(self):
        from dozo.scenes.world_skills import matched_effect
        plan = self.recording()
        fixture(self.root/"native")
        prior = publish(self.root,"alpha",self.root/"native","Source of the card",scene_id=self.scene)

        folder, job, plain = self.launch_study()
        self.assertNotIn("control_study",job)
        self.assertIn("finished or running",self.launch_study(400,skill_study=prior,control_study=folder.name))
        write_json(folder/"job.json",dict(job,state="completed"))
        self.assertIn("no-card",self.launch_study(400,control_study=folder.name))
        card_folder, card_job, carded = self.launch_study(skill_study=prior,control_study=folder.name)
        self.assertEqual(card_job["control_study"],folder.name)
        self.assertEqual((carded["profile"],carded["splits"]),(plain["profile"],plain["splits"]))
        rows = [dict(partition="heldout",model=m,world=w["id"],repetition=r,metrics=dict(task_success=m=="improved"))
                for m in ("improved","random_control") for w in plain["splits"]["heldout"] for r in range(plain["profile"]["repetitions"])]
        frozen = dict(models={m:dict(dataset_sha256="base",expert_trials=["one"]) for m in ("baseline","improved","random_control")})
        effect = matched_effect(dict(id="card",trials=rows),dict(id="control",trials=rows),carded,plain,frozen,frozen)
        self.assertEqual(effect["paired_success_difference"],0.0)

        write_json(card_folder/"job.json",dict(card_job,state="completed"))
        self.assertIn("without a prior card",self.launch_study(400,skill_study=prior,control_study=card_folder.name))
        write_json(folder/"reference-plan.json",dict(plan,scene={"id":"another"}))
        self.assertIn("same demonstration",self.launch_study(400,skill_study=prior,control_study=folder.name))
        published = studies(self.root,"alpha",prior)
        self.assertIn("same demonstration",self.launch_study(400,skill_study=prior,control_study=published["id"]))
        self.assertIn("control study",self.launch_study(400,skill_study=prior,control_study="campaign-1"))
        write_json(folder/"job.json",dict(job,state="completed",workspace="beta"))
        for unknown in (folder.name,"campaign-"+"e"*32,"study-"+"e"*64):
            self.launch_study(404,skill_study=prior,control_study=unknown)

    def test_card_study_repeats_a_published_control(self):
        """The page offers published studies only. This control has no schema, like a study of the first version."""
        plan = self.recording(settings=dict(task_id=jobs.GraspYellowCube.id,**NATIVE["settings"]),grasp=NATIVE["grasp"])
        fixture(self.root/"native",plan)
        control = publish(self.root,"alpha",self.root/"native","Control",source_run=self.run,scene_id=self.scene)
        hidden = publish(self.root,"alpha",self.root/"native","Hidden",source_run="scene-run-"+"9"*32,scene_id=self.scene)
        _, _, carded = self.launch_study(skill_study=control,control_study=control)
        registered = json.loads((self.root/"native/commitment.json").read_bytes())
        self.assertEqual({k:v for k,v in carded.items() if k not in ("sha256","prior_skill")},
                         {k:v for k,v in registered.items() if k != "sha256"})
        self.launch_study(404,skill_study=control,control_study=hidden)
        # The list says which studies reused a card. The page offers only the others as a control.
        write_json(self.root/"native/prior-skill.json",{})
        reused = publish(self.root,"alpha",self.root/"native","Reused a card",source_run=self.run,scene_id=self.scene)
        rows = {row["id"]:row["prior_card"] for row in self.request(self.alice,BASE).body["studies"]}
        self.assertEqual((rows[control],rows[reused]),(False,True))
        # A changed commitment is refused before the compute is spent.
        commitment = self.root/"var/dozo/world-studies"/control/studies(self.root,"alpha",control)["supporting"]["commitment.json"]
        changed = json.loads(commitment.read_bytes())
        changed["profile"]["seed"] += 1
        commitment.unlink()
        write_json(commitment,changed)
        self.assertIn("commitment.json of this study has changed",self.launch_study(400,skill_study=control,control_study=control))

    def test_lease_busy_missing_auth_and_worker_receives_same_locked_descriptor(self):
        self.recording()
        gpu = dict(index=0,uuid="GPU-123",ready=True)
        self.assertEqual(self.request(self.alice,BASE+"/jobs",{"run_id":self.run,"transfer":{}}).status,400)
        with (self.root/"logs/simulation-gpu.lock").open("a") as occupied:
            fcntl.flock(occupied, fcntl.LOCK_EX)
            self.assertEqual(self.request(self.alice,BASE+"/jobs",{"run_id":self.run}).status,409)
        real_popen = subprocess.Popen
        def fake_popen(args, **kwargs):
            owner, lease = kwargs["pass_fds"]
            self.assertEqual([str(owner),str(lease)],args[-2:])
            self.assertEqual(kwargs["env"]["CUDA_VISIBLE_DEVICES"],gpu["uuid"])
            with (self.root/"logs/simulation-gpu.lock").open("a") as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other,fcntl.LOCK_EX | fcntl.LOCK_NB)
            return real_popen([sys.executable,"-c","pass"], **kwargs)
        with patch.object(jobs.gpu_devices,"inventory",return_value=[gpu]), patch.object(
                jobs.subprocess,"run",return_value=subprocess.CompletedProcess([],1)):
            denied = self.request(self.alice,BASE+"/jobs",{"run_id":self.run})
            self.assertEqual(denied.status,400)
            self.assertIn("Sign in",denied.body["error"])
        with patch.object(jobs.gpu_devices,"inventory",return_value=[gpu]), patch.object(
                jobs.subprocess,"run",return_value=subprocess.CompletedProcess([],0)), patch.object(
                jobs.subprocess,"Popen",side_effect=fake_popen):
            launched = self.request(self.alice,BASE+"/jobs",{"run_id":self.run})
        self.assertEqual(launched.status,202,launched.body)
        folder = jobs.directory(self.root)/launched.body["id"]
        for _ in range(100):
            if jobs.status(folder)["state"] == "interrupted":
                break
            time.sleep(.01)
        self.assertEqual(jobs.status(folder)["state"],"interrupted")
        self.assertEqual(self.request(self.bob,BASE+"/jobs/"+folder.name+"/cancel",{}).status,404)

    def test_cancelled_stage_releases_lease_and_preserves_job(self):
        key = "campaign-"+"a"*32
        folder = jobs.directory(self.root)/key
        folder.mkdir(parents=True)
        worker = self.root/".mujoco-venv/bin/python"
        put(worker,b"#!/bin/sh\nexec sleep 60\n")
        worker.chmod(0o700)
        job = dict(id=key,state="starting",deadline=time.time()+20,workspace="alpha",scene_id=self.scene,
                   recording=self.run,created=time.time())
        write_json(folder/"job.json",job)
        (self.root/"logs").mkdir(exist_ok=True)
        lease_path = self.root/"logs/simulation-gpu.lock"
        with (folder/"worker.lock").open("a") as lock, lease_path.open("a") as lease:
            for handle in (lock,lease):
                fcntl.flock(handle,fcntl.LOCK_EX)
            thread = threading.Thread(target=jobs.supervise,args=(self.root,key,os.dup(lock.fileno()),os.dup(lease.fileno())))
            thread.start()
            time.sleep(.15)
            self.assertEqual(self.request(self.bob,BASE+"/jobs/"+key+"/cancel",{}).status,404)
            self.assertEqual(self.request(self.alice,BASE+"/jobs/"+key+"/cancel",{}).status,200)
            thread.join(8)
            self.assertFalse(thread.is_alive())
        self.assertEqual(jobs.status(folder)["state"],"cancelled")
        with lease_path.open("a") as available:
            fcntl.flock(available,fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_children_of_a_killed_stage_leader_are_stopped(self):
        """The leader dies alone, as after an out-of-memory kill, and leaves a learner on the GPU."""
        key = "campaign-"+"b"*32
        folder = jobs.directory(self.root)/key
        folder.mkdir(parents=True)
        child = self.root/"child"
        worker = self.root/".mujoco-venv/bin/python"
        put(worker,f"#!/bin/sh\n(trap '' TERM; echo ready > '{child}'; while :; do sleep .05; done) &\n"
                   f"while [ ! -s '{child}' ]; do sleep .05; done\necho $! > '{child}'\nkill -9 $$\n".encode())
        worker.chmod(0o700)
        write_json(folder/"job.json",dict(id=key,state="starting",deadline=time.time()+20,workspace="alpha",
                                         scene_id=self.scene,recording=self.run,created=time.time()))
        (self.root/"logs").mkdir(exist_ok=True)
        with (folder/"worker.lock").open("a") as lock, (self.root/"logs/simulation-gpu.lock").open("a") as lease:
            jobs.supervise(self.root,key,os.dup(lock.fileno()),os.dup(lease.fileno()))
        item = json.loads((folder/"job.json").read_bytes())
        self.assertEqual((item["state"],item["message"]),("failed","The commit stage exited with status -9."))
        pid = int(child.read_text())
        self.addCleanup(lambda: subprocess.run(["kill","-9",str(pid)],capture_output=True))
        for _ in range(40):
            alive = subprocess.run(["ps","-o","stat=","-p",str(pid)],capture_output=True,text=True).stdout.strip()
            if not alive or alive.startswith("Z"):
                break
            time.sleep(.05)
        else:
            self.fail("The child of the dead stage is still running.")

    def test_a_stage_group_is_signalled_only_while_its_leader_is_unreaped(self):
        """Publishing can fail long after the last stage has ended, when its PID may belong to another process."""
        key = "campaign-"+"c"*32
        folder = jobs.directory(self.root)/key
        folder.mkdir(parents=True)
        worker = self.root/".mujoco-venv/bin/python"
        stages = self.root/"stages"
        put(worker,f"#!/bin/sh\necho $3 >> '{stages}'\n".encode())
        worker.chmod(0o700)
        write_json(folder/"job.json",dict(id=key,state="starting",deadline=time.time()+20,workspace="alpha",
                                         scene_id=self.scene,recording=self.run,created=time.time()))
        (self.root/"logs").mkdir(exist_ok=True)
        # Only the independent guards may signal their unreaped children. The supervisor
        # must never send a late signal to a stage group, even when publication fails.
        with (folder/"worker.lock").open("a") as lock, (self.root/"logs/simulation-gpu.lock").open("a") as lease, \
                patch.object(jobs.os, "killpg", side_effect=AssertionError("late signal")), \
                patch.object(jobs,"publish",side_effect=OSError(28,"No space left on device")):
            jobs.supervise(self.root,key,os.dup(lock.fileno()),os.dup(lease.fileno()))
        item = json.loads((folder/"job.json").read_bytes())
        self.assertEqual(stages.read_text().splitlines(), ["commit", "develop", "heldout"])
        self.assertEqual(item["state"], "failed")
        self.assertIn("No space left",item["message"])

    def test_killed_supervisor_stops_the_stage(self):
        key = "campaign-"+"d"*32
        folder = jobs.directory(self.root)/key
        folder.mkdir(parents=True)
        pid = folder / "stage.pid"
        worker = self.root/".mujoco-venv/bin/python"
        put(worker, f"#!/bin/sh\necho $$ > '{pid}'\nexec sleep 30\n".encode())
        worker.chmod(0o700)
        write_json(folder/"job.json", dict(id=key, state="starting", deadline=time.time()+20, workspace="alpha",
                                           scene_id=self.scene, recording=self.run, created=time.time()))
        lease_path = self.root/"logs/simulation-gpu.lock"
        lease_path.parent.mkdir(exist_ok=True)
        with (folder/"worker.lock").open("a") as lock, lease_path.open("a") as lease:
            for handle in (lock, lease):
                fcntl.flock(handle, fcntl.LOCK_EX)
            fds = lock.fileno(), lease.fileno()
            supervisor = subprocess.Popen([sys.executable, "-m", jobs.__name__, self.root, key, *map(str, fds)],
                                          pass_fds=fds, cwd=jobs.PACKAGE_ROOT)
            try:
                stop = time.monotonic() + 5
                while not pid.exists() or not pid.stat().st_size:
                    self.assertIsNone(supervisor.poll())
                    self.assertLess(time.monotonic(), stop)
                    time.sleep(.03)
            finally:
                supervisor.kill()
                supervisor.wait(timeout=5)
        stop = time.monotonic() + 15
        with lease_path.open("a") as lease:
            while True:
                try:
                    fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    self.assertLess(time.monotonic(), stop)
                    time.sleep(.05)
        state = subprocess.run(["ps", "-o", "stat=", "-p", pid.read_text().strip()],
                               capture_output=True, text=True).stdout.strip()
        self.assertTrue(not state or state.startswith("Z"))
