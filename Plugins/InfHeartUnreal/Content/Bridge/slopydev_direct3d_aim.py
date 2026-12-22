"""Finds the angle a reference picture was drawn from, so its colours land where the sculpt has the details.

The sculpt always faces front, but many pictures show the object turned or slightly from above. Projected
straight from the front, such a picture paints every detail beside its carving. This renders the bare sculpt
from many angles in one ComfyUI run and picks the one whose inner edges and outline match the picture best.
"""

from __future__ import annotations

import array
import json
import math
import pathlib
import struct
import sys
from typing import Any, Dict, List, NamedTuple, Sequence, Tuple

try:
    from PIL import Image, ImageChops, ImageFilter
except Exception:
    Image = None

import slopydev_direct3d_graph as d3dgraph

VIEW_SIZE = 256
COMPARE_SIZE = 96
# A turned angle must beat the straight one by this much, so plain front pictures stay untouched.
MIN_GAIN = 0.05
# Below this the picture and the sculpt share too few edges to tell the angle.
MIN_SCORE = 0.25
KEY_COLOR = "#FF00FF"
MAX_POINTS = 60000
# Round check: slices along the height, each split into sectors. Measured on real sculpts: a barrel varies
# by 0.01 and an egg by 0.10, a square crate by 0.29 and a chest or statue by 0.7 or more.
ROUND_SLICES = 12
ROUND_SECTORS = 16
ROUND_LIMIT = 0.12

Point = Tuple[float, float, float]


class Sweep(NamedTuple):
    """Angles to try: every yaw at every pitch."""
    first_yaw: float
    yaw_step: float
    yaw_count: int
    pitches: Tuple[float, ...]

    def angles(self) -> List[Tuple[float, float]]:
        """(yaw, pitch) in the order the aim graph renders them."""
        return [(self.first_yaw + self.yaw_step * i, pitch) for pitch in self.pitches for i in range(self.yaw_count)]


COARSE = Sweep(-60.0, 5.0, 25, (0.0, 10.0, 20.0, 30.0))


def fine_sweep(yaw: float, pitch: float) -> Sweep:
    return Sweep(yaw - 5.0, 1.0, 11, tuple(pitch + offset for offset in (-8.0, -6.0, -4.0, -2.0, 0.0, 2.0, 4.0, 6.0, 8.0)))


class Aim(NamedTuple):
    yaw: float = 0.0
    pitch: float = 0.0
    score: float = 0.0
    front_score: float = 0.0


def read_glb_points(path: pathlib.Path) -> List[Point]:
    """Vertex positions of a GLB, thinned out evenly to at most MAX_POINTS."""
    raw = path.read_bytes()
    json_length = struct.unpack_from("<I", raw, 12)[0]
    doc = json.loads(raw[20:20 + json_length].decode("utf-8"))
    binary = 20 + json_length + 8
    points: List[Point] = []
    for mesh in doc.get("meshes") or []:
        for prim in mesh.get("primitives") or []:
            accessor = doc["accessors"][prim["attributes"]["POSITION"]]
            if "bufferView" not in accessor or accessor.get("componentType") != 5126:
                continue
            view = doc["bufferViews"][accessor["bufferView"]]
            start = binary + int(view.get("byteOffset") or 0) + int(accessor.get("byteOffset") or 0)
            stride = int(view.get("byteStride") or 12)
            count = int(accessor["count"])
            floats = array.array("f")
            floats.frombytes(raw[start:start + (stride * (count - 1) + 12)] if count else b"")
            if sys.byteorder == "big":
                floats.byteswap()
            step = stride // 4
            points.extend((floats[i], floats[i + 1], floats[i + 2]) for i in range(0, count * step, step))
    if not points:
        raise ValueError(f"{path.name} has no readable vertex positions")
    return points[::max(1, math.ceil(len(points) / MAX_POINTS))]


def is_round(points: Sequence[Point]) -> bool:
    """True if the mesh looks the same from every side, like a barrel, a pot or a column."""
    if not points:
        return False
    low, high = ([pick(q[i] for q in points) for i in range(3)] for pick in (min, max))
    middle_x, middle_z = (low[0] + high[0]) / 2, (low[2] + high[2]) / 2
    height = (high[1] - low[1]) or 1.0
    reach = [[0.0] * ROUND_SECTORS for _ in range(ROUND_SLICES)]
    for x, y, z in points:
        part = min(ROUND_SLICES - 1, int((y - low[1]) / height * ROUND_SLICES))
        turn = (math.atan2(z - middle_z, x - middle_x) + math.pi) / (2 * math.pi)
        sector = int(turn * ROUND_SECTORS) % ROUND_SECTORS
        reach[part][sector] = max(reach[part][sector], math.hypot(x - middle_x, z - middle_z))
    return all(max(radii) - min(radii) <= ROUND_LIMIT * max(radii) and max(radii) > 0 for radii in reach)


def framed_camera(points: Sequence[Point], yaw: float, pitch: float) -> Dict[str, Any]:
    """Orthographic camera that frames the mesh from any angle exactly like ImageCropToMask frames a picture."""
    y, p = math.radians(yaw), math.radians(pitch)
    right = (math.cos(y), 0.0, -math.sin(y))
    up = (-math.sin(p) * math.sin(y), math.cos(p), -math.sin(p) * math.cos(y))
    back = (math.cos(p) * math.sin(y), math.sin(p), math.cos(p) * math.cos(y))
    spans = []
    for axis in (right, up, back):
        along = [axis[0] * q[0] + axis[1] * q[1] + axis[2] * q[2] for q in points]
        spans.append((min(along), max(along)))
    middle = [(low + high) / 2 for low, high in spans]
    target = [right[i] * middle[0] + up[i] * middle[1] + back[i] * middle[2] for i in range(3)]
    half = max(high - low for low, high in spans[:2]) * 0.5 * d3dgraph.CROP_PAD
    distance = max(high - low for low, high in spans) * 4.0
    return d3dgraph.orthographic_camera(yaw, pitch, target, half, distance)


def build_aim_graph(mesh_ref: str, picture_ref: str, points: Sequence[Point], sweep: Sweep,
                    remove_background_model: str = "birefnet.safetensors") -> Dict[str, Any]:
    """Renders the bare sculpt from every angle of the sweep, framed like the picture."""
    g: Dict[str, Any] = {}

    def add(nid: str, class_type: str, **inputs: Any) -> List[Any]:
        g[nid] = {"class_type": class_type, "inputs": inputs, "_meta": {"title": f"SLOPYDEV aim {nid}"}}
        return [nid, 0]

    middle = [(min(q[i] for q in points) + max(q[i] for q in points)) / 2 for i in range(3)]
    radius = max(math.dist(q, middle) for q in points) * 1.02
    mesh = add("mesh", "Get3DComponents", model_3d=add(
        "load", "Load3DAdvanced", model_file=mesh_ref, viewport_state="", width=1024, height=1024))
    rigs: Dict[str, Any] = {}
    for index, pitch in enumerate(sweep.pitches):
        first = add(f"camera_{index}", "CreateCameraInfo",
                    **d3dgraph.orthographic_camera(0.0, pitch, middle, radius, radius * 6))
        rigs[f"cameras.camera_info{index}"] = add(
            f"rig_{index}", "CreateCameraOrbit", camera_info=first, count=sweep.yaw_count,
            yaw=sweep.yaw_step * (sweep.yaw_count - 1), pitch=0.0, poles="none", start_yaw=sweep.first_yaw,
            start_pitch=0.0)
    views = add("views", "RenderMesh", mesh=mesh, mode="normal", width=2 * VIEW_SIZE, height=2 * VIEW_SIZE,
                background="#000000", camera_info=add("rigs", "BatchCameras", **rigs))
    picture = add("picture", "LoadImage", image=picture_ref)
    cutout = add("cutout", "RemoveBackground", image=picture, resolution=1024, bg_removal_model=add(
        "remover", "LoadBackgroundRemovalModel", bg_removal_name=remove_background_model))
    for name, image, mask in (("aim_views", views, ["views", 1]), ("aim_picture", picture, cutout)):
        add(name, "PreviewImage", images=add(
            f"framed_{name}", "ImageCropToMask", images=image, masks=mask, width=VIEW_SIZE, height=VIEW_SIZE,
            pad_factor=d3dgraph.CROP_PAD, grow_mask=0, background=KEY_COLOR))
    return g


class _Look(NamedTuple):
    edges: List[int]
    inside: List[int]
    outline: Any


def _look(path: pathlib.Path) -> _Look:
    """Inner edges and outline of a framed picture whose background is KEY_COLOR."""
    with Image.open(path) as opened:
        picture = opened.convert("RGB").resize((VIEW_SIZE, VIEW_SIZE))
    red, green, blue = picture.split()
    keyed = ImageChops.darker(ImageChops.darker(red, blue), ImageChops.invert(green))
    outline = keyed.point(lambda v: 0 if v > 200 else 255)
    soft = picture.filter(ImageFilter.GaussianBlur(1.0))
    low, high = soft.filter(ImageFilter.MinFilter(3)), soft.filter(ImageFilter.MaxFilter(3))
    channels = ImageChops.difference(high, low).split()
    strength = ImageChops.lighter(ImageChops.lighter(channels[0], channels[1]), channels[2])
    inside = outline.filter(ImageFilter.MinFilter(17))
    edges = ImageChops.multiply(strength, inside.point(lambda v: 255 if v else 0)).filter(ImageFilter.GaussianBlur(2.0))
    small = (COMPARE_SIZE, COMPARE_SIZE)
    return _Look(list(edges.resize(small, Image.BOX).tobytes()), list(inside.resize(small, Image.BOX).tobytes()),
                 outline.resize(small, Image.BOX))


def _similarity(a: _Look, b: _Look) -> float:
    """Correlation of the inner edges (-1..1), scaled down when the outlines differ."""
    pairs = [(x, y) for x, y, m, n in zip(a.edges, b.edges, a.inside, b.inside) if m > 250 and n > 250]
    if len(pairs) < COMPARE_SIZE:
        return 0.0
    mean_x, mean_y = (sum(p[i] for p in pairs) / len(pairs) for i in (0, 1))
    spread_x = math.sqrt(sum((x - mean_x) ** 2 for x, _y in pairs))
    spread_y = math.sqrt(sum((y - mean_y) ** 2 for _x, y in pairs))
    if spread_x < 1e-6 or spread_y < 1e-6:
        return 0.0
    together = sum((x - mean_x) * (y - mean_y) for x, y in pairs)
    overlap = sum(ImageChops.darker(a.outline, b.outline).tobytes())
    union = sum(ImageChops.lighter(a.outline, b.outline).tobytes())
    return together / (spread_x * spread_y) * (overlap / union if union else 0.0)


def score_views(picture: pathlib.Path, views: Sequence[pathlib.Path]) -> List[float]:
    wanted = _look(picture)
    return [_similarity(wanted, _look(view)) for view in views]


def choose_aim(scores: Sequence[float]) -> Aim:
    """The best angle, or straight from the front unless another one is clearly better."""
    angles = COARSE.angles()
    if len(scores) != len(angles):
        return Aim()
    front = scores[angles.index((0, 0))]
    best = max(range(len(scores)), key=scores.__getitem__)
    if scores[best] < MIN_SCORE or scores[best] - front < MIN_GAIN:
        return Aim(0.0, 0.0, front, front)
    return Aim(*angles[best], scores[best], front)


def refine_aim(aim: Aim, sweep: Sweep, scores: Sequence[float]) -> Aim:
    angles = sweep.angles()
    if len(scores) != len(angles):
        return aim
    best = max(range(len(scores)), key=scores.__getitem__)
    return aim._replace(yaw=angles[best][0], pitch=angles[best][1], score=scores[best])
