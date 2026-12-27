"""Scene admission, owner leases and the simulation-to-demonstration artifact boundary."""
import os
import fcntl
import hashlib
from io import BytesIO
import json
import shutil
import sys
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from dozo.core.records import file_hash
from dozo.data.integrity import IntegrityError
from dozo.core.research_config import ConfigChanged
from dozo.scenes import SceneStore, runtime


def placement(id,asset):
    return dict(id=id,asset_id=asset,position_m=[0,0,0],rotation_deg=[0,0,0],scale=[1,1,1])


class SceneRunTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.store=SceneStore(self.root)
        self.scene=self.store.save(dict(name='Single arm',objects=[placement('right','roarm-m3')]))
        self.body=dict(scene_id=self.scene['id'],engine='isaac',mode='demonstrate')
        # The cards of the host that runs the tests must not decide the outcome.
        cards=patch.object(runtime.gpu_devices,'inventory',return_value=[])
        cards.start()
        self.addCleanup(cards.stop)

    def test_isaac_uses_addressed_installation_paths(self):
        with patch.object(runtime.subprocess,"Popen"), patch.object(runtime.gpu_devices,"inventory",return_value=[]):
            job=runtime.launch(self.root,{**self.body,"mode":"preview"},lambda **kw: {"ready":True})
        folder=runtime.run_folder(self.root,job["id"])
        with patch.object(runtime.subprocess,"run") as process, patch.object(runtime,"finish",return_value=None), \
             patch.object(runtime,"sealed_outputs",return_value={"report":"a"*64}):
            runtime.worker(self.root,job["id"],())
        cmd=process.call_args.args[0]
        self.assertEqual(cmd,[self.root/"bin/dozo-container",self.root.resolve()/"deploy/isaac/authored_scene.py",folder.resolve()])

    def test_empty_and_robot_admission(self):
        empty=self.store.save(dict(name='Blank',objects=[]))
        plan=runtime.plan_run(self.root,{**self.body,'scene_id':empty['id'],'mode':'preview'})
        self.assertEqual(plan['scene']['objects'],[])
        with self.assertRaisesRegex(ValueError,'Add a robot'):
            runtime.plan_run(self.root,{**self.body,'scene_id':empty['id']})
        with self.assertRaisesRegex(ValueError,'Select an articulated'):
            runtime.plan_run(self.root,{**self.body,'robot_id':'absent'})
        self.assertEqual(runtime.plan_run(self.root,self.body)['robot_id'],'right')

    def test_explicit_software_rendering_needs_no_gpu_and_egl_remains_exclusive(self):
        from dozo.training import gpu_devices
        body = {**self.body, "engine": "mujoco", "mode": "preview"}
        with gpu_devices.reservation(self.root, ["GPU-other"]), patch.dict(os.environ, {"MUJOCO_GL": "osmesa"}), \
             patch("dozo.scenes.runtime.subprocess.Popen") as popen:
            job = runtime.launch(self.root, body, lambda **_: self.fail("CPU renderer requested a GPU"))
            plan = runtime.read(runtime.run_folder(self.root, job["id"]) / "plan.json")
            self.assertEqual(plan["resources"]["gpu_uuids"], [])
            self.assertFalse(plan["resources"]["exclusive_host_gpu"])
            popen.assert_called_once()
            with patch.dict(os.environ, {"MUJOCO_GL": "egl"}), self.assertRaises(ConfigChanged):
                runtime.launch(self.root, body, lambda **_: {"ready": True})

    def test_gpu_lease_excludes_simulation_and_training(self):
        (self.root/'logs').mkdir()
        with (self.root/'logs/simulation-gpu.lock').open('a') as occupied:
            fcntl.flock(occupied,fcntl.LOCK_EX)
            with self.assertRaisesRegex(ConfigChanged,'reserved'):
                runtime.launch(self.root,self.body,lambda **_:dict(ready=True))
        with self.assertRaisesRegex(ConfigChanged,'external job'):
            runtime.launch(self.root,self.body,lambda **_:dict(ready=False,message='external job'))
        self.assertEqual(runtime.list_runs(self.root),[])

    def test_missing_worker_cannot_publish_training_artifacts(self):
        with patch.object(runtime.subprocess,'Popen'):
            job=runtime.launch(self.root,self.body,lambda **_:dict(ready=True))
        self.assertEqual(job['state'],'interrupted')
        self.assertIsNone(job['demonstrations'])
        self.assertIsNone(job['replay'])
        self.assertEqual(len(runtime.list_runs(self.root)),1)
        with self.assertRaises(KeyError):
            runtime.run_folder(self.root,'../elsewhere')

    def recorded(self, digit, **changes):
        folder = runtime.run_folder(self.root, 'scene-run-' + digit*32)
        folder.mkdir(parents=True)
        runtime.write(folder / 'job.json', dict(id=folder.name, state='completed', stage='Completed', engine='mujoco',
            mode='preview', scene_id=self.scene['id'], created_at=int(digit), updated_at=int(digit), error=None, **changes))
        return folder

    def test_run_list_reads_an_ended_run_again_only_after_its_record_changed(self):
        ended, active, removed = [self.recorded(digit) for digit in '123']
        runtime.write(active / 'job.json', dict(runtime.read(active / 'job.json'), state='running'))
        lease = (active / 'owner.lock').open('a')
        self.addCleanup(lease.close)
        fcntl.flock(lease, fcntl.LOCK_EX)
        first = runtime.list_runs(self.root)
        self.assertEqual([row['state'] for row in first], ['completed', 'running', 'completed'])
        first[0]['state'] = 'edited by the caller'
        with patch.object(runtime, 'status', wraps=runtime.status) as status:
            # A list for another workspace neither returns nor forgets the runs it may not see.
            self.assertEqual(runtime.list_runs(self.root, lambda key: False), [])
            self.assertEqual([row['state'] for row in runtime.list_runs(self.root)], ['completed', 'running', 'completed'])
            self.assertEqual([call.args[0].name for call in status.call_args_list], [active.name])
            status.reset_mock()
            runtime.write(ended / 'job.json', dict(runtime.read(ended / 'job.json'), stage='Reviewed'))
            shutil.rmtree(removed)
            self.assertEqual([row['stage'] for row in runtime.list_runs(self.root)], ['Completed', 'Reviewed'])
            self.assertEqual({call.args[0].name for call in status.call_args_list}, {ended.name, active.name})
        self.assertNotIn(removed.name, runtime._ENDED[self.root / 'var/dozo/scenes/runs'])

    def test_run_list_survives_damaged_records(self):
        folders = [self.recorded(digit) for digit in '12345']
        for folder, content in zip(folders[1:], ('', '{}', '[]', json.dumps(dict(id=folders[4].name, state='completed')))):
            (folder / 'job.json').write_text(content)
        rows = runtime.list_runs(self.root, lambda key: True)
        self.assertEqual({row['id'] for row in rows}, {folder.name for folder in folders})
        states = {row['id']: row['state'] for row in rows}
        self.assertEqual(states.pop(folders[0].name), 'completed')
        self.assertEqual(set(states.values()), {'unreadable'})
        # Without a workspace nobody is known to own the damaged run, so it is only logged.
        with self.assertLogs(level='WARNING') as log:
            self.assertEqual([row['id'] for row in runtime.list_runs(self.root)], [folders[0].name])
        self.assertEqual(len(log.output), 4)
        with self.assertRaises(runtime.IntegrityError):
            runtime.status(folders[2])
        # A repaired record is read again.
        runtime.write(folders[1] / 'job.json', dict(runtime.read(folders[0] / 'job.json'), id=folders[1].name))
        self.assertEqual(len(runtime.list_runs(self.root, lambda key: key == folders[1].name)), 1)
        self.assertEqual(runtime.list_runs(self.root, lambda key: key == folders[1].name)[0]['state'], 'completed')

    def test_grasp_episode_measurements_are_projected_only_for_the_recorded_task(self):
        from dozo.scenes.tasks import GraspYellowCube, SweepLeftReturn
        manifest = self.root / 'demonstrations.json'
        metrics = dict(task_success=False, minimum_hold_lift_mm=0.0, bilateral_hold_fraction=0.1,
                       table_contact_steps=12, hold_seconds=1.0)
        episode = dict(id='episode_000', file='episodes/episode_000.npz', frames=2,
                       sha256='a'*64, split='train', **metrics)
        scene_id = self.scene['id']
        runtime.write(manifest, dict(scene_id=scene_id, scene_revision=scene_id[6:],
                                     task_id=GraspYellowCube.id, episodes=[episode]))
        job = dict(id='scene-run-' + '1'*32, scene_id=scene_id, scene_revision=scene_id[6:],
                   mode='demonstrate', state='completed', task_id=GraspYellowCube.id,
                   demonstrations_sha256=file_hash(manifest))
        self.assertEqual(runtime.episode_links(self.root, job)[0]['grasp'], metrics)
        for override in ({'task_id': SweepLeftReturn.id}, {'task_id': None}, {'mode': 'policy'}):
            self.assertNotIn('grasp', runtime.episode_links(self.root, {**job, **override})[0])

    def test_verified_episode_range_and_corruption(self):
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'web'))
        self.addCleanup(sys.path.pop,0)
        from scene_run_api import serve_scene_runs
        job_id='scene-run-'+'a'*32
        folder=runtime.run_folder(self.root,job_id)
        episodes=folder/'episodes'
        episodes.mkdir(parents=True)
        expected=b'archived-episode-bytes'
        episode=episodes/'episode_000.npz'
        episode.write_bytes(expected)
        row=dict(id='episode_000',file='episodes/episode_000.npz',frames=3,
                 sha256=hashlib.sha256(expected).hexdigest(),split='train')
        manifest=folder/'demonstrations.json'
        runtime.write(manifest,dict(scene_id=self.scene['id'],scene_revision=self.scene['id'][6:],episodes=[row]))
        job=dict(id=job_id,scene_id=self.scene['id'],scene_revision=self.scene['id'][6:],
                 state='completed',engine='isaac',demonstrations_sha256=file_hash(manifest))
        runtime.write(folder/'job.json',job)
        statuses,headers=[],{}
        handler=SimpleNamespace(server=SimpleNamespace(launch_root=self.root), command='GET',
                                headers={'Range':'bytes=3-8'},wfile=BytesIO(),
                                send_header=lambda k,v:headers.update({k:v}),end_headers=lambda:None,
                                json_reply=lambda code,_:statuses.append(code),send_response=statuses.append)
        url=runtime.episode_links(folder,job)[0]['url']
        serve_scene_runs(handler,url)
        self.assertEqual(statuses[-1],206)
        self.assertEqual(headers['Content-Range'],f'bytes 3-8/{len(expected)}')
        self.assertEqual(handler.wfile.getvalue(),expected[3:9])
        serve_scene_runs(handler,url.replace('000','999'))
        self.assertEqual(statuses[-1],404)
        def consume_after_edit(_handler, _path, *, verified_stream, **_options):
            episode.write_bytes(b'overwritten while downloading')
            self.assertEqual(verified_stream.read(), expected)

        with patch('scene_run_api.send_file', side_effect=consume_after_edit):
            serve_scene_runs(handler, url)
        episode.write_bytes(b'wrong')
        serve_scene_runs(handler,url)
        self.assertEqual(statuses[-1],409)
        manifest.write_bytes(b'{}')
        serve_scene_runs(handler,url)
        self.assertEqual(statuses[-1],409)

    def test_partial_or_modified_native_results(self):
        plan=runtime.plan_run(self.root,self.body)
        folder=self.root/'artifacts'
        folder.mkdir()
        runtime.write(folder/'report.json',dict(scene_id=self.scene['id'],engine='isaac',mode='demonstrate',frames=48))
        with self.assertRaisesRegex(IntegrityError,'frame'):
            runtime.finish(folder,plan)
        for name in ('frame.jpg','replay.mp4','trace.jsonl'):
            (folder/name).write_bytes(b'fixture')
        runtime.write(folder/'demonstrations.json',{'episodes':[],'scene_id':'wrong'})
        with self.assertRaisesRegex(IntegrityError,'demonstrations'):
            runtime.finish(folder,plan)


if __name__=='__main__':
    unittest.main()
