"""Finding a body's joints and moving the mannequin's skeleton onto them."""

from __future__ import annotations

import math
import pathlib
import sys
from typing import Dict, List

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/Python"))
import slopydev_character_fit as fit  # noqa: E402

NO_TURN = (0.0, 0.0, 0.0, 1.0)


def skeleton() -> Dict[str, fit.Bone]:
    left = {"upperarm": ("spine", (17, 0, 145)), "lowerarm": ("upperarm", (37, 0, 125)), "hand": ("lowerarm", (55, 0, 105)),
            "middle_03": ("hand", (66, 0, 92)), "thigh": ("pelvis", (10, 0, 92)), "calf": ("thigh", (12, 0, 50)),
            "foot": ("calf", (14, 0, 9)), "ball": ("foot", (15, 13, 2))}
    bones = {"pelvis": fit.Bone("", (0, 0, 95), NO_TURN), "spine": fit.Bone("pelvis", (0, 0, 120), NO_TURN)}
    for side, sign in fit.SIDES:
        for name, (parent, (x, y, z)) in left.items():
            bones[f"{name}_{side}"] = fit.Bone(parent if parent in ("pelvis", "spine") else f"{parent}_{side}", (sign * x, y, z), NO_TURN)
    return bones


def tube(a: fit.Vec, b: fit.Vec, radius: float) -> List[fit.Vec]:
    points = []
    for i in range(41):
        c = fit.mix(a, b, i / 40)
        points += [(c[0] + radius * math.cos(k), c[1] + radius * math.sin(k) * 0.7, c[2] + radius * math.sin(k) * 0.7)
                   for k in (j * math.pi / 8 for j in range(16))]
    return points


def body(arm_drop: float) -> List[fit.Vec]:
    """A body whose arms leave the shoulder at `arm_drop` degrees below level."""
    points = tube((0, 0, 95), (0, 0, 150), 14) + tube((0, 0, 160), (0, 0, 172), 8)
    drop = math.radians(arm_drop)
    for _side, sign in fit.SIDES:
        tip = (sign * (17 + 72 * math.cos(drop)), 0.0, 145 - 72 * math.sin(drop))
        points += tube((sign * 17, 0, 145), tip, 4) + tube((sign * 10, 0, 92), (sign * 20, 0, 6), 6) + tube((sign * 20, -6, 3), (sign * 22, 20, 3), 3)
    return points


@pytest.mark.parametrize("arm_drop", [30, 45, 60])
def test_arms_are_found_at_their_own_angle(arm_drop: float) -> None:
    ref = {n: b.position for n, b in skeleton().items()}
    joints = fit.find_joints(body(arm_drop), ref)
    for side, sign in fit.SIDES:
        x, _y, z = fit.sub(joints[f"hand_{side}"], joints[f"upperarm_{side}"])
        assert math.degrees(math.atan2(-z, sign * x)) == pytest.approx(arm_drop, abs=5)


def test_knees_and_ankles_follow_the_legs() -> None:
    joints = fit.find_joints(body(45), {n: b.position for n, b in skeleton().items()})
    assert joints["foot_l"][0] == pytest.approx(19.6, abs=1.5)
    assert joints["foot_r"][0] == pytest.approx(-19.6, abs=1.5)
    assert joints["ball_l"][1] > joints["foot_l"][1] + 6


def test_moved_skeleton_lands_on_the_joints() -> None:
    bones = skeleton()
    joints = fit.find_joints(body(60), {n: b.position for n, b in bones.items()})
    moved = fit.moved_bones(bones, fit.plan_moves(bones, joints))
    for name in ("upperarm_l", "lowerarm_l", "hand_l", "middle_03_l", "calf_r", "foot_r"):
        assert fit.length(fit.sub(moved[name].position, joints[name])) < 0.01, name
    assert moved["pelvis"] == bones["pelvis"]


def test_a_joint_given_by_hand_wins() -> None:
    ref = {n: b.position for n, b in skeleton().items()}
    assert fit.find_joints(body(45), ref, {"hand_l": (1.0, 2.0, 3.0)})["hand_l"] == (1.0, 2.0, 3.0)
    with pytest.raises(ValueError, match="Unknown joints: tail"):
        fit.find_joints(body(45), ref, {"tail": (0.0, 0.0, 0.0)})


def test_body_without_free_arms_is_refused() -> None:
    with pytest.raises(ValueError, match="A-pose"):
        fit.find_joints(tube((0, 0, 0), (0, 0, 180), 12), {n: b.position for n, b in skeleton().items()})


def test_body_is_scaled_and_put_on_the_ground() -> None:
    raw = [(p[0] * 0.01 + 5, p[1] * 0.01, p[2] * 0.01 - 1) for p in body(45)]
    factor, shift = fit.stand_on_ground(raw, 180.0)
    out = [fit.add(fit.scaled(p, factor), shift) for p in raw]
    assert min(p[2] for p in out) == pytest.approx(0, abs=1e-6) and max(p[2] for p in out) == pytest.approx(180)
    assert min(p[0] for p in out) == pytest.approx(-max(p[0] for p in out), abs=0.01)


@pytest.mark.parametrize("front, spin", [("+Y", 0), ("-X", 90), ("-Y", 180), ("+X", 270)])
def test_front_is_where_the_toes_point(front: str, spin: float) -> None:
    c, s = math.cos(math.radians(spin)), math.sin(math.radians(spin))
    assert fit.find_front([(c * x - s * y, s * x + c * y, z) for x, y, z in body(45)]) == front
