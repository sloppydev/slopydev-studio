"""Fights without a pause for thought. The tester needs half a minute for each step, so by hand it never saw the end of a long fight."""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, NamedTuple, Tuple

Json = Dict[str, Any]

MIN_SECONDS, MAX_SECONDS = 5.0, 45.0
REACH_M = 1.8
RUN_M_PER_S = 5.0
SHORTEST_STEP_S, LONGEST_STEP_S = 0.15, 0.8
TAP_S = 0.05
PAUSE_S = 0.3
LOST_PLAYER_S = 2.0
STUCK_STEPS = 5
MAX_PICTURES = 8


class Plan(NamedTuple):
    attack: Tuple[str, ...]  # pressed one after the other, again and again
    forward: str
    target: str  # part of a name, when not everybody is an enemy
    seconds: float
    gap: float
    wait: float  # how long to wait for the next enemies


def plan(args: Json) -> Plan:
    attack = tuple(str(k) for k in args.get("attack_keys") or ["LeftMouseButton"])
    made = Plan(attack, str(args.get("forward_key") or "W"), str(args.get("target") or ""), float(args.get("seconds", 30)),
                float(args.get("gap_seconds", 0.35)), float(args.get("wait_for_more_seconds", 12)))
    if not (MIN_SECONDS <= made.seconds <= MAX_SECONDS and 0 <= made.gap <= 3 and 0 <= made.wait <= MAX_SECONDS):
        raise ValueError(f"Use seconds from {MIN_SECONDS:g} to {MAX_SECONDS:g}, gap_seconds up to 3 and wait_for_more_seconds up to {MAX_SECONDS:g}.")
    return made


def fight(what: Plan, face: Callable[[str], Json], press: Callable[[List[str], float], Any], picture: Callable[[], None],
          sleep: Callable[[float], None], clock: Callable[[], float] = time.monotonic) -> Json:
    """Turns to the nearest enemy, walks up and strikes, until the time is over or the game wants something else."""
    began, blows, steps, count, pictures = clock(), 0, 0, -1, 0
    seen_at, player_at, picture_at = began, began, began
    events: List[Json] = []
    had_cursor, ending = None, "time over"
    last = float("inf")
    while clock() - began < what.seconds:
        now, view = clock(), face(what.target)
        had_cursor = view.get("cursor") if had_cursor is None else had_cursor
        if view.get("paused") or (view.get("cursor") and not had_cursor):
            ending = "a menu or another screen came up"
            break
        player_at = now if view.get("has_player") else player_at
        if now - player_at > LOST_PLAYER_S:
            ending = "the player is gone"
            break
        enemies = int(view.get("enemies", 0))
        is_new = enemies != count
        if is_new:
            events.append({"at_s": round(now - began, 1), "enemies": enemies, **({"nearest": view["name"]} if enemies else {})})
            count = enemies
        if pictures < MAX_PICTURES and (is_new or now - picture_at >= what.seconds / MAX_PICTURES):
            picture()
            pictures, picture_at = pictures + 1, now
        if not enemies:
            if now - seen_at > what.wait:
                ending = "no enemies left"
                break
            sleep(PAUSE_S)
            continue
        seen_at, distance = now, float(view["distance_m"])
        if distance > REACH_M:
            steps = steps + 1 if distance > last - 0.1 else 0
            keys = [what.forward, "D" if steps // STUCK_STEPS % 2 else "A"] if steps >= STUCK_STEPS else [what.forward]
            press(keys, min(LONGEST_STEP_S, max(SHORTEST_STEP_S, (distance - REACH_M) / RUN_M_PER_S)))
            last = distance
            continue
        steps, last = 0, float("inf")
        press([what.attack[blows % len(what.attack)]], TAP_S)
        blows += 1
        sleep(what.gap)
    return {"ended": ending, "fought_s": round(clock() - began, 1), "blows": blows, "enemies_over_time": events}
