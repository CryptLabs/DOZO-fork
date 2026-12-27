"""Exercise photographic carving and its independent geometric evidence."""
import base64
import copy
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from dozo.core.paths import CONFIG_DIR, EXAMPLES_DIR, PACKAGE_ROOT
from dozo.scenes import reconstruction_limits
from dozo.scenes.reconstruction import reconstruct
from dozo.scenes.reconstruction_limits import LIMITS, profile
from dozo.scenes import world_study_transfer


def photographed_cube(example, yaw_deg):
    """Return the example bundle with ray-cast masks and depth of a 20 mm cube at this yaw."""
    def png(array):
        stream = BytesIO()
        Image.fromarray(array).save(stream, "PNG")
        return base64.b64encode(stream.getvalue()).decode()
    c, s = np.cos(np.radians(yaw_deg)), np.sin(np.radians(yaw_deg))
    turn = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
    bundle = copy.deepcopy(example)
    for view in bundle["views"]:
        pose, k = np.array(view["world_from_color"]), np.array(view["intrinsics"])
        with Image.open(BytesIO(base64.b64decode(view["rgb_png"]))) as image:
            width, height = image.size
        x, y = np.meshgrid(np.arange(width), np.arange(height))
        rays = np.stack([x, y, np.ones_like(x)], axis=-1) @ np.linalg.inv(k).T @ pose[:3, :3].T @ turn
        with np.errstate(divide="ignore"):
            sides = (np.array([[-.01]*3, [.01]*3])[:, None, None] - (pose[:3, 3] - [.257, -.02, .01]) @ turn) / rays
        near, far = sides.min(axis=0).max(axis=-1), sides.max(axis=0).min(axis=-1)
        mask = near < far
        view["masks"] = {"yellow": png((mask*255).astype(np.uint8))}
        view.update(depth_png=png(np.where(mask, near/1e-4, 0).round().astype(np.uint16)), depth_unit_m=1e-4)
    return bundle


class ProfileTests(unittest.TestCase):
    def test_a_limit_that_is_missing_or_out_of_range_is_named(self):
        shipped = json.loads((CONFIG_DIR / "simulation/reconstruction.json").read_text())
        self.assertEqual(profile(), shipped)
        self.assertEqual(set(LIMITS), set(shipped) - {"schema_version"})
        wrong = [("max_views", 2), ("max_views", 24.0), ("max_views", True), ("min_axis_sine", 1.5),
                 ("max_extent_m", "5"), ("depth_tolerance_m", float("nan")), ("camera_prepare_deadline_s", None)]
        for name, value in wrong:
            with self.subTest(name=name, value=value), tempfile.TemporaryDirectory() as folder:
                changed = {key: item for key, item in (shipped | {name: value}).items() if item is not None}
                (Path(folder) / "simulation").mkdir()
                (Path(folder) / "simulation/reconstruction.json").write_text(json.dumps(changed))
                with patch.object(reconstruction_limits, "CONFIG_DIR", Path(folder)), self.assertRaisesRegex(ValueError, name):
                    profile()

    def test_the_photo_environment_needs_no_scipy(self):
        # examples/reconstruction/requirements.txt installs OpenCV, which brings NumPy but not SciPy.
        code = "import sys; sys.modules['scipy'] = None; from dozo.scenes.reconstruct_cli import profile; profile()"
        done = subprocess.run([sys.executable, "-c", code], cwd=PACKAGE_ROOT, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_both_manuals_give_the_shipped_value_and_range(self):
        shipped = profile()
        for edition in ("en", "zh-CN"):
            manual = (Path(__file__).parents[1] / f"docs/configuration.{edition}.md").read_text()
            for name, (_, low, high) in LIMITS.items():
                if name in ("min_heldout_iou", "min_heldout_proxy_iou"):
                    continue  # The paragraph above the table explains these two.
                with self.subTest(edition=edition, name=name):
                    self.assertRegex(manual, rf"\| `{name}` \| {shipped[name]} \| {low} \S+ {high} \|")


class ReconstructionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = json.loads((EXAMPLES_DIR / 'reconstruction/tabletop-capture.json').read_text())
        cls.assets = {a['id']:a for a in json.loads((CONFIG_DIR/'simulation/scene-studio.json').read_text())['assets']}

    def test_unfilled_physical_capture_template_cannot_issue_a_measured_receipt(self):
        template_path = PACKAGE_ROOT / "workbench/handbook/examples/world-transfer/charuco-settings.json"
        settings = json.loads(template_path.read_text())
        self.assertEqual(settings["origin"], "measured")
        bundle = {**self.bundle, "origin": settings["origin"], "source": settings["source"]}
        with self.assertRaisesRegex(ValueError, "capture provenance"):
            reconstruct(bundle, self.assets)

    def test_native_rgbd_reconstructs_hidden_position_size_and_surface(self):
        shapes = {}
        scene, receipt, mesh = reconstruct(self.bundle,self.assets,meshes=shapes)
        cube = scene['objects'][1]
        np.testing.assert_allclose(cube['position_m'],[.263,-.016,0],atol=.001)
        np.testing.assert_allclose(np.array(cube['scale'])*.020,[.020]*3,atol=.001)
        optical = receipt['objects'][0]
        self.assertTrue(receipt['heldout_pass'])
        self.assertTrue(optical['proxy_heldout_pass'])
        self.assertEqual(len(optical['heldout']),1)
        self.assertEqual(optical['fit_depth_views'],5)
        self.assertGreater(optical['mesh_faces'],100)
        self.assertLess(optical['heldout'][0]['depth_mae_m'],.004)
        self.assertIn(b'point3f[] points',mesh)
        self.assertEqual(len(shapes['yellow']['faces']),optical['mesh_faces'])

    def test_holdout_images_never_change_fitted_vertices(self):
        baseline = reconstruct(self.bundle,self.assets)
        adjusted = copy.deepcopy(self.bundle)
        # Bias the holdout camera motion without changing any fitting inputs.
        adjusted['views'][-1]['world_from_color'][0][3] += .04
        scene, receipt, mesh = reconstruct(adjusted,self.assets)
        self.assertEqual(scene['objects'],baseline[0]['objects'])
        self.assertEqual(mesh,baseline[2])
        self.assertFalse(receipt['heldout_pass'])
        self.assertNotEqual(receipt['input_sha256'],baseline[1]['input_sha256'])

    def test_transfer_needs_a_physics_cuboid_that_matches_the_photographed_object(self):
        """At 20 degrees the axis-aligned cuboid is 25 mm wide. The arm can grasp it but not the real cube."""
        receipts = {}
        for yaw in (0, 20):
            _, receipts[yaw], _ = reconstruct(photographed_cube(self.bundle, yaw), self.assets)
            self.assertTrue(receipts[yaw]["heldout_pass"])
        aligned, turned = (receipts[yaw]["objects"][0] for yaw in (0, 20))
        np.testing.assert_allclose(aligned["size_m"], [.020]*3, atol=.001)
        self.assertGreater(max(turned["size_m"]), .024)
        self.assertTrue(aligned["proxy_heldout_pass"])
        self.assertFalse(turned["proxy_heldout_pass"])
        world_study_transfer.require_view_checks(receipts[0], "yellow")
        with self.assertRaisesRegex(ValueError, "physics cuboid"):
            world_study_transfer.require_view_checks(receipts[20], "yellow")
        # A receipt from before the separate limit recorded a pass at the limit of the surface.
        stored = copy.deepcopy(receipts[20])
        del stored["configuration"]["min_heldout_proxy_iou"]
        stored["objects"][0]["proxy_heldout_pass"] = True
        with self.assertRaisesRegex(ValueError, "physics cuboid"):
            world_study_transfer.require_view_checks(stored, "yellow")
        with self.assertRaisesRegex(ValueError, "reconstructed target"):
            world_study_transfer.require_view_checks(receipts[0], "arm")

    def test_duplicate_camera_and_unbounded_grid_rejected(self):
        adjusted = copy.deepcopy(self.bundle)
        adjusted['views'][-1]['world_from_color'] = adjusted['views'][0]['world_from_color']
        with self.assertRaisesRegex(ValueError,'distinct optical center'):
            reconstruct(adjusted,self.assets)
        with self.assertRaisesRegex(ValueError,'voxel budget'):
            reconstruct(self.bundle,self.assets,{**profile(),'max_voxels':20})


if __name__=='__main__':
    unittest.main()
