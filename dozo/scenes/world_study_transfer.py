"""Bind measured scene geometry and contact evidence to an independent evaluation partition."""
import json
from pathlib import Path
import re

from dozo.data.native import open_native
from dozo.core.records import digest_json as digest
from dozo.scenes.reconstruction_limits import profile
from dozo.scenes.reconstruction_mesh import geometry
from dozo.scenes.store import SCENE, SceneStore
from dozo.scenes.worlds import WorldStore


def read(path):
    with open_native(path) as stream:
        return json.load(stream)


def require_view_checks(receipt, target_id):
    """Refuse a reconstruction whose surface or whose physics cuboid of the target failed the withheld views.

    The engines use the cuboid for contacts, so a study on a wrong cuboid says nothing about the
    photographed object. The verdict is computed from the stored scores, because older receipts
    judged the cuboid with the looser limit of the surface.
    """
    if receipt.get("heldout_pass") is not True:
        raise ValueError("The reconstruction must pass the independent camera-view checks.")
    target = next((row for row in receipt["objects"] if row["id"] == target_id), None)
    if target is None:
        raise ValueError("The transfer needs a reconstructed target object.")
    limits = profile() | receipt["configuration"]
    score = min(view["editor_proxy_iou"] for view in target["heldout"])
    if score < limits["min_heldout_proxy_iou"]:
        raise ValueError(
            f"The physics cuboid of the target overlaps the withheld view by {score:.3f}, below the limit of "
            f"{limits['min_heldout_proxy_iou']:.3f}. Align the object with the calibration board and supply aligned depth.")


def stored_receipt(folder, scene_id):
    """The receipt of the reconstruction that made ``scene_id``, checked against its digest."""
    key = read(folder / "scenes" / (scene_id + ".json"))["key"]
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
        raise ValueError("Invalid reconstruction receipt.")
    receipt = read(folder / key / "receipt.json")
    if digest(receipt) != key:
        raise ValueError("The stored reconstruction receipt has changed.")
    return receipt


def handover_blocker(scenes, workspace, scene, target_id):
    """Why the target of ``scene`` may not go to a station, or None for a registered or a verified object.

    An edit or a copy of a reconstructed scene has no receipt of its own, so the receipt is the one of
    the scene it came from. The position check of a handover measures one point, which does not show a
    wrong size or a wrong yaw.
    """
    pin = scene.get("reconstructed", {}).get(target_id)
    if pin is None:
        return None
    folder = scenes.base / "reconstructions" / digest(workspace)
    source = scene
    try:
        while not (folder / "scenes" / (source["id"] + ".json")).is_file():
            source = scenes.get(source.get("copied_from") or source.get("parent_scene"))
        require_view_checks(stored_receipt(folder, source["id"]), target_id)
    except FileNotFoundError:
        return "The reconstruction of the target is not in this workspace, so its camera-view checks are unknown."
    except ValueError as error:
        return str(error)
    checked, used = (next(o for o in s["objects"] if o["id"] == target_id) for s in (source, scene))
    if any(checked[name] != used[name] for name in ("scale", "rotation_deg")):
        return ("The target was resized or turned after its camera-view checks. Reconstruct it again, or place a "
                "registered object with its measured size.")
    return None


def options(root, scope):
    scenes = SceneStore(root)
    index = scenes.base / "reconstructions" / digest(scope.workspace) / "scenes"
    candidates = []
    for path in sorted(index.glob("scene-*.json")):
        if not re.fullmatch(SCENE, path.stem) or not scope.visible("scene", path.stem):
            continue
        scene = scenes.get(path.stem)
        if _grasp_scene(scene):
            candidates.append({"id": path.stem, "name": scene["name"]})
    fits = WorldStore(root, scope.workspace).list_fits()
    return {"scenes": candidates, "calibrations": [f for f in fits if f["accepted"] and
            f["schema"] in {"dozo.physics.level_slide.v1", "dozo.physics.surface_contact.v1"}]}


def _grasp_scene(scene):
    assets = [o["asset_id"] for o in scene["objects"]]
    return assets.count("roarm-m3") == 1 and assets.count("cube") == 1


def prepare(root, scope, reconstruction_id, calibration_id):
    if not isinstance(reconstruction_id, str) or not re.fullmatch(SCENE, reconstruction_id):
        raise ValueError("Select a reconstructed grasp scene.")
    scope.require("scene", reconstruction_id)
    scenes = SceneStore(root)
    scene = scenes.get(reconstruction_id)
    if not _grasp_scene(scene):
        raise ValueError("Choose a reconstruction with one registered RoArm and one target cube.")
    folder = scenes.base / "reconstructions" / digest(scope.workspace)
    receipt = stored_receipt(folder, reconstruction_id)
    require_view_checks(receipt, next(o["id"] for o in scene["objects"] if o["asset_id"] == "cube"))
    worlds = WorldStore(root, scope.workspace)
    contact = worlds.get_fit(calibration_id)
    if not contact["fit"]["accepted"] or "sliding_friction" not in contact["fit"]:
        raise ValueError("Select an accepted sliding or surface-contact calibration.")
    shapes = {key: geometry(scenes, scene, key) for key in scene.get("reconstructed", {})}
    return {"scene":scene,"reconstruction":receipt,"reconstructed_meshes":shapes,
            "contact":contact,"world_profile":worlds.profile}


def write_plans(folder, config=None):
    from dozo.robot_learning.policies.agentic_robotics.world_learning.world_learning_integration import sealed_cousins
    from dozo.robot_learning.policies.agentic_robotics.world_learning.world_learning_protocol import write_once
    folder = Path(folder)
    source = read(folder/"transfer-input.json")
    commit = read(folder/"commitment.json")
    reference = read(folder/"reference-plan.json")
    if digest(source) != commit.get("transfer_input_sha256") or digest(reference) != commit["reference_plan_sha256"]:
        raise ValueError("The reconstruction, contact fit or reference changed after split commitment.")
    external = sealed_cousins(reference, commit, source,
                              source["contact"]["observations"], source["world_profile"],
                              calibration=source["contact"]["fit"])
    target = folder / "sealed-cousins.json"
    write_once(target, external)
    return target
