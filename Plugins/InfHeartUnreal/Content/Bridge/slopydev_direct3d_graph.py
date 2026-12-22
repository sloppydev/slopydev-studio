#!/usr/bin/env python3
"""
SLOPYDEV Direct3D-V3 1.1: pure ComfyUI graph logic (no network, no files except GLB headers)
=============================================================================================
Used by slopydev_comfyui_direct3d_worker.py. A generation runs as two ComfyUI prompts:

  1. SCULPT  - the exported API workflow, resolved to the one branch the job uses. Saves
               `<prefix>` (Unreal-safe fallback mesh) and `<prefix>_highpoly` (bake source).
  2. FINISH  - built here: decimate to the requested budget, unwrap UVs, bake a normal map and
               ambient occlusion from the high-poly mesh, project the reference picture(s) as
               base colour, and save one textured GLB.

If FINISH is unavailable or fails, the SCULPT fallback mesh is still a valid result.
"""

from __future__ import annotations

import copy
import json
import math
import pathlib
import struct
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple

Graph = Dict[str, Any]
Box = Tuple[int, int, int, int]  # x, y, width, height

# Unreal's importer chokes on multi-million-triangle GLBs, so the fallback mesh stays below this.
SAFE_IMPORT_FACES = 150_000
# Dense enough to bake crisp normals from, small enough to reload (about 27 MB).
HIGHPOLY_FACES = 1_500_000
HIGHPOLY_SUFFIX = "_highpoly"
FINISHED_SUFFIX = "_final"

# Views on a sheet, left to right, and the yaw of the camera that sees each one.
# glTF is Y-up and the character faces +Z, so its left side faces +X (yaw 90).
SHEET_ORDER: Tuple[str, ...] = ("front", "left", "back", "right")
VIEW_YAW: Dict[str, float] = {"front": 0.0, "left": 90.0, "back": 180.0, "right": 270.0}

# Node ids used by the crop boxes of the bundled 4-view graph, matched by horizontal order.
CROP_NODE = "ImageCropV2"
SAVE_MESH_NODE = "SaveGLB"
PREVIEW_NODES = frozenset({"Preview3D", "Preview3DAdvanced", "PreviewImage"})

FINISH_NODES: Tuple[str, ...] = (
    "Load3DAdvanced", "Get3DComponents", "DecimateMesh", "UnwrapMesh", "MeshSmoothNormals",
    "BakeNormalMapFromMesh", "BakeAmbientOcclusion", "LoadBackgroundRemovalModel", "RemoveBackground",
    "ImageCropToMask", "ImageFlip", "CreateCameraInfo", "RenderMesh", "BakeTextureFromViews",
    "ApplyTextureToMesh", "BatchCameras", "BatchImagesNode", "BatchMasksNode",
    SAVE_MESH_NODE, "PreviewImage", "MaskToImage",
)

GENERATOR_ALIASES: Dict[str, str] = {
    "ve_shape": "ve_shape", "vecshape": "ve_shape",
    "pixal3d": "pixal3d", "pixal": "pixal3d",
    "trellis2": "trellis2", "trellis": "trellis2", "trellis.2": "trellis2",
}
GENERATOR_NODES: Dict[str, str] = {
    "ve_shape": "VecShapeSampler",
    "pixal3d": "Pixal3DConditioning",
    "trellis2": "Trellis2Conditioning",
}


class PatchedGraph(NamedTuple):
    graph: Graph
    warnings: List[str]
    base_generator: str
    final_resolution: int


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def _is_link(value: Any) -> bool:
    return isinstance(value, list) and len(value) == 2 and isinstance(value[0], str) and isinstance(value[1], int)


def _title(node: Dict[str, Any]) -> str:
    return str((node.get("_meta") or {}).get("title") or "").lower()


def _ordered(graph: Graph) -> List[Tuple[str, Dict[str, Any]]]:
    nodes = [(nid, node) for nid, node in graph.items() if isinstance(node, dict) and node.get("class_type")]
    return sorted(nodes, key=lambda kv: (int(kv[0]) if kv[0].isdigit() else 1 << 30, kv[0]))


def _of_type(graph: Graph, class_type: str) -> List[Tuple[str, Dict[str, Any]]]:
    return [(nid, node) for nid, node in _ordered(graph) if node["class_type"] == class_type]


def _constant_bool(graph: Graph, value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if _is_link(value):
        source = graph.get(value[0]) or {}
        if source.get("class_type") == "PrimitiveBoolean":
            inner = (source.get("inputs") or {}).get("value")
            return inner if isinstance(inner, bool) else None
    return None


def fold_switches(graph: Graph) -> Graph:
    """Replaces every ComfySwitchNode whose switch is constant by the side it selects."""
    g = copy.deepcopy(graph)

    def follow(link: Any) -> Any:
        for _ in range(len(g) + 1):
            if not _is_link(link):
                return link
            node = g.get(link[0]) or {}
            if node.get("class_type") != "ComfySwitchNode":
                return link
            inputs = node.get("inputs") or {}
            chosen = _constant_bool(g, inputs.get("switch"))
            if chosen is None:
                return link
            side = inputs.get("on_true" if chosen else "on_false")
            if side is None:
                return link
            link = side
        return link

    for _nid, node in _ordered(g):
        inputs = node.get("inputs") or {}
        node["inputs"] = {key: follow(value) for key, value in inputs.items()}
    return g


def reachable_from(graph: Graph, roots: Iterable[str]) -> Set[str]:
    seen: Set[str] = set()
    stack = list(roots)
    while stack:
        nid = stack.pop()
        if nid in seen or nid not in graph:
            continue
        seen.add(nid)
        for value in (graph[nid].get("inputs") or {}).values():
            if _is_link(value):
                stack.append(value[0])
    return seen


def prune_to_saved_mesh(graph: Graph) -> Graph:
    """Keeps only what the saved mesh needs. Drops previews, the unused branch and its sample pictures."""
    roots = [nid for nid, _node in _of_type(graph, SAVE_MESH_NODE)]
    if not roots:
        return copy.deepcopy(graph)
    keep = reachable_from(graph, roots)
    return {nid: copy.deepcopy(node) for nid, node in graph.items() if nid in keep}


# ---------------------------------------------------------------------------
# 4-view sheets
# ---------------------------------------------------------------------------

def equal_quarters(width: int, height: int) -> List[Box]:
    edges = [round(width * i / 4) for i in range(5)]
    return [(edges[i], 0, edges[i + 1] - edges[i], height) for i in range(4)]


def split_sheet(column_is_subject: Sequence[bool], width: int, height: int) -> Tuple[List[Box], str]:
    """Finds the four views from which columns contain subject pixels.

    Cuts run through the middle of the background gaps, so views of unequal width survive. Falls back
    to four equal quarters when the sheet does not show exactly four separate views.
    """
    min_gap = max(3, len(column_is_subject) // 200)
    min_view = max(4, len(column_is_subject) // 40)
    runs: List[List[int]] = []
    for x, is_subject in enumerate(column_is_subject):
        if not is_subject:
            continue
        if runs and x - runs[-1][1] <= min_gap:
            runs[-1][1] = x
        else:
            runs.append([x, x])
    runs = [run for run in runs if run[1] - run[0] + 1 >= min_view]
    if len(runs) != 4:
        return equal_quarters(width, height), "equal_quarters"
    scale = width / len(column_is_subject)
    cuts = [0] + [round((runs[i][1] + runs[i + 1][0] + 1) / 2 * scale) for i in range(3)] + [width]
    return [(cuts[i], 0, cuts[i + 1] - cuts[i], height) for i in range(4)], "detected"


def apply_sheet_boxes(graph: Graph, boxes: Sequence[Box]) -> bool:
    """Writes the four view boxes into the graph's crop nodes, matched left to right."""
    crops = [(nid, node) for nid, node in _of_type(graph, CROP_NODE)
             if isinstance((node.get("inputs") or {}).get("crop_region"), dict)]
    if len(crops) != len(boxes):
        return False
    crops.sort(key=lambda kv: kv[1]["inputs"]["crop_region"].get("x", 0))
    for (_nid, node), (x, y, w, h) in zip(crops, boxes):
        node["inputs"]["crop_region"] = {"x": int(x), "y": int(y), "width": int(w), "height": int(h)}
    return True


# ---------------------------------------------------------------------------
# SCULPT graph
# ---------------------------------------------------------------------------

def normalize_generator(name: str) -> str:
    return GENERATOR_ALIASES.get((name or "").strip().lower(), "trellis2")


def _set_bool(node: Dict[str, Any], value: bool) -> None:
    for key in ("value", "boolean", "switch", "on"):
        if isinstance(node["inputs"].get(key), bool):
            node["inputs"][key] = value


def _assign_images(g: Graph, color_ref: str, clay_ref: str, sheet_ref: str) -> None:
    loads = _of_type(g, "LoadImage")
    if sheet_ref:
        sheets = [n for _i, n in loads if any(k in _title(n) for k in ("sheet", "multi", "four", "4-view", "turnaround"))]
        for node in sheets or [n for _i, n in loads[:1]]:
            node["inputs"]["image"] = sheet_ref
        return
    clay_keys = ("clay", "grey", "gray", "normal", "refiner", "reference for direct3d")
    sheet_keys = ("sheet", "4-view", "turnaround")
    singles = [n for _i, n in loads if not any(k in _title(n) for k in sheet_keys)]
    clays = [n for n in singles if any(k in _title(n) for k in clay_keys)]
    colors = [n for n in singles if not any(n is c for c in clays)]
    if not clays and len(colors) >= 2:
        colors, clays = colors[:1], colors[1:2]
    for node in colors:
        node["inputs"]["image"] = color_ref
    for node in clays:
        node["inputs"]["image"] = clay_ref or color_ref


def _patch_switches(g: Graph, generator: str, is_sheet: bool, high_detail: bool, watertight: bool) -> None:
    for _nid, node in _ordered(g):
        kind = node["class_type"].lower()
        if "boolean" not in kind and "switch" not in kind:
            continue
        node.setdefault("inputs", {})
        title = _title(node)
        if "watertight" in title or "wtivo" in title:
            _set_bool(node, watertight)
        elif title.startswith("views"):
            _set_bool(node, is_sheet)
        elif "final detail" in title:
            _set_bool(node, high_detail)
        elif any(k in title for k in ("coarse", "vecshape", "base mesh", "generator")):
            _set_bool(node, generator == "ve_shape")


def _patch_vram_nodes(g: Graph, vram_profile: str) -> None:
    low = "low" in vram_profile
    for class_type in ("Direct3DV3_11_Refine", "Direct3DV3_11_RefineMultiview"):
        for _nid, node in _of_type(g, class_type):
            if "gpu_memory" in node["inputs"]:
                node["inputs"]["gpu_memory"] = ("6GB" if "6gb" in vram_profile else "8GB") if low else "auto"
            if "fit_large_meshes" in node["inputs"]:
                node["inputs"]["fit_large_meshes"] = low


def _split_saved_mesh(g: Graph, prefix: str, fallback_faces: int) -> None:
    """Saves a high-poly bake source next to the Unreal-safe mesh, both from the same surface."""
    saves = [(nid, n) for nid, n in _of_type(g, SAVE_MESH_NODE)]
    main = [(nid, n) for nid, n in saves
            if "raw" not in _title(n) and "raw" not in str(n["inputs"].get("filename_prefix", "")).lower()]
    for nid, _node in saves:
        if main and nid != main[0][0]:
            g.pop(nid)  # raw multi-million-face duplicates are never imported
    if not main:
        return
    save_id, save = main[0]
    save["inputs"]["filename_prefix"] = prefix
    source = save["inputs"].get("mesh")
    decimate = g.get(source[0]) if _is_link(source) else None
    if not decimate or decimate["class_type"] != "DecimateMesh":
        return
    high_id, high_save_id = "slopydev_highpoly", "slopydev_save_highpoly"
    g[high_id] = copy.deepcopy(decimate)
    g[high_id]["inputs"]["target_face_count"] = HIGHPOLY_FACES
    g[high_save_id] = copy.deepcopy(save)
    g[high_save_id]["inputs"].update({"mesh": [high_id, 0], "filename_prefix": prefix + HIGHPOLY_SUFFIX})
    decimate["inputs"]["target_face_count"] = int(fallback_faces)
    decimate["inputs"]["mesh"] = [high_id, 0]


def _apply_seed(g: Graph, seed: int) -> None:
    for _nid, node in _of_type(g, "KSampler"):
        node["inputs"]["seed"] = int(seed)


def _generator_in(g: Graph) -> str:
    present = {node["class_type"] for _nid, node in _ordered(g)}
    if "Pixal3DMultiViewConditioning" in present:
        return "pixal3d_multiview"
    return next((name for name, node in GENERATOR_NODES.items() if node in present), "unknown")


def patch_sculpt_graph(
    graph: Graph,
    *,
    color_ref: str = "",
    clay_ref: str = "",
    sheet_ref: str = "",
    sheet_boxes: Sequence[Box] = (),
    base_generator: str = "trellis2",
    vram_profile: str = "full_quality_bf16",
    watertight: bool = True,
    fallback_faces: int = SAFE_IMPORT_FACES,
    seed: Optional[int] = None,
    filename_prefix: str = "slopydev_direct3d",
) -> PatchedGraph:
    """Returns the single branch of `graph` this job runs, plus what it could not honour."""
    warnings: List[str] = []
    g = copy.deepcopy(graph)
    for _nid, node in _ordered(g):
        node.setdefault("inputs", {})
    is_sheet = bool(sheet_ref)
    wanted = normalize_generator(base_generator)
    high_detail = "low" not in vram_profile and not is_sheet

    _patch_switches(g, wanted, is_sheet, high_detail, watertight)
    g = prune_to_saved_mesh(fold_switches(g))
    _assign_images(g, color_ref, clay_ref, sheet_ref)
    _patch_vram_nodes(g, vram_profile)
    if is_sheet and sheet_boxes and not apply_sheet_boxes(g, sheet_boxes):
        warnings.append("This workflow has no four matching crop nodes, so its own view crops were used.")
    _split_saved_mesh(g, filename_prefix, min(max(int(fallback_faces), 1000), SAFE_IMPORT_FACES))
    if seed is not None and seed >= 0:
        _apply_seed(g, seed)

    used = _generator_in(g)
    if not is_sheet and used != wanted:
        warnings.append(f"Base generator '{wanted}' is not part of this ComfyUI workflow; '{used}' was used instead.")
    solid = any(n["inputs"].get("sign_mode") == "solid" for _i, n in _of_type(g, "RemeshMesh"))
    if not watertight and solid:
        warnings.append("This workflow always closes the mesh (solid remesh), so watertight=false had no effect.")
    stages = [int(n["inputs"].get("resolution", 0)) for _i, n in _of_type(g, "Direct3DV3UpsampleStage")]
    return PatchedGraph(g, warnings, used, max(stages, default=0))


def missing_models(graph: Graph, object_info: Dict[str, Any]) -> List[str]:
    """Model files this graph names that the server does not list."""
    missing: List[str] = []
    for _nid, node in _ordered(graph):
        spec = (object_info.get(node["class_type"]) or {}).get("input") or {}
        for name, value in (node.get("inputs") or {}).items():
            if not isinstance(value, str) or not value.lower().endswith((".safetensors", ".gguf", ".ckpt", ".pth")):
                continue
            entry = (spec.get("required") or {}).get(name) or (spec.get("optional") or {}).get(name)
            options = _combo_options(entry)
            if options is not None and value not in options and value not in missing:
                missing.append(value)
    return missing


def _combo_options(entry: Any) -> Optional[List[Any]]:
    if not isinstance(entry, list) or not entry:
        return None
    if isinstance(entry[0], list):
        return entry[0]
    if len(entry) > 1 and isinstance(entry[1], dict) and isinstance(entry[1].get("options"), list):
        return entry[1]["options"]
    return None


# ---------------------------------------------------------------------------
# GLB inspection
# ---------------------------------------------------------------------------

class GlbInfo(NamedTuple):
    triangles: int
    minimum: Tuple[float, float, float]
    maximum: Tuple[float, float, float]
    has_uvs: bool
    images: int

    @property
    def center(self) -> Tuple[float, float, float]:
        lo, hi = self.minimum, self.maximum
        return ((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2)

    @property
    def size(self) -> Tuple[float, float, float]:
        lo, hi = self.minimum, self.maximum
        return (hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])


def read_glb_info(path: pathlib.Path) -> GlbInfo:
    """Reads triangle count and bounds from the GLB header. Raises ValueError for anything else."""
    with open(path, "rb") as handle:
        head = handle.read(20)
        if len(head) < 20 or head[:4] != b"glTF":
            raise ValueError(f"{path.name} is not a GLB file.")
        length, kind = struct.unpack("<I4s", head[12:20])
        if kind != b"JSON":
            raise ValueError(f"{path.name} has no JSON chunk.")
        doc = json.loads(handle.read(length).decode("utf-8"))
    accessors = doc.get("accessors") or []
    triangles, has_uvs = 0, False
    lows: List[Sequence[float]] = []
    highs: List[Sequence[float]] = []
    for mesh in doc.get("meshes") or []:
        for prim in mesh.get("primitives") or []:
            position = accessors[prim["attributes"]["POSITION"]]
            count = accessors[prim["indices"]]["count"] if "indices" in prim else position["count"]
            triangles += int(count) // 3
            has_uvs = has_uvs or "TEXCOORD_0" in prim["attributes"]
            if position.get("min") and position.get("max"):
                lows.append(position["min"])
                highs.append(position["max"])
    if triangles == 0 or not lows:
        raise ValueError(f"{path.name} contains no triangles.")
    minimum = tuple(min(float(low[i]) for low in lows) for i in range(3))
    maximum = tuple(max(float(high[i]) for high in highs) for i in range(3))
    return GlbInfo(triangles, minimum, maximum, has_uvs, len(doc.get("images") or []))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# FINISH graph
# ---------------------------------------------------------------------------

CROP_PAD = 1.1
CAMERA_FOV = 35.0
PROJECTION_SIZE = 2048
# Pixels cut off the picture's outline at PROJECTION_SIZE, so its background never bleeds onto the mesh.
# Tested on a real sculpt: 20 and 45 left a grey strip down the sides, 120 blurred more than needed.
EDGE_INSET = 80


def orthographic_camera(yaw: float, pitch: float, target: Sequence[float], half: float, distance: float) -> Dict[str, Any]:
    """CreateCameraInfo inputs for a camera showing `half` units above and below its target."""
    return {
        "mode": "orbit", "mode.yaw": yaw, "mode.pitch": pitch, "mode.distance": distance,
        "target_x": target[0], "target_y": target[1], "target_z": target[2], "roll": 0.0,
        "fov": CAMERA_FOV, "zoom": distance * math.tan(math.radians(CAMERA_FOV / 2)) / half,
        "camera_type": "orthographic",
    }


def _view_camera(info: GlbInfo, view: str) -> Dict[str, Any]:
    """Orthographic camera framing the mesh exactly like ImageCropToMask frames its picture."""
    width, height, depth = info.size
    across = width if view in ("front", "back") else depth
    half = max(across, height) * 0.5 * CROP_PAD
    return orthographic_camera(VIEW_YAW[view], 0.0, info.center, half, max(width, height, depth) * 4.0)


def build_finish_graph(
    *,
    mesh_ref: str,
    info: GlbInfo,
    views: Dict[str, str],
    sheet_boxes: Sequence[Box] = (),
    target_faces: int,
    texture_size: int = 2048,
    mirror_front_to_back: bool = True,
    front_camera: Optional[Dict[str, Any]] = None,
    back_camera: Optional[Dict[str, Any]] = None,
    is_round: bool = False,
    remove_background_model: str = "birefnet.safetensors",
    filename_prefix: str,
) -> Graph:
    """Turns a high-poly GLB already on the server into one game-ready textured GLB.

    `views` maps view name to an uploaded picture. A 4-view sheet passes the same picture for every view
    together with `sheet_boxes` in SHEET_ORDER. With a front picture only, `mirror_front_to_back` colours
    the unseen side from the mirrored picture; otherwise it takes colour grown from the seen side.
    `front_camera` and the opposite `back_camera` are for a picture that was not drawn straight from the front.
    `is_round` is for an object that looks the same from every side: its front picture then colours the sides too.
    """
    names = [name for name in SHEET_ORDER if name in views]
    if not names:
        raise ValueError("At least one reference view is needed to texture the mesh.")
    g: Graph = {}

    def add(nid: str, class_type: str, **inputs: Any) -> List[Any]:
        g[nid] = {"class_type": class_type, "inputs": inputs, "_meta": {"title": f"SLOPYDEV {nid}"}}
        return [nid, 0]

    loaded = add("load", "Load3DAdvanced", model_file=mesh_ref, viewport_state="", width=1024, height=1024)
    high = add("high", "Get3DComponents", model_3d=loaded)
    reduced = add("decimate", "DecimateMesh", mesh=high, target_face_count=int(target_faces), placement_mode="midpoint")
    unwrapped = add("unwrap", "UnwrapMesh", mesh=reduced, segmenter="pec", resolution=int(texture_size),
                    padding=4, weld_distance=0.0)
    low = add("smooth", "MeshSmoothNormals", mesh=unwrapped, crease_angle=180.0)
    normal = add("normal", "BakeNormalMapFromMesh", low_poly=low, high_poly=high, resolution=int(texture_size),
                 cage_distance=0.02, ignore_backfaces=True)
    occlusion = add("occlusion", "BakeAmbientOcclusion", low_poly=low, high_poly=high,
                    resolution=min(1024, int(texture_size)), samples=64, max_distance=0.3, strength=1.0, bias=0.01)
    remover = add("remover", "LoadBackgroundRemovalModel", bg_removal_name=remove_background_model)

    pictures: List[List[Any]] = []
    cameras: List[List[Any]] = []
    masks: List[List[Any]] = []

    turned = {"front": front_camera, "back": back_camera}

    def add_view(label: str, view: str, picture: List[Any], outline: List[Any]) -> None:
        mask = add(f"mask_{label}", "ImageToMask", image=outline, channel="red")
        masks.append(add(f"safe_{label}", "GrowMask", mask=mask, expand=-EDGE_INSET, tapered_corners=True))
        pictures.append(picture)
        cameras.append(add(f"camera_{label}", "CreateCameraInfo", **(turned.get(view) or _view_camera(info, view))))

    for name in names:
        picture = add(f"picture_{name}", "LoadImage", image=views[name])
        if sheet_boxes:
            x, y, w, h = sheet_boxes[SHEET_ORDER.index(name)]
            picture = add(f"view_{name}", CROP_NODE, image=picture,
                          crop_region={"x": x, "y": y, "width": w, "height": h})
        cutout = add(f"cutout_{name}", "RemoveBackground", bg_removal_model=remover, image=picture, resolution=1024)
        framed = add(f"framed_{name}", "ImageCropToMask", images=picture, masks=cutout, width=PROJECTION_SIZE,
                     height=PROJECTION_SIZE, pad_factor=CROP_PAD, grow_mask=0, background="#000000")
        cutout_image = add(f"cutout_image_{name}", "MaskToImage", mask=cutout)
        framed_mask = add(f"framed_mask_{name}", "ImageCropToMask", images=cutout_image, masks=cutout,
                          width=PROJECTION_SIZE, height=PROJECTION_SIZE, pad_factor=CROP_PAD, grow_mask=0,
                          background="#000000")
        add_view(name, name, framed, framed_mask)

    if names == ["front"] and mirror_front_to_back:
        mirrored = [add(f"mirrored_{part}", "ImageFlip", image=[f"{part}_front", 0], flip_method="y-axis: horizontally")
                    for part in ("framed", "framed_mask")]
        add_view("mirror", "back", *mirrored)
        if is_round:
            for side in ("left", "right"):
                add_view(f"side_{side}", side, framed, framed_mask)

    def batch(nid: str, class_type: str, slot: str, items: List[List[Any]]) -> List[Any]:
        if len(items) == 1:
            return items[0]
        return add(nid, class_type, **{f"{slot}{i}": item for i, item in enumerate(items)})

    all_cameras = batch("cameras", "BatchCameras", "cameras.camera_info", cameras)
    color = add("color", "BakeTextureFromViews", mesh=low, images=batch("pictures", "BatchImagesNode", "images.image", pictures),
                camera_info=all_cameras, mask=batch("masks", "BatchMasksNode", "masks.mask", masks),
                resolution=int(texture_size), blend_exponent=4.0, fill_unseen=True)
    roughness = add("roughness", "EmptyImage", width=64, height=64, batch_size=1, color=0xA6A6A6)
    metallic = add("metallic", "EmptyImage", width=64, height=64, batch_size=1, color=0)
    textured = add("textured", "ApplyTextureToMesh", mesh=low, base_color=color, metallic=metallic,
                   roughness=roughness, occlusion=occlusion, normal_map=normal)
    add("save", SAVE_MESH_NODE, mesh=textured, filename_prefix=filename_prefix + FINISHED_SUFFIX)

    # Silhouette pair for the alignment check, then a picture of the finished model.
    g["silhouette"] = {"class_type": "RenderMesh", "inputs": {
        "mesh": low, "mode": "solid", "width": 512, "height": 512, "background": "#000000",
        "camera_info": cameras[0]}, "_meta": {"title": "SLOPYDEV silhouette"}}
    silhouette = add("silhouette_image", "MaskToImage", mask=["silhouette", 1])
    add("check_mesh", "PreviewImage", images=silhouette)
    add("check_picture", "PreviewImage", images=[f"framed_mask_{names[0]}", 0])
    beauty = add("beauty_camera", "CreateCameraInfo", **{
        **_view_camera(info, "front"), "mode.yaw": 30.0, "mode.pitch": 12.0})
    render = add("beauty", "RenderMesh", mesh=textured, mode="texture", width=1024, height=1024,
                 background="#2A2D34", camera_info=beauty)
    add("preview", "PreviewImage", images=render)
    return g
