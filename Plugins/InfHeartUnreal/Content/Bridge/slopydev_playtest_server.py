"""The playtester's hands and eyes: a small MCP server (stdio) that plays the game running in Unreal.

It is all the tester gets. It can play, look and report, but it cannot change the project.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import slopydev_mcp_relay as relay  # noqa: E402
import slopydev_playtest_fight as fighting  # noqa: E402
import slopydev_playtest_screen as screen  # noqa: E402
import slopydev_playtest_store as store  # noqa: E402

Json = Dict[str, Any]
Content = List[Json]

PYTHON_TOOLSET = "editor_toolset.toolsets.python_scripting.PythonScriptingTools"
PROBE = "slopydev_playtest_probe"
MAX_HOLD_S = 20.0
MAX_MOVES = 12
SHOT_PIXELS = 1024
FRAME_PIXELS = 512
MAX_FRAMES = 8
MAX_REPEATS = 15
TAP_S = 0.05
LOG_LINE = re.compile(r": (Error|Warning|Fatal): |Accessed None|Assertion failed|Ensure condition", re.I)
LOG_NOISE = re.compile(r"LogFab|LogEOS|LogModelContextProtocol|LogHttp|LogInfHeart|LogOnline")
MAX_LOG_LINES = 60
TEXT_FILES = frozenset({".cpp", ".h", ".cs", ".ini", ".py", ".json", ".md"})
SKIPPED_FOLDERS = frozenset({"Intermediate", "Saved", "Binaries", "DerivedDataCache", ".git", "node_modules"})
MAX_MATCHES = 50
MAX_SEARCHED_BYTES = 1_000_000
PICTURE_REMINDERS = 2
REPORT_TIME_S = 240  # the tester needs one to two minutes for each step, and its report is the longest one
PLAYING = frozenset({"start_game", "play", "fight", "watch", "warp", "turn", "click"})
TIME_IS_UP = "The time for playing is up. Report what you still have with report_finding, then call finish at once. Not tested is a fair answer."
PICTURES_TO_OPEN = 3


class ToolError(RuntimeError):
    """A tool call that failed in a way the tester should read."""


class Unreal:
    """Calls Unreal's own tools."""

    def __init__(self, post: Callable[[Json], Optional[Json]]) -> None:
        self._post, self._next_id = post, 0

    @classmethod
    def connect(cls, url: str, timeout: float = relay.TOOL_TIMEOUT_S) -> "Unreal":
        http = relay.UnrealHttp(url, timeout)
        hello = {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "slopydev-playtest", "version": "1"}}
        http.post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": hello})
        http.post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return cls(lambda message: relay.call_tool(message, http.post))

    def call(self, toolset: str, tool: str, arguments: Json) -> Content:
        self._next_id += 1
        params = {"name": "call_tool", "arguments": {"toolset_name": toolset, "tool_name": tool, "arguments": arguments}}
        try:
            reply = self._post({"jsonrpc": "2.0", "id": self._next_id, "method": "tools/call", "params": params})
        except OSError as exc:
            raise ToolError(f"Unreal does not answer ({exc}). It may have crashed: report that if the game was running.") from exc
        result = (reply or {}).get("result") or {}
        content = result.get("content") or []
        if result.get("isError") or not reply or "error" in reply:
            raise ToolError(str((content[0] if content else {}).get("text") or (reply or {}).get("error") or "No answer.")[:1500])
        return content

    def value(self, toolset: str, tool: str, arguments: Json) -> Any:
        text = next((c.get("text", "") for c in self.call(toolset, tool, arguments) if c.get("type") == "text"), "")
        try:
            parsed = json.loads(text)
        except ValueError:
            return text
        return parsed.get("returnValue", parsed) if isinstance(parsed, dict) else parsed

    def probe(self, call: str, is_fresh: bool = False) -> Json:
        """`is_fresh` loads the file again: SLOPYDEV may have been updated while Unreal was open."""
        script = f"import {PROBE} as probe\n" + ("import importlib\nimportlib.reload(probe)\n" if is_fresh else "") + f"probe.{call}"
        raw = self.value(PYTHON_TOOLSET, "execute_python", {"script": {"content": script, "language": "Python"}})
        try:
            return json.loads(raw) if isinstance(raw, str) else raw
        except ValueError as exc:
            raise ToolError(f"The game's state could not be read: {str(raw)[:500]}") from exc


class LogTail:
    """New warnings and errors in Unreal's log file."""

    def __init__(self, folder: pathlib.Path) -> None:
        self._folder = folder
        self._path = self._newest()
        self._at = self._path.stat().st_size if self._path else 0

    def _newest(self) -> Optional[pathlib.Path]:
        logs = [p for p in self._folder.glob("*.log") if "-backup-" not in p.name and p.stem.lower() not in ("cef3", "lore")]
        return max(logs, key=lambda p: p.stat().st_mtime, default=None)

    def read(self) -> List[str]:
        if not self._path or not self._path.exists():
            return []
        size = self._path.stat().st_size
        self._at = self._at if size >= self._at else 0
        with self._path.open("rb") as handle:
            handle.seek(self._at)
            fresh = handle.read()
        self._at += len(fresh)
        return [ln for ln in fresh.decode("utf-8", "replace").splitlines() if LOG_LINE.search(ln) and not LOG_NOISE.search(ln)]


def text(value: Any) -> Json:
    return {"type": "text", "text": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}


def short_names(actions: Any) -> List[str]:
    """The last part of each action path is all the tester needs."""
    return [str(a).rsplit(".", 1)[-1] for a in (actions if isinstance(actions, list) else [actions]) if a]


def search_files(project: pathlib.Path, wanted: str) -> List[str]:
    """File names (assets too) and lines of source that contain the text."""
    needle, names, lines = wanted.lower(), [], []  # type: str, List[str], List[str]
    for folder, folders, files in os.walk(project):
        folders[:] = sorted(f for f in folders if f not in SKIPPED_FOLDERS)
        for name in sorted(files):
            path = pathlib.Path(folder) / name
            shown = path.relative_to(project).as_posix()
            if needle in name.lower():
                names.append(shown)
            if path.suffix.lower() in TEXT_FILES and len(lines) < MAX_MATCHES and path.stat().st_size < MAX_SEARCHED_BYTES:
                source = path.read_text(encoding="utf-8", errors="replace").splitlines()
                lines += [f"{shown}:{n}: {line.strip()[:200]}" for n, line in enumerate(source, 1) if needle in line.lower()]
    return [*names[:MAX_MATCHES // 2], *lines][:MAX_MATCHES]


def clean_moves(raw: Any) -> List[Tuple[List[str], float]]:
    if not isinstance(raw, list) or not 0 < len(raw) <= MAX_MOVES:
        raise ToolError(f"moves must be a list of 1 to {MAX_MOVES} moves.")
    moves = []
    for move in raw:
        keys = move.get("keys", []) if isinstance(move, dict) else None
        if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
            raise ToolError('Each move looks like {"keys": ["W", "LeftShift"], "seconds": 1.5}. Empty keys means wait.')
        seconds = float(move.get("seconds", 0.1))
        if not 0.0 <= seconds <= MAX_HOLD_S:
            raise ToolError(f"seconds must be between 0 and {MAX_HOLD_S:g}.")
        moves.append((list(dict.fromkeys(keys)), seconds))
    return moves


class Playtest:
    """The tools, for one run."""

    def __init__(self, unreal: Unreal, run: store.Run, log: LogTail, deadline: float,
                 sleep: Callable[[float], None] = time.sleep, project: Optional[pathlib.Path] = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.unreal, self.run, self.log, self.deadline, self.sleep = unreal, run, log, deadline, sleep
        self.project, self.clock = project, clock
        self.is_finished = False
        self.world_path = ""
        self.picture_reminders = 0

    # --- playing ---
    def start_game(self, _: Json) -> Content:
        if self.unreal.value("EditorToolset.EditorAppToolset", "IsPIERunning", {}):
            raise ToolError("The game is already running. Call stop_game first to start again.")
        self.unreal.probe("prepare()", is_fresh=True)
        self.unreal.value("EditorToolset.EditorAppToolset", "StartPIE", {"options": {"warmupSeconds": 2}})
        self.run.log_step("start_game", {})
        return self._look("The game has just started")

    def stop_game(self, _: Json) -> Content:
        if self.unreal.value("EditorToolset.EditorAppToolset", "IsPIERunning", {}):
            self.unreal.value("EditorToolset.EditorAppToolset", "StopPIE", {})
        self.unreal.probe("restore()")
        self.run.log_step("stop_game", {})
        return [text({"stopped": True, "log": self._new_log()})]

    def play(self, args: Json) -> Content:
        moves = clean_moves(args.get("moves"))
        self.unreal.probe("resume()")
        results = [self._press(keys, seconds) for keys, seconds in moves]
        note = str(args.get("why", ""))[:200]
        self.run.log_step("play", {"why": note, "moves": results})
        return [text({"moves": results}), *self._look(note or "After moving")]

    def fight(self, args: Json) -> Content:
        """Many blows in one step, so that a session reaches the end of a long game."""
        try:
            plan = fighting.plan(args)
        except (TypeError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        frames: List[Json] = []

        def picture() -> None:
            frames.extend(c for c in self._picture(FRAME_PIXELS) if c.get("type") == "image" and c.get("data"))

        self.unreal.probe("resume()")
        done = fighting.fight(plan, lambda target: self.unreal.probe(f"face({target!r})"), self._press, picture, self.sleep, self.clock)
        why = str(args.get("why", ""))[:200]
        after = self._look(why or "After the fight")
        numbers = [self.run.save_shot(f["data"], str(f.get("mimeType", "")), f"{why} (fight {n + 1})") for n, f in enumerate(frames)]
        self.run.log_step("fight", {"why": why, **done, "frames": numbers})
        return [text({**done, "frames": numbers}), *frames, *after]

    def _press(self, keys: List[str], seconds: float) -> Json:
        if not keys:
            self.sleep(seconds)
            return {"waited_seconds": seconds}
        entries = [{"key": {"keyName": key}, "value": {"x": 1, "y": 0, "z": 0}} for key in keys]
        done = self.unreal.value("InputToolset.InputToolset", "ApplyInput", {"request": {"entries": entries, "durationSeconds": seconds}})
        rows = done.get("entries", []) if isinstance(done, dict) else []
        held = max([int(r.get("heldTicks", 0)) for r in rows] or [0])
        return {
            "keys": {
                key: {"handled_ticks": row.get("handledTicks"), "has_handler": row.get("bHasHandler"), "mapped_to": short_names(row.get("mappedTo"))}
                for key, row in zip(keys, rows)
            },
            "seconds": seconds,
            **({"frames_per_second": round(held / seconds)} if seconds >= 0.5 else {}),
        }

    def turn(self, args: Json) -> Content:
        yaw, pitch = float(args.get("right_degrees", 0)), float(args.get("up_degrees", 0))
        self.unreal.probe("resume()")
        aim = self.unreal.probe(f"turn({yaw!r}, {pitch!r})")
        self.sleep(0.3)
        self.run.log_step("turn", {"right": yaw, "up": pitch})
        return [text({"camera": aim}), *self._look("After turning")]

    def warp(self, args: Json) -> Content:
        name = str(args.get("actor", ""))
        self.unreal.probe("resume()")
        moved = self.unreal.probe(f"warp({name!r})")
        self.sleep(0.8)
        self.run.log_step("warp", {"actor": name, **moved})
        return [text(moved), *self._look(f"After warping to {name}")]

    # --- menus ---
    def _screen(self) -> List[screen.Widget]:
        return screen.game_screen(str(self.unreal.value(screen.TOOLSET, "Snapshot", {"ref": "", "maxDepth": screen.TREE_DEPTH})))

    def read_screen(self, _: Json) -> Content:
        """The words themselves, so that small print is not guessed from a picture."""
        seen = self._screen()
        self.run.log_step("read_screen", {"widgets": len(seen)})
        return [text({"buttons": [w.text for w in seen if w.kind != "text"], "texts": list(dict.fromkeys(w.text for w in seen if w.kind == "text")),
                      **({} if seen else {"note": "The game shows no widgets. Text that it draws in another way is only in the picture."})})]

    def click(self, args: Json) -> Content:
        """A real mouse click: it only arrives when nothing covers the button."""
        wanted, seen = str(args.get("text", "")), self._screen()
        target = screen.find(seen, wanted)
        if target is None:
            raise ToolError(f"There is no {wanted!r} on the game's screen. It shows: {', '.join(w.text for w in seen)[:800] or 'no widgets'}")
        self.unreal.probe("resume()")
        reason = self._press_button(target.ref)
        cover = screen.window_in_the_way(reason, self.unreal.value(screen.TOOLSET, "Windows", {"action": "list"})) if reason else None
        if cover:  # no player has a window of the editor in front of the game
            reason = self._press_button_behind(target.ref, cover)
        facts: Json = {"clicked": not reason, "button": target.text, **({"reason": reason} if reason else {})}
        self.sleep(0.5)
        self.run.log_step("click", facts)
        if not self.unreal.value("EditorToolset.EditorAppToolset", "IsPIERunning", {}):
            return [text({**facts, "game_ended": True, "log": self._new_log()})]
        return [text(facts), *self._look(f"After clicking {target.text}")]

    def _press_button(self, ref: str) -> str:
        """Nothing when it was clicked, or else what was in the way."""
        if self.unreal.value(screen.TOOLSET, "Click", {"ref": ref}):
            return ""
        return screen.refusal_reason(self.unreal.value(screen.TOOLSET, "LastRefusal", {})) or "Unreal gave no reason."

    def _press_button_behind(self, ref: str, cover: Json) -> str:
        """The editor's own windows always stay in front, so this one gets small for the length of the click."""
        def resize(size: Json) -> None:
            self.unreal.value(screen.TOOLSET, "Windows", {"action": "resize", "ref": cover["ref"], "width": size["width"], "height": size["height"]})

        resize(screen.SMALL)
        try:
            self.sleep(0.3)
            return self._press_button(ref)
        finally:
            resize(cover)

    # --- watching ---
    def watch(self, args: Json) -> Content:
        """Does one thing and measures every frame of it. Repeating the key is the spam test."""
        keys = [str(k) for k in args.get("keys") or []]
        hold, after = float(args.get("hold_seconds", TAP_S)), float(args.get("watch_seconds", 1.5))
        repeat, gap = int(args.get("repeat", 1)), float(args.get("gap_seconds", 0.1))
        if not (0 <= hold <= MAX_HOLD_S and 0 <= after <= MAX_HOLD_S and 1 <= repeat <= MAX_REPEATS and 0 <= gap <= 5):
            raise ToolError(f"Use hold and watch up to {MAX_HOLD_S:g} s, repeat 1 to {MAX_REPEATS} and gap up to 5 s.")
        self.unreal.probe("resume()")
        self.unreal.probe(f"watch_start({keys!r})")
        frames, done = [], threading.Event()  # type: List[Json], threading.Event
        camera = threading.Thread(target=self._film, args=(frames, done), daemon=True)
        if args.get("frames", True):
            camera.start()
        pressed = [self._press(keys, hold) if number == 0 or not gap else (self.sleep(gap), self._press(keys, hold))[1]
                   for number in range(repeat if keys else 0)]
        self.sleep(after)
        done.set()
        if camera.is_alive():
            camera.join(timeout=20)
        measured = self.unreal.probe("watch_stop()")
        self.unreal.probe("freeze()")
        why = str(args.get("why", ""))[:200]
        numbers = [self.run.save_shot(f["data"], str(f.get("mimeType", "")), f"{why} (frame {n + 1})") for n, f in enumerate(frames)]
        facts = {"keys": keys, "presses_sent": len(pressed), "input": pressed[:1], "measured": measured, "frames": numbers, "log": self._new_log(),
                 **self._time_help(), **self._picture_help(numbers[-1] if numbers else None)}
        self.run.log_step("watch", {"why": why, **facts})
        return [text(facts), *frames]

    def _film(self, frames: List[Json], done: threading.Event) -> None:
        while not done.is_set() and len(frames) < MAX_FRAMES:
            try:
                shot = self._picture(FRAME_PIXELS)
            except ToolError as exc:
                self.run.log_step("tool_error", {"tool": "film", "error": str(exc)[:500]})
                return
            frames.extend(c for c in shot if c.get("type") == "image" and c.get("data"))
            done.wait(0.1)

    # --- seeing ---
    def look(self, args: Json) -> Content:
        return self._look(str(args.get("note", "Looking"))[:200])

    def _look(self, note: str) -> Content:
        """The picture and the state belong to the same moment, and then the clock stops."""
        state = self.unreal.probe("state()")
        self.unreal.probe("freeze()")
        self.world_path = str(state.pop("world_path", self.world_path))
        shot = self._picture(SHOT_PIXELS)
        image = next((c for c in shot if c.get("type") == "image" and c.get("data")), None)
        number = self.run.save_shot(image["data"], str(image.get("mimeType", "")), note) if image else None
        left = max(0, round((self.deadline - time.time()) / 60, 1))
        facts = {"screenshot": number, "state": state, "log": self._new_log(), "minutes_left": left, **self._time_help(), **self._picture_help(number)}
        if left < 3:
            facts["hurry"] = "Report what you have proved and call finish now."
        return [text(facts), *([image] if image else [])]

    def _time_help(self) -> Json:
        left = self.deadline - time.time()
        return {"time_is_short": "Stop testing now: report your findings and call finish."} if left < REPORT_TIME_S else {}

    def _picture_help(self, number: Optional[int]) -> Json:
        """The tester's program keeps pictures in a folder of its own, which now and then cannot be read. Ours always can."""
        path = self.run.shot_path(number) if number else None
        if not path or self.run.pictures.get("last") != "failed":
            return {}
        return {"picture_did_not_open": f"Open {path} instead. Then go on opening every new picture as usual."}

    def _picture(self, pixels: int) -> Content:
        arguments = {"world": {"refPath": self.world_path}, "maxResolution": pixels}
        return self.unreal.call("SceneCaptureToolset.SceneCaptureToolset", "CaptureGameViewport", arguments)

    def _new_log(self) -> List[str]:
        lines = self.log.read()
        self.run.log_game(lines)
        return lines[-MAX_LOG_LINES:]

    def search_project(self, args: Json) -> Content:
        """Reads only. It is how the tester finds the cause of a bug, and assets for a fix."""
        wanted = str(args.get("text", "")).strip()
        if len(wanted) < 3 or self.project is None:
            raise ToolError("Give at least 3 letters to search for.")
        matches = search_files(self.project, wanted)
        self.run.log_step("search_project", {"text": wanted, "matches": len(matches)})
        return [text({"matches": matches, "more_were_left_out": len(matches) >= MAX_MATCHES})]

    # --- reporting ---
    def report_finding(self, args: Json) -> Content:
        missing = [k for k in ("title", "severity", "area", "steps", "expected", "actual", "recommended_fix") if not args.get(k)]
        if missing:
            raise ToolError("Not saved. Fill in: " + ", ".join(missing))
        if args["severity"] not in store.SEVERITIES:
            raise ToolError("Not saved. severity is one of: " + ", ".join(store.SEVERITIES))
        shots = [int(n) for n in args.get("screenshots") or []]
        unknown = [n for n in shots if not self.run.shot_path(n)]
        if unknown:
            raise ToolError(f"Not saved. There is no screenshot {unknown}.")
        if not shots and not args.get("log_lines"):
            raise ToolError("Not saved. A finding needs proof: give screenshots, log_lines or both.")
        number = self.run.add_finding({**args, "screenshots": shots})
        self.run.log_step("finding", {"id": number, "severity": args["severity"], "title": args["title"]})
        return [text({"saved": number})]

    def finish(self, args: Json) -> Content:
        missing = [k for k in ("verdict", "first_impression", "direction", "what_works", "scores", "not_tested", "checklist") if k not in args]
        if missing:
            raise ToolError("Not finished. Fill in: " + ", ".join(missing))
        problem = store.checklist_problem(self.run.request.get("checklist") or [], args["checklist"])
        if problem:
            raise ToolError("Not finished. " + problem)
        needed = float(self.run.request.get("minutes") or 0) >= store.IDEAS_NEEDED_FROM_MINUTES
        problem = store.ideas_problem(args.get("ideas"), needed)
        if problem:
            raise ToolError("Not finished. " + problem)
        pictures = self.run.pictures
        is_blind = bool(pictures.get("failed")) and not pictures.get("opened")
        if is_blind and self.picture_reminders < PICTURE_REMINDERS:
            self.picture_reminders += 1
            files = [str(p) for p in sorted(self.run.shots.glob("*.*"))[:PICTURES_TO_OPEN]]
            raise ToolError("Not finished. You have not seen one picture of this game, so you cannot judge how it looks. Open these files, look at the "
                            f"game again where you need to, and correct the checklist: {' | '.join(files)}")
        try:
            self.stop_game({})
        except ToolError:
            pass  # the report matters more than a game that has already gone
        report = self.run.finish({**args, "is_blind": is_blind})
        self.is_finished = True
        return [text({"verdict": report["verdict"], "findings": len(report["findings"]), "done": "The session is over. Stop here."})]


def schema(properties: Json, required: Tuple[str, ...] = ()) -> Json:
    return {"type": "object", "properties": properties, "required": list(required)}


STR, NUM = {"type": "string"}, {"type": "number"}
LIST = {"type": "array", "items": STR}
MOVE = {"type": "object", "properties": {"keys": LIST, "seconds": NUM}, "required": ["keys", "seconds"]}
CHECK = {
    "type": "object", "required": ["item", "status", "why"],
    "properties": {"item": STR, "status": {"type": "string", "enum": list(store.CHECK_STATES)}, "why": STR},
}
IDEA = {
    "type": "object", "required": ["title", "area", "now", "how", "why", "done_when", "impact", "effort"],
    "properties": {"title": STR, "area": {"type": "string", "enum": list(store.IDEA_AREAS)}, "now": STR, "how": STR, "why": STR, "done_when": LIST,
                   "impact": {"type": "integer", "minimum": 1, "maximum": 5}, "effort": {"type": "string", "enum": list(store.EFFORTS)}},
}
TOOLS: Dict[str, Tuple[str, Json]] = {
    "start_game": ("Start the game from the beginning and look at it. The game is frozen whenever you are not acting.", schema({})),
    "play": (
        "Press keys in the running game, one move after the other, then look. Keys in one move are held together. "
        "Unreal key names: W A S D SpaceBar LeftShift LeftControl E Q R Tab Enter Escape LeftMouseButton RightMouseButton "
        "Gamepad_FaceButton_Bottom. Empty keys means wait. handled_ticks 0 means that the game did not react to the key.",
        schema({"moves": {"type": "array", "items": MOVE, "maxItems": MAX_MOVES}, "why": STR}, ("moves",)),
    ),
    "fight": (
        "Fight on your own for up to 45 seconds in one step: turns to the nearest living character, walks up and strikes, again and again, and "
        "waits for the next wave. Stops when a menu comes up, the player is gone or nobody is left. Use it to get through every fight after the "
        "first one: play and watch are far too slow for that. It does not dodge or block. attack_keys are pressed one after the other. "
        "Give target, a part of a name, when not everybody is an enemy.",
        schema({"attack_keys": LIST, "seconds": NUM, "gap_seconds": NUM, "wait_for_more_seconds": NUM, "forward_key": STR, "target": STR, "why": STR},
               ("attack_keys", "seconds", "why")),
    ),
    "click": (
        "Click a button of a menu with the mouse, by the text on it. Use it for title, pause, victory and loss screens, besides the keys. "
        "clicked false gives the reason: something of the game in the way is a fault a player has too, a window or panel of the Unreal editor is not. A player also needs to see the "
        "mouse: check mouse_cursor_shown in the state.",
        schema({"text": STR}, ("text",)),
    ),
    "read_screen": ("The exact words and buttons on the game's screen now. Use it to read menus, names and hints.", schema({})),
    "turn": ("Turn the camera. Use turn_degrees from nearby to face something.", schema({"right_degrees": NUM, "up_degrees": NUM})),
    "look": ("Screenshot, player state, what is nearby, and new log warnings.", schema({"note": STR})),
    "warp": ("Move the player next to an actor. Only for a place you could not reach by playing.", schema({"actor": STR}, ("actor",))),
    "watch": (
        "Do one action and measure every frame of it, with a burst of pictures: which animation plays on the player and on nearby "
        "characters, how much the body really moves, sliding, frozen or jumping poses, how fast the key is answered, health changes. "
        "Use it for every attack, dodge, jump, hit, death and interaction. For the spam test set repeat to 8 and gap_seconds to 0.05. "
        "With empty keys it only watches, for example an idle player or an enemy that walks and attacks.",
        schema({"keys": LIST, "hold_seconds": NUM, "watch_seconds": NUM, "repeat": {"type": "integer"}, "gap_seconds": NUM,
                "frames": {"type": "boolean"}, "why": STR}, ("keys", "why")),
    ),
    "search_project": (
        "Find text in the project's source and settings, and files or assets by name. Reads only. Use it after playing, to name the "
        "cause of a bug, and to find an animation, sound or effect the project already has for a fix.",
        schema({"text": STR}, ("text",)),
    ),
    "stop_game": ("End the running game.", schema({})),
    "report_finding": (
        "Save one proved problem.",
        schema(
            {"title": STR, "severity": {"type": "string", "enum": list(store.SEVERITIES)}, "area": STR, "steps": LIST, "expected": STR,
             "actual": STR, "how_often": STR, "screenshots": {"type": "array", "items": {"type": "integer"}}, "log_lines": LIST,
             "likely_cause": STR, "recommended_fix": STR},
            ("title", "severity", "area", "steps", "expected", "actual", "recommended_fix"),
        ),
    ),
    "finish": (
        "Give the verdict and end the session. Call it once, last.",
        schema(
            {"verdict": {"type": "string", "enum": ["pass", "needs_work", "fail"]}, "first_impression": STR, "direction": STR,
             "what_works": LIST, "scores": {"type": "object", "additionalProperties": NUM}, "fix_order": LIST, "ideas": {"type": "array", "items": IDEA}, "retest": LIST, "not_tested": LIST,
             "checklist": {"type": "array", "items": CHECK}},
            ("verdict", "first_impression", "direction", "what_works", "scores", "not_tested", "checklist"),
        ),
    ),
}


def answer(message: Json, game: Playtest) -> Optional[Json]:
    method, params = message.get("method"), message.get("params") or {}
    if "id" not in message:
        return None
    reply: Json = {"jsonrpc": "2.0", "id": message["id"]}
    if method == "initialize":
        info = {"name": "playtest", "version": "1"}
        return {**reply, "result": {"protocolVersion": params.get("protocolVersion", "2025-03-26"), "capabilities": {"tools": {}}, "serverInfo": info}}
    if method == "tools/list":
        tools = [{"name": name, "description": about, "inputSchema": shape} for name, (about, shape) in TOOLS.items()]
        return {**reply, "result": {"tools": tools}}
    if method == "ping":
        return {**reply, "result": {}}
    if method != "tools/call" or params.get("name") not in TOOLS:
        return {**reply, "error": {"code": -32601, "message": f"Unknown request: {params.get('name') or method}"}}
    try:
        if game.is_finished:
            raise ToolError("The session is over.")
        if params["name"] in PLAYING and time.time() > game.deadline:
            raise ToolError(TIME_IS_UP)
        return {**reply, "result": {"content": getattr(game, params["name"])(params.get("arguments") or {})}}
    except (ToolError, ValueError, TypeError) as exc:
        game.run.log_step("tool_error", {"tool": params["name"], "error": str(exc)[:1000]})
        return {**reply, "result": {"content": [text(str(exc))], "isError": True}}


def main() -> None:
    parser = argparse.ArgumentParser()
    for name in ("--url", "--run", "--logs", "--deadline"):
        parser.add_argument(name, required=True)
    args = parser.parse_args()
    sys.stdin.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    logs = pathlib.Path(args.logs)
    game = Playtest(Unreal.connect(args.url), store.Run(pathlib.Path(args.run)), LogTail(logs), float(args.deadline), project=logs.parent.parent)
    for line in sys.stdin:
        if not line.strip():
            continue
        reply = answer(json.loads(line), game)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
