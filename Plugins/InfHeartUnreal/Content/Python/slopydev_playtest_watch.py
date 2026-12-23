"""Measures how the running game moves, on every frame: which animation plays, how the body moves, and what a key does.

A picture cannot show that an attack has no recovery, that a dodge has no roll, or that a figure slides. These numbers can.
Nothing in the level or in an asset is changed.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

import unreal

HEALTH_NAME = re.compile(r"^(current_)?(health|hp|hit_points|stamina|ammo)$", re.I)
MAX_FIGURES = 6
BONES_WATCHED = 10
CM_PER_M = 100.0
STILL_CM_PER_S = 3.0
SLIDING_CM_PER_S = 60.0
POP_CM_PER_S = 1500.0  # the whole body at once; a fast swing stays below 1000
ROUNDING_S = 0.02
POP_MAX_STEP_S = 0.05
MIN_STRETCH_S = 0.15

Place = Tuple[float, float, float]


class Sample(NamedTuple):
    at: float
    animation: str
    animation_at: float
    pose: Tuple[Place, ...]
    place: Place
    stats: Tuple[Tuple[str, float], ...]


def _tuple(value: unreal.Vector) -> Place:
    return (value.x, value.y, value.z)


def _gap(a: Place, b: Place) -> float:
    return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5


def animation_name(montage: Optional[unreal.AnimMontage]) -> str:
    """A clip played from code is wrapped in a nameless montage, so the clip inside it is named."""
    if montage is None:
        return ""
    name = montage.get_name()
    if not name.startswith("AnimMontage_"):
        return name
    try:
        track = montage.get_editor_property("slot_anim_tracks")[0].get_editor_property("anim_track")
        return track.get_editor_property("anim_segments")[0].get_editor_property("anim_reference").get_name()
    except Exception:  # not every build lets Python read the clip
        return name


def body_of(meshes: List[Any]) -> Any:
    """The mesh that is animated itself. Extra arms, armour or hair only follow it, even with as many bones."""
    return max(meshes, key=lambda m: (m.get_anim_instance() is not None, m.get_num_bones()), default=None)


class Figure:
    """The player or one character near it."""

    def __init__(self, pawn: unreal.Pawn, is_player: bool) -> None:
        self.pawn, self.is_player = pawn, is_player
        self.label = "player" if is_player else pawn.get_actor_label()
        meshes = pawn.get_components_by_class(unreal.SkeletalMeshComponent)
        self.mesh = body_of(meshes)
        count = self.mesh.get_num_bones() if self.mesh else 0
        step = max(1, count // BONES_WATCHED)
        self.bones = [self.mesh.get_bone_name(i) for i in range(0, count, step)][:BONES_WATCHED + 1]
        self.stat_names = [n for n in dir(pawn) if HEALTH_NAME.match(n)]
        self.samples: List[Sample] = []
        self.seen = 0

    def sample(self, at: float) -> None:
        if not unreal.SystemLibrary.is_valid(self.pawn):
            return
        anim = self.mesh.get_anim_instance() if self.mesh else None
        montage = anim.get_current_active_montage() if anim else None
        space = unreal.RelativeTransformSpace.RTS_COMPONENT
        pose = tuple(_tuple(self.mesh.get_socket_transform(b, space).translation) for b in self.bones)
        stats = tuple((n, float(getattr(self.pawn, n))) for n in self.stat_names if isinstance(getattr(self.pawn, n), (int, float)))
        position = anim.montage_get_position(montage) if montage else 0.0
        self.seen += int(bool(self.mesh and self.mesh.was_recently_rendered(0.2)))
        self.samples.append(Sample(at, animation_name(montage), position, pose, _tuple(self.pawn.get_actor_location()), stats))


def starts(samples: List[Sample]) -> List[Dict[str, Any]]:
    """Each time an action animation began, how long it ran, and whether it began again before it was over."""
    found: List[Dict[str, Any]] = []
    before: Optional[Sample] = None
    for now in samples:
        changed = before is None or now.animation != before.animation or now.animation_at + 0.02 < before.animation_at
        if changed and before is not None and before.animation and found:
            found[-1]["ran_s"] = round(now.at - found[-1]["at"], 2)
            found[-1]["cut_off_by_next"] = bool(now.animation)
        if changed and now.animation:
            found.append({"at": round(now.at, 2), "animation": now.animation, "ran_s": round(samples[-1].at - now.at, 2), "cut_off_by_next": False})
        before = now
    return found


def _longest(flags: List[Tuple[float, bool]]) -> float:
    best = run = 0.0
    for step, is_on in flags:
        run = run + step if is_on else 0.0
        best = max(best, run)
    return round(best, 2) if best >= MIN_STRETCH_S else 0.0


def motion(samples: List[Sample]) -> Dict[str, Any]:
    """How alive the body is: still stretches, sliding without moving the limbs, and poses that jump."""
    still, sliding, pops, speeds, top = [], [], [], [], 0.0
    for old, new in zip(samples, samples[1:]):
        step = new.at - old.at
        if step <= 0 or not new.pose or len(new.pose) != len(old.pose):
            continue
        moves = [_gap(a, b) for a, b in zip(old.pose, new.pose)]
        pose_speed, travel = sum(moves) / len(moves) / step, _gap(old.place, new.place) / step
        speeds.append(pose_speed)
        top = max(top, travel)
        still.append((step, pose_speed < STILL_CM_PER_S))
        sliding.append((step, pose_speed < STILL_CM_PER_S and travel > SLIDING_CM_PER_S))
        if step <= POP_MAX_STEP_S and pose_speed > POP_CM_PER_S:
            pops.append(round(new.at, 2))
    return {
        "body_motion_cm_per_s": {"average": round(sum(speeds) / len(speeds)), "peak": round(max(speeds))} if speeds else None,
        "body_frozen_for_s": _longest(still),
        "slides_without_limbs_moving_s": _longest(sliding),
        "pose_jumps_at": pops[:12],
        "top_speed_m_per_s": round(top / CM_PER_M, 1),
        "travelled_m": round(_gap(samples[0].place, samples[-1].place) / CM_PER_M, 1),
    }


def stat_changes(samples: List[Sample]) -> List[Dict[str, Any]]:
    return [
        {"at": round(new.at, 2), "stat": name, "from": round(dict(old.stats)[name], 1), "to": round(value, 1)}
        for old, new in zip(samples, samples[1:])
        for name, value in new.stats
        if name in dict(old.stats) and abs(dict(old.stats)[name] - value) >= 0.5
    ][:20]


def key_answers(presses: List[float], begun: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What a key did: how fast it was answered, and how often it could be repeated."""
    times = [b["at"] for b in begun]
    delays = [next((max(0.0, round(t - p, 2)) for t in times if t >= p - ROUNDING_S), None) for p in presses]
    gaps = [round(b - a, 2) for a, b in zip(times, times[1:])]
    return {
        "pressed_at": [round(p, 2) for p in presses],
        "first_answer_after_s": delays[0] if delays else None,
        "action_animations_started": len(begun),
        "shortest_time_between_starts_s": min(gaps) if gaps else None,
        "cut_off_by_the_next": sum(1 for b in begun if b["cut_off_by_next"]),
    }


class Watcher:
    def __init__(self, world: unreal.World, keys: List[str]) -> None:
        self.world, self.start = world, unreal.GameplayStatics.get_time_seconds(world)
        self.controller = unreal.GameplayStatics.get_player_controller(world, 0)
        player = unreal.GameplayStatics.get_player_pawn(world, 0)
        if player is None:
            raise RuntimeError("There is no player to watch.")
        origin = player.get_actor_location()
        others = [p for p in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Pawn) if p != player]
        others.sort(key=lambda p: origin.distance(p.get_actor_location()))
        self.figures = [Figure(player, True), *(Figure(p, False) for p in others[:MAX_FIGURES - 1])]
        self.keys = [self._key(k) for k in keys]
        self.was_down, self.presses = False, []  # type: bool, List[float]
        self.error = ""
        self.last = -1.0
        self.handle = unreal.register_slate_post_tick_callback(self._tick)

    @staticmethod
    def _key(name: str) -> unreal.Key:
        key = unreal.Key()
        key.import_text(name)
        return key

    def _tick(self, _: float) -> None:
        try:
            at = unreal.GameplayStatics.get_time_seconds(self.world) - self.start
            if at <= self.last:
                return
            self.last = at
            is_down = bool(self.keys) and self.controller.is_input_key_down(self.keys[0])
            if is_down and not self.was_down:
                self.presses.append(at)
            self.was_down = is_down
            for figure in self.figures:
                figure.sample(at)
        except Exception as exc:  # the game may end while it is watched
            self.error = str(exc)[:300]
            self.close()

    def close(self) -> None:
        if self.handle is not None:
            unreal.unregister_slate_post_tick_callback(self.handle)
            self.handle = None

    def report(self) -> Dict[str, Any]:
        rows = []
        for figure in self.figures:
            if len(figure.samples) < 2:
                continue
            rows.append({
                "who": figure.label, "has_skeleton": figure.mesh is not None,
                "on_screen_percent": round(100 * figure.seen / len(figure.samples)),
                "distance_m": round(_gap(figure.samples[-1].place, self.figures[0].samples[-1].place) / CM_PER_M, 1),
                "action_animations": starts(figure.samples)[:20],
                **motion(figure.samples), "stat_changes": stat_changes(figure.samples),
            })
        seconds = max(self.last, 0.001)
        begun = starts(self.figures[0].samples)
        return {
            "watched_s": round(seconds, 2), "frames_measured_per_s": round(len(self.figures[0].samples) / seconds),
            "key": key_answers(self.presses, begun) if self.keys else None, "figures": rows, **({"error": self.error} if self.error else {}),
        }


_watcher: Optional[Watcher] = None


def start(world: unreal.World, keys: List[str]) -> str:
    global _watcher
    if _watcher:
        _watcher.close()
    _watcher = Watcher(world, keys)
    return json.dumps({"watching": [f.label for f in _watcher.figures]})


def stop() -> str:
    global _watcher
    if _watcher is None:
        raise RuntimeError("Nothing was being watched.")
    watcher, _watcher = _watcher, None
    watcher.close()
    return json.dumps(watcher.report())
