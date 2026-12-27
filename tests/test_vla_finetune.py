"""Validate split, frame/action, token and adapter contracts on small inputs."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

import numpy as np

from dozo.robot_learning.policies.vla.openvla.openvla_finetune import load_openvla_checkpoint, summarize
from dozo.data.integrity import digest_json, file_hash
from dozo.robot_learning.policies.vla.openvla.openvla_libero import OpenVLALiberoEpisodes, encode_openvla_action, native_action, normalize


class VlaSmokeContractTest(unittest.TestCase):
    def test_reference_mapping_and_gripper_roundtrip(self):
        stats = {"q01": [-1.] * 6 + [0.], "q99": [1.] * 7}
        for grip in (-1, 1):
            native = np.array([-.9, .8, -.5, .2, 0, .7, grip])
            transformed = normalize(native, stats)
            self.assertEqual(transformed[-1], (1 - grip)/2)
            np.testing.assert_allclose(native_action(transformed, stats), native)
        np.testing.assert_equal(encode_openvla_action(np.array([-1, 0, 1]), 32000, 256), [31999, 31872, 31744])

    def test_invalid_generation_stays_in_token_denominator(self):
        row = dict(predicted_tokens=[4]*7, target_tokens=[4]*7, target=[0.]*7,
                   normalized_target=[0.]*7, normalized_prediction=[0.]*7, prediction=[0.]*7, inference_ms=10.)
        bad = {**row, "predicted_tokens": [], "prediction": None, "normalized_prediction": None}
        summary = summarize([row, bad])
        self.assertEqual((summary["samples"], summary["valid_samples"], summary["token_accuracy"]), (2, 1, .5))
        self.assertIsNone(summarize([bad])["action_mae"])

    def test_prepare_recovers_verified_partial_and_reuses_file(self):
        from dozo.robot_learning.policies.vla.openvla.openvla_prepare import fetch
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "weights.bin"
            path.with_suffix(".bin.partial").write_bytes(b"whole")
            with patch("dozo.hub.verified_download.subprocess.run") as download:
                for _ in range(2):
                    fetch("unused", path, lambda p: p.read_bytes() == b"whole")
                download.assert_not_called()
                path.write_bytes(b"modified")
                with self.assertRaisesRegex(ValueError, "existing file"):
                    fetch("unused", path, lambda p: p.read_bytes() == b"whole")

    def test_damaged_partial_download_is_discarded_and_fetched_again(self):
        from dozo.hub.verified_download import fetch
        whole, requested = bytes(range(256)) * 40, []

        class Ranges(BaseHTTPRequestHandler):
            def do_GET(self):
                start = int(self.headers.get("Range", "bytes=0-")[6:-1]) if self.server.ranges else 0
                requested.append(start)
                body = self.server.body[start:]
                self.send_response(416 if not body else 206 if start else 200)
                if start and body:
                    self.send_header("Content-Range", f"bytes {start}-{len(self.server.body) - 1}/{len(self.server.body)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Ranges) as server:
            server.body, server.ranges = whole, True
            Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            url = f"http://127.0.0.1:{server.server_port}/weights"
            half = len(whole) // 2
            for index, (partial, starts) in enumerate((
                    (whole[:half], [half]), (b"x" + whole[1:half], [half, 0]),
                    (b"x" + whole[1:], [len(whole), 0]), (whole + b"x", [len(whole) + 1, 0]))):
                with self.subTest(case=index):
                    path = Path(tmp) / f"weights-{index}.bin"
                    part = path.with_suffix(".bin.partial")
                    part.write_bytes(partial)
                    requested.clear()
                    fetch(url, path, lambda p: p.read_bytes() == whole)
                    self.assertEqual((path.read_bytes(), requested, part.exists()), (whole, starts, False))
            # A server that ignores the range cannot resume, so the file is downloaded from the start.
            server.ranges = False
            path = Path(tmp) / "whole.bin"
            path.with_suffix(".bin.partial").write_bytes(whole[:half])
            fetch(url, path, lambda p: p.read_bytes() == whole)
            self.assertEqual(path.read_bytes(), whole)
            # Bytes that differ at the source are reported after one download, and the next call starts afresh.
            server.body = b"other"
            path = Path(tmp) / "changed.bin"
            requested.clear()
            with self.assertRaisesRegex(ValueError, "failed verification"):
                fetch(url, path, lambda p: p.read_bytes() == whole)
            self.assertEqual((requested, path.exists(), path.with_suffix(".bin.partial").exists()), ([0], False, False))

    def test_a_failed_request_keeps_the_partial_download(self):
        from dozo.hub.verified_download import fetch
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "weights.bin"
            part = path.with_suffix(".bin.partial")
            part.write_bytes(b"first half")
            with self.assertRaises(subprocess.CalledProcessError):
                fetch((Path(tmp) / "absent").as_uri(), path, lambda p: False)
            self.assertEqual(part.read_bytes(), b"first half")

    def test_persisted_adapter_integrity(self):
        with TemporaryDirectory() as tmp:
            run = Path(tmp); ckpt = run/"checkpoint"; ckpt.mkdir()
            for name in ("adapter_model.safetensors", "normalization.json", "adapter_config.json"):
                (ckpt/name).write_bytes(name.encode())
            cfg = {"seed": 23}; (run/"profile.json").write_text(json.dumps(cfg))
            report = {"profile_sha256":digest_json(cfg), "checkpoint_sha256":{p.name:file_hash(p) for p in ckpt.iterdir()}}
            (run/"report.json").write_text(json.dumps(report))
            self.assertEqual(load_openvla_checkpoint(run), (cfg,ckpt))
            (ckpt/"adapter_model.safetensors").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError,"failed verification"):
                load_openvla_checkpoint(run)

    def test_manifest_split_orientation_and_train_only_normalization(self):
        import h5py
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"pick_bowl_demo.hdf5"
            with h5py.File(path,"w") as h5:
                data=h5.create_group("data")
                data.attrs["problem_info"]=json.dumps({"language_instruction":"pick bowl"})
                for i in (0, 1):
                    episode=data.create_group(f"demo_{i}")
                    actions=np.full((3,7), .75 if i else -.25); actions[:,6]=1.
                    episode.create_dataset("actions",data=actions)
                    pixels=np.zeros((3, 3, 3, 3),dtype=np.uint8); pixels[1, 0, 0]=23
                    episode.create_dataset("obs/agentview_rgb",data=pixels)
            cfg=dict(dataset_root=tmp,tasks=["pick_bowl"], dataset_sha256={"pick_bowl":file_hash(path)},
                     train_episodes=[0],validation_episodes=[1],train_frames_per_episode=3,validation_frames_per_episode=3,
                     quantile_bounds=[.01,.99])
            ds=OpenVLALiberoEpisodes(cfg)
            self.assertEqual(ds.stats["q99"][:6], [-.25]*6)
            self.assertFalse(set(ds.samples("train")) & set(ds.samples("validation")))
            image,native,_=ds.read(ds.samples("validation")[1])
            self.assertEqual(image.getpixel((2,2)),(23,23,23))
            self.assertEqual(native[0],.75)
            with self.assertRaisesRegex(ValueError,"distinct whole episodes"):
                OpenVLALiberoEpisodes({**cfg,"validation_episodes":[0]})
            with self.assertRaisesRegex(ValueError,"differs from"):
                OpenVLALiberoEpisodes({**cfg,"dataset_sha256":{"pick_bowl":"0"*64}})
