"""The tools that start, follow and stop the Producer: one wish in, a tested game out."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import time

import toolset_registry
from toolset_registry.registration import Registration
import unreal

_BRIDGE = pathlib.Path(__file__).resolve().parents[1] / "Bridge"
if str(_BRIDGE) not in sys.path:
    sys.path.append(str(_BRIDGE))
import slopydev_playtest_store as store  # noqa: E402
import slopydev_playtest_toolset as critic  # noqa: E402
import slopydev_snapshots as snapshots  # noqa: E402

MIN_HOURS, MAX_HOURS = 1, 48
BUILDERS = ("claude", "chatgpt", "grok")
DETACHED = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP


def _project() -> pathlib.Path:
    return pathlib.Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_dir()))


def _root() -> pathlib.Path:
    return _project() / "Saved" / "InfHeartUnreal" / "Producer"


def _newest() -> pathlib.Path | None:
    runs = store.list_runs(_root())
    return _root() / runs[0] if runs else None


def _state(folder: pathlib.Path | None) -> dict:
    state = store.read_json(folder / "state.json", {}) if folder else {}
    if state.get("state") in ("starting", "running") and not critic._is_alive(int(state.get("pid") or 0)):
        return {**state, "state": "broken_off", "ending": "The Producer's process ended. Call resume_producer to go on."}
    return state


def _launch(folder: pathlib.Path, *more: str) -> int:
    uproject = pathlib.Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.get_project_file_path()))
    engine = pathlib.Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.engine_dir())).parent
    with (folder / "producer_errors.txt").open("ab") as errors:
        process = subprocess.Popen(  # noqa: S603
            [unreal.get_interpreter_executable_path(), "-u", str(_BRIDGE / "slopydev_producer.py"), "--folder", str(folder),
             "--uproject", str(uproject), "--engine", str(engine), "--url", os.environ.get("SLOPYDEV_MCP_URL", critic.DEFAULT_URL), *more],
            stdin=subprocess.DEVNULL, stdout=errors, stderr=errors, creationflags=DETACHED, close_fds=True)
    store.write_json(folder / "state.json", {**store.read_json(folder / "state.json", {}), "state": "starting", "pid": process.pid})
    return process.pid


@unreal.uclass()
class Producer(unreal.ToolsetDefinition):
    """The Producer: builds a game by itself for hours. It plans, runs its own builder agent, has the Critic play every step,
    keeps each version that passed, goes back when the game got worse, and restarts Unreal after a crash."""

    @toolset_registry.tool_call
    @staticmethod
    def start_producer(wish: str, hours: float = 8.0, builder: str = "claude", model: str = "claude-opus-5-6", effort: str = "medium") -> str:
        """Starts the Producer and returns at once. Only call it when the user asked for it. Afterwards end your turn and
        change nothing in the editor: the Producer's builder works there.

        Args:
            wish: What the user wants, in their own words, with their answers to your questions.
            hours: How long it may work at most, from 1 to 48.
            builder: Which agent builds: claude, chatgpt or grok.
            model: The builder's model. Empty means the agent's own default.
            effort: How hard the builder thinks: low, medium, high, xhigh or max.

        Returns:
            JSON with the folder of the run, or the reason why it cannot start.
        """
        if _state(_newest()).get("state") in ("starting", "running"):
            return json.dumps({"error": "The Producer is already working.", "folder": str(_newest())})
        if builder not in BUILDERS or len(wish.strip()) < 10:
            return json.dumps({"error": f"Give the user's wish in words, and a builder from: {', '.join(BUILDERS)}."})
        folder = _root() / store.new_run_id(_root())
        folder.mkdir(parents=True)
        deadline = time.time() + max(MIN_HOURS, min(MAX_HOURS, hours)) * 3600
        store.write_json(folder / "state.json", {
            "wish": wish.strip(), "builder": builder, "model": model, "effort": effort, "deadline": deadline, "started": store.now_iso(),
            "tasks": [], "best": {}, "scores": []})
        _launch(folder)
        return json.dumps({"started": True, "folder": str(folder), "next": "Tell the user that it is working and end your turn. Change nothing in Unreal."})

    @toolset_registry.tool_call
    @staticmethod
    def producer_status() -> str:
        """Says what the Producer is doing, which tasks are done and how the scores went.

        Returns:
            JSON with the state, the tasks, the scores and the folder.
        """
        folder = _newest()
        state = _state(folder)
        if not state:
            return json.dumps({"state": "never started"})
        tasks = [{k: t.get(k) for k in ("title", "state", "attempts", "version") if t.get(k) is not None} for t in state.get("tasks", [])]
        kept = {k: state[k] for k in ("state", "doing", "ending", "title", "pitch", "scores", "full_scores", "verdict") if state.get(k)}
        return json.dumps({**kept, "tasks": tasks, "hours_left": round(max(0.0, state["deadline"] - time.time()) / 3600, 1), "folder": str(folder)}, ensure_ascii=False)

    @toolset_registry.tool_call
    @staticmethod
    def stop_producer() -> str:
        """Stops the Producer. Saved versions and finished work stay.

        Returns:
            JSON with the folder of the run that is stopping.
        """
        folder = _newest()
        if folder is None or _state(folder).get("state") not in ("starting", "running"):
            return json.dumps({"stopping": None})
        (folder / "stop").write_text(store.now_iso(), encoding="utf-8")
        return json.dumps({"stopping": str(folder), "next": "It ends within a minute. Its report.md says what is finished."})

    @toolset_registry.tool_call
    @staticmethod
    def resume_producer(more_hours: float = 0.0) -> str:
        """Goes on with the newest run after a stop, a restart of the PC or the end of its time.

        Args:
            more_hours: Time to add from now. 0 keeps the old end.

        Returns:
            JSON with the folder of the run, or the reason why it cannot go on.
        """
        folder = _newest()
        state = _state(folder)
        if folder is None or state.get("state") in ("starting", "running"):
            return json.dumps({"error": "There is nothing to resume." if folder is None else "The Producer is already working."})
        deadline = time.time() + min(MAX_HOURS, more_hours) * 3600 if more_hours > 0 else state["deadline"]
        if deadline < time.time():
            return json.dumps({"error": "Its time is up. Pass more_hours."})
        (folder / "stop").unlink(missing_ok=True)
        store.write_json(folder / "state.json", {**store.read_json(folder / "state.json", {}), "deadline": deadline, "ending": ""})
        _launch(folder)
        return json.dumps({"resumed": True, "folder": str(folder)})


    @toolset_registry.tool_call
    @staticmethod
    def go_back_to_version(version: str) -> str:
        """Brings a version back that the Producer saved. Only call it when the user asked for it and named or chose the version.
        It saves everything, closes Unreal, puts the files back and opens Unreal again. The present state is saved first as a
        version of its own, so this can be undone. End your turn afterwards.

        Args:
            version: The name of the version, as in the report or in the error of this tool, such as 20261223-214522.

        Returns:
            JSON that says it has started, or the versions there are.
        """
        folder = _newest()
        names = snapshots.Snapshots(_project()).names()
        if folder is None or version not in names:
            return json.dumps({"error": "There is no such version.", "versions": names})
        if _state(folder).get("state") in ("starting", "running"):
            return json.dumps({"error": "The Producer is working. Stop it first."})
        (folder / "stop").unlink(missing_ok=True)
        _launch(folder, "--go-back", version)
        return json.dumps({"started": True, "next": "Unreal closes and opens again by itself in a few minutes. End your turn."})


_registration = Registration([Producer])


def install() -> bool:
    return _registration.register()
