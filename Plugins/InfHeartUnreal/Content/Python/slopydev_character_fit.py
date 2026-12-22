"""Finds a body's joints and moves the Unreal mannequin's skeleton onto them. Plain Python, no Unreal.

The body stands in an A-pose, faces +Y, is Z-up with its feet at z=0, and its left side is +X.
All lengths are in centimeters.
"""

from __future__ import annotations

import math
from typing import Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple

Vec = Tuple[float, float, float]
Quat = Tuple[float, float, float, float]

SIDES: Tuple[Tuple[str, float], ...] = (("l", 1.0), ("r", -1.0))
LIMB_CHAINS: Tuple[Tuple[str, ...], ...] = tuple(
    tuple(f"{bone}_{side}" for bone in chain)
    for side, _sign in SIDES
    for chain in (("upperarm", "lowerarm", "hand", "middle_03"), ("thigh", "calf", "foot", "ball")))
ARM_SEARCH_RADIUS = 0.06
SLICE_HALF_HEIGHT = 0.012
MIN_SLICE_POINTS = 6


class Bone(NamedTuple):
    parent: str
    position: Vec
    rotation: Quat


class Move(NamedTuple):
    """Takes a point near a mannequin bone to the same place on the new body."""
    origin: Vec
    target: Vec
    turn: Quat
    scale: float

    def apply(self, point: Vec) -> Vec:
        return add(self.target, scaled(turned(self.turn, sub(point, self.origin)), self.scale))


def add(a: Vec, b: Vec) -> Vec:
    return a[0] + b[0], a[1] + b[1], a[2] + b[2]


def sub(a: Vec, b: Vec) -> Vec:
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def scaled(a: Vec, k: float) -> Vec:
    return a[0] * k, a[1] * k, a[2] * k


def dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a: Vec, b: Vec) -> Vec:
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def length(a: Vec) -> float:
    return math.sqrt(dot(a, a))


def unit(a: Vec) -> Vec:
    size = length(a)
    return scaled(a, 1.0 / size) if size > 1e-9 else (0.0, 0.0, 1.0)


def mix(a: Vec, b: Vec, t: float) -> Vec:
    return add(a, scaled(sub(b, a), t))


def quat_mul(a: Quat, b: Quat) -> Quat:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def turned(q: Quat, v: Vec) -> Vec:
    axis = (q[0], q[1], q[2])
    t = scaled(cross(axis, v), 2.0)
    return add(add(v, scaled(t, q[3])), cross(axis, t))


def turn_between(a: Vec, b: Vec) -> Quat:
    """The shortest turn from direction a to direction b."""
    a, b = unit(a), unit(b)
    w = 1.0 + dot(a, b)
    if w < 1e-6:
        side = unit(cross(a, (1.0, 0.0, 0.0) if abs(a[0]) < 0.9 else (0.0, 1.0, 0.0)))
        return side[0], side[1], side[2], 0.0
    x, y, z = cross(a, b)
    size = math.sqrt(x * x + y * y + z * z + w * w)
    return x / size, y / size, z / size, w / size


def _middle(points: Sequence[Vec]) -> Optional[Vec]:
    """Middle of the outline, so dense detail on one side does not pull it over."""
    if len(points) < MIN_SLICE_POINTS:
        return None
    lows = [min(p[i] for p in points) for i in range(3)]
    highs = [max(p[i] for p in points) for i in range(3)]
    return tuple((low + high) / 2.0 for low, high in zip(lows, highs))  # type: ignore[return-value]


def _fingertip(points: Sequence[Vec], sign: float, height: float) -> Vec:
    arm = [p for p in points if 0.25 * height < p[2] < 0.9 * height]
    outer = sorted(arm, key=lambda p: -sign * p[0])[:max(MIN_SLICE_POINTS, len(arm) // 400)]
    reach = _middle(outer)
    if reach is None or sign * reach[0] < 0.12 * height:
        raise ValueError("No arm found. The body must stand in an A-pose with both arms away from it.")
    # The hand hangs below its widest point, so take the lowest part of the outermost fifth of the arm.
    hand = [p for p in arm if sign * p[0] > 0.8 * sign * reach[0]]
    lowest = sorted(hand, key=lambda p: p[2])[:max(MIN_SLICE_POINTS, len(hand) // 50)]
    return _middle(lowest) or reach


def _arm_joints(points: Sequence[Vec], ref: Mapping[str, Vec], side: str, sign: float, height: float) -> Dict[str, Vec]:
    names = [f"{bone}_{side}" for bone in ("upperarm", "lowerarm", "hand", "middle_03")]
    shoulder, tip = ref[names[0]], _fingertip(points, sign, height)
    parts = [length(sub(ref[b], ref[a])) for a, b in zip(names, names[1:])]
    direction = unit(sub(tip, shoulder))
    total = length(sub(tip, shoulder))
    found = {names[0]: shoulder, names[3]: tip}
    walked = 0.0
    for name, part in zip(names[1:3], parts):
        walked += part
        guess = add(shoulder, scaled(direction, total * walked / sum(parts)))
        near = [p for p in points
                if abs(dot(sub(p, guess), direction)) < SLICE_HALF_HEIGHT * height
                and length(sub(p, guess)) < ARM_SEARCH_RADIUS * height]
        found[name] = _middle(near) or guess
    return found


def _leg_joints(points: Sequence[Vec], ref: Mapping[str, Vec], side: str, sign: float, height: float) -> Dict[str, Vec]:
    leg = [p for p in points if sign * p[0] > 0 and p[2] < 0.4 * height]
    found = {f"thigh_{side}": ref[f"thigh_{side}"]}
    for bone in ("calf", "foot"):
        name = f"{bone}_{side}"
        level = ref[name][2]
        middle = _middle([p for p in leg if abs(p[2] - level) < SLICE_HALF_HEIGHT * height])
        found[name] = (middle[0], middle[1], level) if middle else ref[name]
    ankle, sole = found[f"foot_{side}"], [p for p in leg if p[2] < 0.04 * height]
    ref_ball = ref[f"ball_{side}"]
    front = _middle(sorted(sole, key=lambda p: -p[1])[:max(MIN_SLICE_POINTS, len(sole) // 20)])
    found[f"ball_{side}"] = mix(ankle, (front[0], front[1], ref_ball[2]), 0.62) if front else ref_ball
    found[f"ball_{side}"] = (found[f"ball_{side}"][0], found[f"ball_{side}"][1], ref_ball[2])
    return found


def find_joints(points: Sequence[Vec], ref: Mapping[str, Vec], overrides: Optional[Mapping[str, Vec]] = None) -> Dict[str, Vec]:
    """Joint positions of the body. `ref` holds the mannequin's joints, already scaled to the body's height."""
    height = max(p[2] for p in points)
    found: Dict[str, Vec] = {}
    for side, sign in SIDES:
        found.update(_arm_joints(points, ref, side, sign, height))
        found.update(_leg_joints(points, ref, side, sign, height))
    unknown = set(overrides or {}) - set(ref)
    if unknown:
        raise ValueError(f"Unknown joints: {', '.join(sorted(unknown))}")
    found.update(overrides or {})
    return found


def plan_moves(bones: Mapping[str, Bone], joints: Mapping[str, Vec]) -> Dict[str, Move]:
    """One move per bone. A bone without a joint of its own follows its nearest parent that has one."""
    fitted: Dict[str, Move] = {}
    for chain in LIMB_CHAINS:
        for bone, child in zip(chain, chain[1:]):
            old = sub(bones[child].position, bones[bone].position)
            new = sub(joints[child], joints[bone])
            fitted[bone] = Move(bones[bone].position, joints[bone], turn_between(old, new), length(new) / max(length(old), 1e-6))
        # The last joint only marks where the chain ends, so what hangs on it keeps its shape.
    still = Move((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0), 1.0)
    moves: Dict[str, Move] = {}
    for name in bones:
        walker = name
        while walker in bones and walker not in fitted:
            walker = bones[walker].parent
        moves[name] = fitted.get(walker, still)
    return moves


def moved_bones(bones: Mapping[str, Bone], moves: Mapping[str, Move]) -> Dict[str, Bone]:
    return {name: Bone(b.parent, moves[name].apply(b.position), quat_mul(moves[name].turn, b.rotation))
            for name, b in bones.items()}


def blend(point: Vec, weights: Sequence[Tuple[str, float]], moves: Mapping[str, Move]) -> Vec:
    """Moves one mannequin point with the bones that hold it."""
    total = sum(w for _name, w in weights)
    if total <= 0.0:
        return point
    out: Vec = (0.0, 0.0, 0.0)
    for name, weight in weights:
        out = add(out, scaled(moves[name].apply(point), weight / total))
    return out


def scale_bones(bones: Mapping[str, Bone], factor: float) -> Dict[str, Bone]:
    return {name: Bone(b.parent, scaled(b.position, factor), b.rotation) for name, b in bones.items()}


def stand_on_ground(points: Sequence[Vec], height: float) -> Tuple[float, Vec]:
    """Scale and shift that make the body `height` tall, centered, with its feet at z=0."""
    low, high = min(p[2] for p in points), max(p[2] for p in points)
    if high - low <= 0.0:
        raise ValueError("The mesh is empty or flat.")
    factor = height / (high - low)
    head: List[Vec] = [p for p in points if p[2] > low + 0.9 * (high - low)]
    feet: List[Vec] = [p for p in points if p[2] < low + 0.1 * (high - low)]
    head_x = (min(p[0] for p in head) + max(p[0] for p in head)) / 2.0
    ankles = _middle(feet) or (head_x, 0.0, 0.0)
    head_y = (min(p[1] for p in head) + max(p[1] for p in head)) / 2.0
    return factor, (-factor * head_x, -factor * (head_y + ankles[1]) / 2.0, -factor * low)


def find_front(points: Sequence[Vec]) -> str:
    """The axis the body faces: across the spread of its arms, on the side its toes point to."""
    low, high = min(p[2] for p in points), max(p[2] for p in points)
    height = high - low
    spans = [max(p[i] for p in points) - min(p[i] for p in points) for i in (0, 1)]
    forward = 0 if spans[1] > spans[0] else 1
    sole = _middle([p for p in points if p[2] < low + 0.03 * height])
    shin = _middle([p for p in points if low + 0.12 * height < p[2] < low + 0.16 * height])
    if sole is None or shin is None:
        raise ValueError("The feet could not be found. Say which way the body faces.")
    return ("+" if sole[forward] > shin[forward] else "-") + "XY"[forward]
