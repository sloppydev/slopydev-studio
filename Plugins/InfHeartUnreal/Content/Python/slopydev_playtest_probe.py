"""What the playtester can see and do in the running game besides pressing keys.

Everything here acts on the play session only. Nothing is written to the level or to an asset.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, List, Optional

import unreal

import slopydev_playtest_watch as watcher

STAT_NAME = re.compile(r"health|stamina|ammo|score|mana|fury|energy|lives|shield|armou?r|combo|wave|objective|dead|state", re.I)
NEAR_LIMIT = 24
CM_PER_M = 100.0
DULL_CLASSES = re.compile(r"^(StaticMeshActor|WorldSettings|Brush|.*Light|.*Volume|.*Info|.*Manager|.*NavData.*|RecastNavMesh.*|SkyAtmosphere|.*Fog|CameraActor|PlayerStart|"
    r".*Controller|GameSession|.*Replicator|.*GameMode.*|.*GameState.*|.*PlayerState.*|.*HUD.*)$")

THROTTLE = "bThrottleCPUWhenNotForeground"

_paused_by_us = False
_throttle_before: Optional[bool] = globals().get("_throttle_before")  # kept when this file is loaded again


def _world() -> unreal.World:
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world()
    if world is None:
        raise RuntimeError("The game is not running.")
    return world


def _vector(value: unreal.Vector) -> List[float]:
    return [round(value.x), round(value.y), round(value.z)]


def _stats(thing: Optional[unreal.Object]) -> Dict[str, Any]:
    """Numbers and flags that look like player stats, for any game."""
    found: Dict[str, Any] = {}
    if thing is None:
        return found
    for name in dir(thing):
        if name.startswith("_") or not STAT_NAME.search(name):
            continue
        try:
            value = getattr(thing, name)
        except Exception:  # some properties cannot be read while playing
            continue
        if isinstance(value, bool) or isinstance(value, int):
            found[name] = value
        elif isinstance(value, float):
            found[name] = round(value, 2)
        elif isinstance(value, (str, unreal.Name, unreal.EnumBase)):
            found[name] = str(value)[:60]
    return found


def _bearing(origin: unreal.Vector, yaw: float, target: unreal.Vector) -> int:
    """Degrees to turn right (or left, when negative) to face the target."""
    angle = math.degrees(math.atan2(target.y - origin.y, target.x - origin.x)) - yaw
    return round((angle + 180.0) % 360.0 - 180.0)


def _nearby(world: unreal.World, pawn: unreal.Pawn, yaw: float) -> List[Dict[str, Any]]:
    origin = pawn.get_actor_location()
    rows = []
    for actor in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor):
        kind = actor.get_class().get_name()
        if actor == pawn or DULL_CLASSES.match(kind) or not actor.root_component:
            continue
        place = actor.get_actor_location()
        rows.append((origin.distance(place), actor, kind, place))
    rows.sort(key=lambda row: row[0])
    return [
        {
            "name": actor.get_actor_label(),
            "class": kind,
            "distance_m": round(distance / CM_PER_M, 1),
            "turn_degrees": _bearing(origin, yaw, place),
            "height_m": round((place.z - origin.z) / CM_PER_M, 1),
            **({"stats": _stats(actor)} if isinstance(actor, unreal.Pawn) else {}),
        }
        for distance, actor, kind, place in rows[:NEAR_LIMIT]
    ]


def state() -> str:
    world = _world()
    pawn = unreal.GameplayStatics.get_player_pawn(world, 0)
    controller = unreal.GameplayStatics.get_player_controller(world, 0)
    report: Dict[str, Any] = {
        "game_seconds": round(unreal.GameplayStatics.get_time_seconds(world), 2),
        "level": world.get_name(),
        "world_path": world.get_path_name(),
        "paused_by_game": unreal.GameplayStatics.is_game_paused(world) and not _paused_by_us,
        "player": None,
        "mouse_cursor_shown": bool(controller and controller.get_editor_property("show_mouse_cursor")),
    }
    if pawn is None or controller is None:
        return json.dumps({**report, "note": "There is no player pawn right now."})
    aim = controller.get_control_rotation()
    velocity = pawn.get_velocity()
    report["player"] = {
        "class": pawn.get_class().get_name(),
        "position_cm": _vector(pawn.get_actor_location()),
        "speed_m_per_s": round(velocity.length() / CM_PER_M, 2),
        "vertical_speed_m_per_s": round(velocity.z / CM_PER_M, 2),
        "camera": {"yaw": round(aim.yaw), "pitch": round(aim.pitch)},
        "stats": _stats(pawn),
    }
    report["nearby"] = _nearby(world, pawn, aim.yaw)
    return json.dumps(report)


def _is_down(actor: unreal.Actor) -> bool:
    """Dead, for any game: it says so, its health is gone, or it can no longer be touched or seen."""
    stats = {name.lower(): value for name, value in _stats(actor).items()}
    if any(value is True and re.search(r"dead|died|dying", name) for name, value in stats.items()):
        return True
    health = [v for n, v in stats.items() if n in ("health", "current_health", "hp") and isinstance(v, (int, float)) and not isinstance(v, bool)]
    if health and health[0] <= 0:
        return True
    return not actor.get_actor_enable_collision() or bool(actor.get_editor_property("hidden"))


def face(target: str) -> str:
    """Turns the player to the nearest living character. `target` is a part of its name or class, when some are friends."""
    world = _world()
    pawn = unreal.GameplayStatics.get_player_pawn(world, 0)
    controller = unreal.GameplayStatics.get_player_controller(world, 0)
    seen: Dict[str, Any] = {"paused": unreal.GameplayStatics.is_game_paused(world), "has_player": pawn is not None, "enemies": 0,
                            "cursor": bool(controller and controller.get_editor_property("show_mouse_cursor"))}
    if pawn is None or controller is None:
        return json.dumps(seen)
    origin, wanted = pawn.get_actor_location(), target.strip().lower()
    alive = [a for a in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Pawn)
             if a != pawn and wanted in f"{a.get_actor_label()} {a.get_class().get_name()}".lower() and not _is_down(a)]
    if not alive:
        return json.dumps(seen)
    nearest = min(alive, key=lambda a: origin.distance(a.get_actor_location()))
    place, aim = nearest.get_actor_location(), controller.get_control_rotation()
    controller.set_control_rotation(unreal.Rotator(roll=0.0, pitch=aim.pitch, yaw=aim.yaw + _bearing(origin, aim.yaw, place)))
    return json.dumps({**seen, "enemies": len(alive), "name": nearest.get_actor_label(), "distance_m": round(origin.distance(place) / CM_PER_M, 2)})


def freeze() -> str:
    """Stops the clock while the tester thinks. A pause the game made itself is left alone."""
    global _paused_by_us
    world = _world()
    if not unreal.GameplayStatics.is_game_paused(world):
        _paused_by_us = bool(unreal.GameplayStatics.set_game_paused(world, True))
    return json.dumps({"frozen": _paused_by_us})


def resume() -> str:
    global _paused_by_us
    if _paused_by_us:
        unreal.GameplayStatics.set_game_paused(_world(), False)
    _paused_by_us = False
    return json.dumps({"frozen": False})


def _speed_settings() -> unreal.Object:
    return unreal.load_object(None, "/Script/UnrealEd.Default__EditorPerformanceSettings")


def prepare() -> str:
    """Unreal stops drawing when its window is behind another one. The tester needs it at full speed."""
    global _paused_by_us, _throttle_before
    _paused_by_us = False
    if _throttle_before is None:
        _throttle_before = bool(_speed_settings().get_editor_property(THROTTLE))
    _speed_settings().set_editor_property(THROTTLE, False)
    return json.dumps({"ok": True})


def restore() -> str:
    global _throttle_before
    if _throttle_before is not None:
        _speed_settings().set_editor_property(THROTTLE, _throttle_before)
        _throttle_before = None
    return json.dumps({"ok": True})


def watch_start(keys: List[str]) -> str:
    return watcher.start(_world(), keys)


def watch_stop() -> str:
    return watcher.stop()


def turn(yaw: float, pitch: float) -> str:
    controller = unreal.GameplayStatics.get_player_controller(_world(), 0)
    if controller is None:
        raise RuntimeError("There is no player to turn.")
    aim = controller.get_control_rotation()
    now = unreal.MathLibrary.normalized_delta_rotator(aim, unreal.Rotator())
    controller.set_control_rotation(
        unreal.Rotator(roll=0.0, pitch=max(-85.0, min(85.0, now.pitch + pitch)), yaw=aim.yaw + yaw)
    )
    after = controller.get_control_rotation()
    return json.dumps({"yaw": round(after.yaw), "pitch": round(after.pitch)})


def warp(name: str) -> str:
    """Moves the player next to an actor, for parts that cannot be reached by playing."""
    world = _world()
    pawn = unreal.GameplayStatics.get_player_pawn(world, 0)
    if pawn is None:
        raise RuntimeError("There is no player to move.")
    wanted = name.strip().lower()
    for actor in unreal.GameplayStatics.get_all_actors_of_class(world, unreal.Actor):
        if wanted not in (actor.get_actor_label().lower(), actor.get_name().lower()):
            continue
        place = actor.get_actor_location() + unreal.Vector(-250.0, 0.0, 150.0)
        moved = pawn.set_actor_location(place, False, True)
        return json.dumps({"moved": bool(moved), "position_cm": _vector(pawn.get_actor_location())})
    raise RuntimeError(f"No actor in the running game is called {name!r}.")
