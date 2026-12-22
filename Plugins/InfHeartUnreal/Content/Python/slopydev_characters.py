"""Turns a generated body into a playable character on Unreal's mannequin skeleton. Runs inside Unreal's Python.

    import slopydev_characters as sc
    sc.make_character("/Game/.../SM_Knight", "SK_Knight", height=180)

The result uses SK_Mannequin, so every mannequin animation plays on it.
"""

from __future__ import annotations

import json
import os
import shutil
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

import unreal

import slopydev_character_fit as fit
import slopydev_character_skin as skin

MANNEQUINS = "/Game/Characters/Mannequins"
BASE_BODY = f"{MANNEQUINS}/Meshes/SKM_Manny_Simple"
DEFAULT_FOLDER = "/Game/GeneratedAssets/Characters"
# Turn that makes a body facing this way face +Y, as the mannequin does.
FRONT_YAW: Dict[str, float] = {"+X": 90.0, "-X": -90.0, "+Y": 0.0, "-Y": 180.0}
MIN_PIECE_TRIANGLES = 12
EDITED_JOINTS = tuple(name for chain in fit.LIMB_CHAINS for name in chain)


def ensure_mannequin() -> str:
    """Copies Unreal's own mannequin and its animations into the project if they are not there yet."""
    if unreal.EditorAssetLibrary.does_asset_exist(BASE_BODY):
        return "already in the project"
    source = os.path.join(unreal.Paths.convert_relative_path_to_full(unreal.Paths.root_dir()),
                          "Templates", "TemplateResources", "High", "Characters", "Content", "Mannequins")
    if not os.path.isdir(source):
        raise RuntimeError(f"This Unreal install has no mannequin at {source}. Add the Third Person content to the project.")
    target = os.path.join(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_content_dir()), "Characters", "Mannequins")
    for folder, _dirs, files in os.walk(source):
        to_folder = os.path.join(target, os.path.relpath(folder, source))
        os.makedirs(to_folder, exist_ok=True)
        for name in files:
            if not os.path.exists(os.path.join(to_folder, name)):
                shutil.copy2(os.path.join(folder, name), os.path.join(to_folder, name))
    unreal.AssetRegistryHelpers.get_asset_registry().scan_paths_synchronous([MANNEQUINS], True)
    if not unreal.EditorAssetLibrary.does_asset_exist(BASE_BODY):
        raise RuntimeError("The mannequin was copied but Unreal does not list it. Restart the editor and try again.")
    return "copied from Unreal's templates"


def _checked(result: Tuple[object, object], what: str) -> object:
    value, outcome = result
    if outcome != unreal.GeometryScriptOutcomePins.SUCCESS:
        raise RuntimeError(f"{what} failed.")
    return value


def _tuple(v: unreal.Vector) -> fit.Vec:
    return v.x, v.y, v.z


def _points(mesh: unreal.DynamicMesh) -> List[fit.Vec]:
    found = unreal.GeometryScript_MeshQueries.get_all_vertex_positions(mesh, False)
    positions = next(part for part in found if isinstance(part, unreal.GeometryScriptVectorList))
    return [_tuple(v) for v in unreal.GeometryScript_List.convert_vector_list_to_array(positions)]


def _set_points(mesh: unreal.DynamicMesh, points: Sequence[fit.Vec]) -> None:
    unreal.GeometryScript_MeshEdits.set_all_mesh_vertex_positions(
        mesh, unreal.GeometryScript_List.convert_array_to_vector_list([unreal.Vector(*p) for p in points]))


def _make_one_piece(mesh: unreal.DynamicMesh) -> None:
    """Joins the cuts that importing leaves along texture seams, or the body tears there when it bends."""
    repair = unreal.GeometryScript_MeshRepair
    weld = unreal.GeometryScriptWeldEdgesOptions()
    weld.set_editor_property("tolerance", 0.001)
    weld.set_editor_property("only_unique_pairs", False)
    repair.weld_mesh_edges(mesh, weld)
    crumbs = unreal.GeometryScriptRemoveSmallComponentOptions()
    crumbs.set_editor_property("min_triangle_count", MIN_PIECE_TRIANGLES)
    crumbs.set_editor_property("min_volume", 0.0)
    crumbs.set_editor_property("min_area", 0.0)
    repair.remove_small_components(mesh, crumbs)
    repair.compact_mesh(mesh)


def _load_body(static_mesh: unreal.StaticMesh, height: float, front: str) -> Tuple[unreal.DynamicMesh, str]:
    mesh = unreal.DynamicMesh()
    _checked(unreal.GeometryScript_AssetUtils.copy_mesh_from_static_mesh(
        static_mesh, mesh, unreal.GeometryScriptCopyMeshFromAssetOptions(), unreal.GeometryScriptMeshReadLOD()), "Reading the body mesh")
    _make_one_piece(mesh)
    front = fit.find_front(_points(mesh)) if front == "auto" else front
    unreal.GeometryScript_MeshTransforms.rotate_mesh(mesh, unreal.Rotator(roll=0, pitch=0, yaw=FRONT_YAW[front]))
    factor, shift = fit.stand_on_ground(_points(mesh), height)
    unreal.GeometryScript_MeshTransforms.transform_mesh(
        mesh, unreal.Transform(location=unreal.Vector(*shift), scale=unreal.Vector(factor, factor, factor)))
    return mesh, front


def _load_mannequin(manny: unreal.SkeletalMesh) -> Tuple[unreal.DynamicMesh, Dict[str, fit.Bone]]:
    mesh = unreal.DynamicMesh()
    _checked(unreal.GeometryScript_AssetUtils.copy_mesh_from_skeletal_mesh(
        manny, mesh, unreal.GeometryScriptCopyMeshFromAssetOptions(), unreal.GeometryScriptMeshReadLOD()), "Reading the mannequin")
    infos = unreal.GeometryScript_BoneWeights.get_all_bones_info(mesh)
    infos = infos[-1] if isinstance(infos, tuple) else infos
    names = {info.index: str(info.name) for info in infos}
    bones: Dict[str, fit.Bone] = {}
    for info in infos:
        q = info.world_transform.rotation
        bones[str(info.name)] = fit.Bone(names.get(info.parent_index, ""), _tuple(info.world_transform.translation), (q.x, q.y, q.z, q.w))
    return mesh, bones


def _triangles(mesh: unreal.DynamicMesh) -> List[Tuple[int, int, int]]:
    found = unreal.GeometryScript_MeshQueries.get_all_triangle_indices(mesh, True)
    indices = next(part for part in found if isinstance(part, unreal.GeometryScriptTriangleList))
    return [(t.x, t.y, t.z) for t in unreal.GeometryScript_List.convert_triangle_list_to_array(indices)]


def _weights(mesh: unreal.DynamicMesh, index: int, names: Sequence[str]) -> Dict[str, float]:
    found = unreal.GeometryScript_BoneWeights.get_vertex_bone_weights(mesh, index)
    return {names[w.bone_index]: w.weight for w in next((part for part in found if isinstance(part, unreal.Array)), [])}


def _part_arms_from_torso(mesh: unreal.DynamicMesh, joints: Mapping[str, fit.Vec], bones: Mapping[str, fit.Bone], height: float) -> None:
    names = list(bones)
    index_of = {name: index for index, name in enumerate(names)}
    points = _points(mesh)
    copied = [_weights(mesh, index, names) for index in range(len(points))]
    for index, weights in enumerate(skin.part_arms_from_torso(points, _triangles(mesh), copied, joints, bones, height)):
        if weights != copied[index]:
            unreal.GeometryScript_BoneWeights.set_vertex_bone_weights(
                mesh, index, [unreal.GeometryScriptBoneWeight(bone_index=index_of[n], weight=w) for n, w in weights.items()])


def _pose_mannequin(mesh: unreal.DynamicMesh, bones: Mapping[str, fit.Bone], factor: float, moves: Mapping[str, fit.Move]) -> None:
    """Gives the mannequin the body's size and pose, so each skin weight is copied from the right place."""
    names = list(bones)
    posed = []
    for index, point in enumerate(_points(mesh)):
        posed.append(fit.blend(fit.scaled(point, factor), list(_weights(mesh, index, names).items()), moves))
    _set_points(mesh, posed)


def _local_transforms(bones: Mapping[str, fit.Bone]) -> List[unreal.Transform]:
    def world(name: str) -> unreal.Transform:
        b = bones[name]
        return unreal.Transform(location=unreal.Vector(*b.position), rotation=unreal.Quat(*b.rotation).rotator())
    return [world(n).make_relative(world(b.parent)) if b.parent in bones else world(n) for n, b in bones.items()]


def _move_skeleton(character: unreal.SkeletalMesh, bones: Mapping[str, fit.Bone]) -> None:
    modifier = unreal.SkeletonModifier()
    if not modifier.set_skeletal_mesh(character):
        raise RuntimeError("Unreal would not open the new character's skeleton for editing.")
    if not modifier.set_bones_transforms(list(bones), _local_transforms(bones), False):
        raise RuntimeError("The joints could not be moved onto the body.")
    if not modifier.commit_skeleton_to_skeletal_mesh():
        raise RuntimeError("The moved joints could not be saved.")


def make_character(static_mesh_path: str, name: str, height: float = 180.0, front: str = "auto",
                   joints: Optional[Mapping[str, Sequence[float]]] = None, folder: str = DEFAULT_FOLDER) -> str:
    """Builds <folder>/<name> from a static mesh in an A-pose and returns a JSON report."""
    if front != "auto" and front not in FRONT_YAW:
        raise ValueError(f"front must be auto or one of {', '.join(FRONT_YAW)}")
    static_mesh = unreal.load_asset(static_mesh_path)
    if not isinstance(static_mesh, unreal.StaticMesh):
        raise ValueError(f"{static_mesh_path} is not a static mesh.")
    target = f"{folder}/{name}"
    if unreal.EditorAssetLibrary.does_asset_exist(target):
        raise ValueError(f"{target} already exists. Pick another name.")
    mannequin = ensure_mannequin()
    manny = unreal.load_asset(BASE_BODY)

    body, front = _load_body(static_mesh, height, front)
    manny_mesh, bones = _load_mannequin(manny)
    factor = height / max(p[2] for p in _points(manny_mesh))
    bones = fit.scale_bones(bones, factor)
    given = {k: tuple(float(x) for x in v) for k, v in (joints or {}).items()}
    found = fit.find_joints(_points(body), {n: bones[n].position for n in EDITED_JOINTS}, given)  # type: ignore[arg-type]
    moves = fit.plan_moves(bones, found)
    _pose_mannequin(manny_mesh, bones, factor, moves)

    options = unreal.GeometryScriptTransferBoneWeightsOptions()
    options.set_editor_property("transfer_method", unreal.TransferBoneWeightsMethod.INPAINT_WEIGHTS)
    options.set_editor_property("normal_threshold", 60.0)
    options.set_editor_property("radius_percentage", 0.05)
    options.set_editor_property("layered_mesh_support", True)
    options.set_editor_property("num_smoothing_iterations", 4)
    options.set_editor_property("smoothing_strength", 0.3)
    unreal.GeometryScript_BoneWeights.transfer_bone_weights_from_mesh(manny_mesh, body, options)
    _part_arms_from_torso(body, found, bones, height)

    create = unreal.GeometryScriptCreateNewSkeletalMeshAssetOptions()
    create.set_editor_property("materials", {
        str(m.material_slot_name): m.material_interface for m in static_mesh.get_editor_property("static_materials")})
    character = _checked(unreal.GeometryScript_NewAssetUtils.create_new_skeletal_mesh_asset_from_mesh(
        body, manny.get_editor_property("skeleton"), target, create), "Creating the character")
    _move_skeleton(character, fit.moved_bones(bones, moves))
    character.set_editor_property("physics_asset", manny.get_editor_property("physics_asset"))
    unreal.EditorAssetLibrary.save_loaded_asset(character)
    return json.dumps({"ok": True, "character": target, "skeleton": manny.get_editor_property("skeleton").get_path_name(),
                       "mannequin": mannequin, "faced": front, "height_cm": height, "joints": {k: [round(x, 1) for x in v] for k, v in found.items()}})
