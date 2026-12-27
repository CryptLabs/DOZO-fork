"""Limits of one photo reconstruction, read from ``configs/simulation/reconstruction.json``.

The environment that finds the calibration board in the photos has no SciPy, so this module
imports only the standard library.
"""
import json

from dozo.core.paths import CONFIG_DIR

# Kind, lowest and highest value of every limit. The configuration manual lists the same ranges.
LIMITS = {
    'max_request_bytes': (int, 1048576, 268435456),
    'max_total_pixels': (int, 65536, 100000000),
    'max_view_pixels': (int, 4096, 33554432),
    'max_views': (int, 3, 200),
    'max_objects': (int, 1, 64),
    'max_voxels': (int, 1000, 8000000),
    'max_extent_m': (float, 0.01, 50),
    'min_voxel_m': (float, 0.0001, 0.1),
    'min_camera_separation_m': (float, 0, 1),
    'min_axis_sine': (float, 0, 1),
    'depth_tolerance_m': (float, 0, 0.1),
    'min_heldout_iou': (float, 0, 1),
    'min_heldout_proxy_iou': (float, 0, 1),
    'max_holdout_depth_mae_m': (float, 0, 0.1),
    'depth_proxy_tail_fraction': (float, 0, 0.25),
    'min_component_fraction': (float, 0, 1),
    'max_board_reprojection_px': (float, 0.1, 20),
    'max_surface_faces': (int, 1000, 2000000),
    'camera_prepare_deadline_s': (int, 1, 3600),
}


def profile():
    """Return the reconstruction limits from ``configs/simulation/reconstruction.json``.

    Raises ValueError that names the first limit that is missing, of another kind or out of range.
    """
    limits = json.loads((CONFIG_DIR / 'simulation/reconstruction.json').read_text())
    for name, (kind, low, high) in LIMITS.items():
        value = limits.get(name)
        if type(value) not in ((int,) if kind is int else (int, float)) or not low <= value <= high:
            raise ValueError(f"{name} in configs/simulation/reconstruction.json must be "
                             f"{'a whole number' if kind is int else 'a number'} from {low} to {high}.")
    return limits
