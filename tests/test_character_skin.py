"""Points below the armpit follow the arm or the torso, never the neighbour across the gap."""

from __future__ import annotations

import math
import pathlib
import sys
from typing import List, Tuple

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/Python"))
import slopydev_character_fit as fit  # noqa: E402
import slopydev_character_skin as skin  # noqa: E402

NO_TURN = (0.0, 0.0, 0.0, 1.0)
JOINTS = {f"{n}_{s}": (k * x, 0.0, z) for s, k in fit.SIDES
          for n, x, z in (("upperarm", 19, 145), ("lowerarm", 31, 117), ("hand", 43, 91), ("middle_03", 44, 73))}
PARENTS = {"upperarm": "spine_03", "lowerarm": "upperarm", "hand": "lowerarm", "middle_03": "hand"}
BONES = {"pelvis": fit.Bone("", (0, 0, 95), NO_TURN), "spine_03": fit.Bone("pelvis", (0, 0, 130), NO_TURN)}
BONES.update({n: fit.Bone(PARENTS[n[:-2]] if n[:-2] == "upperarm" else PARENTS[n[:-2]] + n[-2:], p, NO_TURN) for n, p in JOINTS.items()})


JOIN_HEIGHT = 125.0


def sheet() -> Tuple[List[fit.Vec], List[Tuple[int, int, int]]]:
    """A flat front of a body: a wide torso and two wide arms that join it at JOIN_HEIGHT and above."""
    xs = range(-50, 51, 2)
    points = [(float(x), 0.0, float(z)) for z in range(1, 180, 2) for x in xs]
    index = {(p[0], p[2]): i for i, p in enumerate(points)}

    def solid(x: float, z: float) -> bool:
        return abs(x) <= 16 or (abs(x) >= 20 and 70 < z < 160) or (JOIN_HEIGHT <= z < 160)

    faces = []
    for x, _y, z in points:
        corners = [(x, z), (x + 2, z), (x + 2, z + 2), (x, z + 2)]
        if all(c in index and solid(*c) for c in corners):
            a, b, c, d = (index[c] for c in corners)
            faces += [(a, b, c), (a, c, d)]
    used = sorted({i for f in faces for i in f})
    renumber = {old: new for new, old in enumerate(used)}
    return [points[i] for i in used], [(renumber[a], renumber[b], renumber[c]) for a, b, c in faces]


POINTS, FACES = sheet()


def fixed(point: fit.Vec, copied: skin.Weights) -> skin.Weights:
    index = POINTS.index(point)
    return skin.part_arms_from_torso(POINTS, FACES, [copied] * len(POINTS), JOINTS, BONES, 182.0)[index]


@pytest.mark.parametrize("sign, side", [(1, "l"), (-1, "r")])
def test_ribs_let_go_of_the_arm(sign: int, side: str) -> None:
    assert fixed((sign * 16.0, 0.0, 111.0), {f"lowerarm_{side}": 0.7, "spine_03": 0.3}) == {"spine_03": pytest.approx(1.0)}


def test_ribs_held_only_by_the_arm_go_to_the_chest() -> None:
    assert fixed((16.0, 0.0, 111.0), {"lowerarm_l": 1.0}) == {skin.FALLBACK_BONE: 1.0}


@pytest.mark.parametrize("x", [20.0, 34.0, 50.0])
def test_the_whole_arm_lets_go_of_the_ribs_however_wide_it_is(x: float) -> None:
    assert fixed((x, 0.0, 111.0), {"spine_03": 0.6, "lowerarm_l": 0.4}) == {"lowerarm_l": pytest.approx(1.0)}


def test_shoulder_keeps_its_own_blend() -> None:
    copied = {"spine_03": 0.6, "upperarm_l": 0.4}
    assert fixed((14.0, 0.0, 147.0), copied) == pytest.approx(copied)


def test_arm_and_torso_meet_where_the_surfaces_join() -> None:
    near = skin._neighbors(len(POINTS), FACES)
    hand, hips = POINTS.index((42.0, 0.0, 91.0)), POINTS.index((0.0, 0.0, 95.0))
    assert skin.meeting_height(POINTS, near, hand, hips) == JOIN_HEIGHT


def test_weights_always_add_up_and_stay_within_the_limit() -> None:
    many = {**{f"b{i}": 0.05 for i in range(12)}, "upperarm_l": 0.4}
    for out in skin.part_arms_from_torso(POINTS, FACES, [many] * len(POINTS), JOINTS, BONES, 182.0):
        assert sum(out.values()) == pytest.approx(1.0) and len(out) <= skin.MAX_BONES_PER_POINT


def test_input_is_left_alone() -> None:
    copied = {"lowerarm_l": 1.0}
    fixed((16.0, 0.0, 111.0), copied)
    assert copied == {"lowerarm_l": 1.0}
