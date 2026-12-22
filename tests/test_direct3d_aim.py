"""Finding the angle a reference picture was drawn from (slopydev_direct3d_aim.py)."""

from __future__ import annotations

import json
import math
import pathlib
import struct
import sys
from typing import List, Tuple

import pytest

BRIDGE = pathlib.Path(__file__).resolve().parents[1] / "Plugins" / "InfHeartUnreal" / "Content" / "Bridge"
sys.path.insert(0, str(BRIDGE))

import slopydev_direct3d_aim as aim  # noqa: E402
import slopydev_direct3d_graph as d3dgraph  # noqa: E402

PIL_Image = pytest.importorskip("PIL.Image")
from PIL import ImageDraw  # noqa: E402

BOX: List[Tuple[float, float, float]] = [(x, y, z) for x in (-0.4, 0.4) for y in (-0.5, 0.5) for z in (-0.3, 0.3)]


def write_glb(path: pathlib.Path, points: List[Tuple[float, float, float]]) -> pathlib.Path:
    body = b"".join(struct.pack("<3f", *p) for p in points)
    doc = {"accessors": [{"bufferView": 0, "componentType": 5126, "count": len(points), "type": "VEC3"}],
           "bufferViews": [{"buffer": 0, "byteLength": len(body)}],
           "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}]}
    text = json.dumps(doc).encode()
    text += b" " * (-len(text) % 4)
    path.write_bytes(b"glTF" + struct.pack("<II", 2, 28 + len(text) + len(body)) + struct.pack("<I4s", len(text), b"JSON")
                     + text + struct.pack("<I4s", len(body), b"BIN\0") + body)
    return path


def drawing(path: pathlib.Path, shift: int, line: str, fill: str) -> pathlib.Path:
    """An egg outline with a pattern inside that `shift` moves sideways."""
    image = PIL_Image.new("RGB", (256, 256), aim.KEY_COLOR)
    draw = ImageDraw.Draw(image)
    draw.ellipse((40, 12, 216, 244), fill=fill)
    for x, y in ((90, 70), (130, 110), (100, 160), (150, 180)):
        draw.ellipse((x + shift, y, x + shift + 24, y + 24), outline=line, width=4)
    image.save(path)
    return path


def scores_with(**best: float) -> List[float]:
    scores = [0.0] * len(aim.COARSE.angles())
    for key, value in best.items():
        yaw, pitch = (float(part) for part in key[1:].split("_"))
        scores[aim.COARSE.angles().index((yaw, pitch))] = value
    return scores


def test_clearly_better_angle_is_chosen():
    chosen = aim.choose_aim(scores_with(a0_0=0.03, a25_20=0.37))
    assert (chosen.yaw, chosen.pitch) == (25.0, 20.0)


@pytest.mark.parametrize("front, other", [(0.60, 0.62), (0.02, 0.20)], ids=["front-as-good", "no-clear-match"])
def test_front_picture_stays_straight(front, other):
    chosen = aim.choose_aim(scores_with(a0_0=front, a25_20=other))
    assert (chosen.yaw, chosen.pitch) == (0.0, 0.0)


def test_fine_sweep_narrows_the_angle_down():
    rough = aim.Aim(25.0, 20.0, 0.37, 0.03)
    sweep = aim.fine_sweep(rough.yaw, rough.pitch)
    scores = [1.0 if angle == (27.0, 18.0) else 0.0 for angle in sweep.angles()]
    fine = aim.refine_aim(rough, sweep, scores)
    assert (fine.yaw, fine.pitch, fine.front_score) == (27.0, 18.0, 0.03)


def test_matching_ignores_colour_but_not_position(tmp_path):
    picture = drawing(tmp_path / "p.png", 0, "#402000", "#D0A040")
    same = drawing(tmp_path / "same.png", 0, "#9090FF", "#6070C0")
    moved = drawing(tmp_path / "moved.png", 14, "#9090FF", "#6070C0")
    right, wrong = aim.score_views(picture, [same, moved])
    assert right > 0.8 and right > wrong + 0.3


def test_straight_camera_equals_the_plain_front_camera():
    info = d3dgraph.GlbInfo(12, (-0.4, -0.5, -0.3), (0.4, 0.5, 0.3), False, 0)
    plain = d3dgraph._view_camera(info, "front")
    turned = aim.framed_camera(BOX, 0.0, 0.0)
    half = [c["mode.distance"] * math.tan(math.radians(c["fov"] / 2)) / c["zoom"] for c in (plain, turned)]
    assert half[0] == pytest.approx(half[1])
    assert [turned[k] for k in ("target_x", "target_y", "target_z")] == pytest.approx([0, 0, 0])


def test_turned_camera_frames_the_wider_outline():
    turned = aim.framed_camera(BOX, 45.0, 0.0)
    half = turned["mode.distance"] * math.tan(math.radians(turned["fov"] / 2)) / turned["zoom"]
    assert half == pytest.approx(max(1.0, 1.4 * math.sqrt(0.5)) * 0.5 * d3dgraph.CROP_PAD)


def test_points_are_read_from_a_glb(tmp_path):
    points = aim.read_glb_points(write_glb(tmp_path / "box.glb", BOX))
    assert points == [pytest.approx(p) for p in BOX]


def test_glb_without_vertices_is_an_error(tmp_path):
    with pytest.raises(ValueError, match="no readable vertex"):
        aim.read_glb_points(write_glb(tmp_path / "empty.glb", []))


def test_graph_renders_one_view_per_angle():
    graph = aim.build_aim_graph("m.glb [output]", "p.png", BOX, aim.COARSE)
    rigs = [n["inputs"] for n in graph.values() if n["class_type"] == "CreateCameraOrbit"]
    assert sum(r["count"] for r in rigs) == len(aim.COARSE.angles()) == 100
    assert {(r["start_yaw"], r["yaw"]) for r in rigs} == {(-60.0, 120.0)}
    assert all(link[0] in graph for n in graph.values() for link in n["inputs"].values() if isinstance(link, list))


def ring(height: float, radius: float, count: int = 64) -> List[Tuple[float, float, float]]:
    return [(radius * math.cos(2 * math.pi * i / count), height, radius * math.sin(2 * math.pi * i / count)) for i in range(count)]


BARREL = [point for step in range(40) for point in ring(step / 39 - 0.5, 0.3 + 0.1 * math.sin(math.pi * step / 39))]


def test_a_barrel_looks_the_same_from_every_side() -> None:
    assert aim.is_round(BARREL)


@pytest.mark.parametrize("points", [
    BOX,
    [(x * scale, y, z * scale) for x, y, z in BARREL for scale in (1.0,)] + [(0.6, y / 50, 0.0) for y in range(-10, 10)],  # a handle
    [(x, y, z * 0.7) for x, y, z in BARREL],  # flattened
    [],
])
def test_other_shapes_do_not(points: List[Tuple[float, float, float]]) -> None:
    assert not aim.is_round(points)
