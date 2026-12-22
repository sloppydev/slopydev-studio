"""Stops ribs from following the arms. Plain Python, no Unreal.

Skin weights are copied from the closest point of the mannequin. In an A-pose the arm hangs close to the
ribs, so some of the copies jump across the gap and the armor stretches like a wing when the arm goes up.
"""

from __future__ import annotations

import heapq
import math
from typing import Dict, FrozenSet, Iterable, List, Mapping, Sequence, Set, Tuple

import slopydev_character_fit as fit

Weights = Dict[str, float]

# Shares of the body's height.
SHOULDER_MARGIN = 0.025
MEETING_MARGIN = 0.002
MAX_BONES_PER_POINT = 8
FALLBACK_BONE = "spine_03"


def arm_bones(bones: Mapping[str, fit.Bone], side: str) -> FrozenSet[str]:
    """Everything that hangs on this upper arm, itself included."""
    def hangs_on_arm(name: str) -> bool:
        while name in bones:
            if name == f"upperarm_{side}":
                return True
            name = bones[name].parent
        return False
    return frozenset(name for name in bones if hangs_on_arm(name))


def _ramp(value: float, start: float, end: float) -> float:
    t = min(1.0, max(0.0, (value - start) / (end - start)))
    return t * t * (3.0 - 2.0 * t)


def _tidy(weights: Weights) -> Weights:
    kept = sorted(((n, w) for n, w in weights.items() if w > 1e-4), key=lambda item: -item[1])[:MAX_BONES_PER_POINT]
    total = sum(w for _n, w in kept)
    return {n: w / total for n, w in kept} if total > 0.0 else {FALLBACK_BONE: 1.0}


def _split(weights: Weights, arm: FrozenSet[str], limb_share: float, strength: float, arm_bone: str) -> Weights:
    """Moves the arm's part of the weights toward limb_share. strength 0 leaves the copy as it was."""
    held = sum(w for n, w in weights.items() if n in arm)
    wanted = held + (limb_share - held) * strength
    rest = 1.0 - held
    out = {n: w * (wanted / held if n in arm else (1.0 - wanted) / rest)
           for n, w in weights.items() if (held if n in arm else rest) > 1e-6}
    if held <= 1e-6 and wanted > 0.0:
        out[arm_bone] = wanted
    if rest <= 1e-6 and wanted < 1.0:
        out[FALLBACK_BONE] = 1.0 - wanted
    return out


def _nearest(points: Sequence[fit.Vec], goal: fit.Vec) -> int:
    return min(range(len(points)), key=lambda i: fit.length(fit.sub(points[i], goal)))


def _neighbors(count: int, triangles: Sequence[Tuple[int, int, int]]) -> List[Set[int]]:
    near: List[Set[int]] = [set() for _ in range(count)]
    for a, b, c in triangles:
        near[a].update((b, c))
        near[b].update((a, c))
        near[c].update((a, b))
    return near


def meeting_height(points: Sequence[fit.Vec], near: Sequence[Set[int]], hand: int, hips: int) -> float:
    """Height at which the arm's surface joins the torso's, filling the body from the feet up like water."""
    group = list(range(len(points)))

    def leader(i: int) -> int:
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i

    wet = [False] * len(points)
    for index in sorted(range(len(points)), key=lambda i: points[i][2]):
        wet[index] = True
        for other in near[index]:
            if wet[other]:
                group[leader(index)] = leader(other)
        if wet[hand] and wet[hips] and leader(hand) == leader(hips):
            return points[index][2]
    return max(p[2] for p in points)


def _flood(points: Sequence[fit.Vec], near: Sequence[Set[int]], start: int, below: float) -> Set[int]:
    found, waiting = {start}, [start]
    while waiting:
        for other in near[waiting.pop()]:
            if other not in found and points[other][2] < below:
                found.add(other)
                waiting.append(other)
    return found


def _walk(points: Sequence[fit.Vec], near: Sequence[Set[int]], starts: Iterable[int], top: float) -> Dict[int, float]:
    """Distance along the surface from the starts to every point below top."""
    best = {i: 0.0 for i in starts}
    queue = [(0.0, i) for i in best]
    heapq.heapify(queue)
    while queue:
        distance, index = heapq.heappop(queue)
        if distance > best[index]:
            continue
        for other in near[index]:
            further = distance + fit.length(fit.sub(points[other], points[index]))
            if points[other][2] < top and further < best.get(other, math.inf):
                best[other] = further
                heapq.heappush(queue, (further, other))
    return best


def _nearest_arm_bone(point: fit.Vec, chain: Sequence[str], joints: Mapping[str, fit.Vec]) -> str:
    return min(chain[:-1], key=lambda name: fit.length(fit.sub(point, fit.mix(
        joints[name], joints[chain[chain.index(name) + 1]], 0.5))))


def part_arms_from_torso(points: Sequence[fit.Vec], triangles: Sequence[Tuple[int, int, int]], weights: Sequence[Weights],
                         joints: Mapping[str, fit.Vec], bones: Mapping[str, fit.Bone], height: float) -> List[Weights]:
    """New weights where every point below the shoulder follows the arm or the torso, whichever it is part of."""
    near = _neighbors(len(points), triangles)
    out = list(weights)
    for side, sign in fit.SIDES:
        chain = [f"{b}_{side}" for b in ("upperarm", "lowerarm", "hand", "middle_03")]
        arm = arm_bones(bones, side)
        hand = _nearest(points, joints[chain[2]])
        hips = _nearest(points, bones["pelvis"].position)
        meeting = meeting_height(points, near, hand, hips) - MEETING_MARGIN * height
        top = max(joints[chain[0]][2] - SHOULDER_MARGIN * height, meeting + MEETING_MARGIN * height)
        arm_part = _flood(points, near, hand, meeting)
        torso_part = {i for i, p in enumerate(points) if p[2] < meeting and i not in arm_part}
        from_arm, from_torso = _walk(points, near, arm_part, top), _walk(points, near, torso_part, top)
        for index in from_arm.keys() | from_torso.keys():
            point = points[index]
            if sign * point[0] < 0.0:
                continue
            to_arm, to_torso = from_arm.get(index, math.inf), from_torso.get(index, math.inf)
            share = 1.0 if to_torso == math.inf else 0.0 if to_arm == math.inf else _ramp(to_torso / (to_arm + to_torso), 0.0, 1.0)
            strength = 1.0 - _ramp(point[2], meeting, top)
            out[index] = _split(out[index], arm, share, strength, _nearest_arm_bone(point, chain, joints))
    return [_tidy(w) for w in out]
