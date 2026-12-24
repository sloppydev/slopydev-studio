"""The tools with which any agent has its work playtested by the Critic, a Google agent of its own."""

from __future__ import annotations

import asyncio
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
import slopydev_playtest_probe as probe  # noqa: E402
import slopydev_playtest_store as store  # noqa: E402

DEFAULT_URL = "http://127.0.0.1:8000/mcp"
MIN_MINUTES, MAX_MINUTES = 5, 45
MAX_WAIT_S = 240
POLL_S = 2.0


def _root() -> pathlib.Path:
    return store.playtests_dir(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_dir()))


def _is_alive(pid: int) -> bool:
    out = subprocess.run(  # noqa: S603, S607
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW, check=False
    )
    return str(pid) in out.stdout


def _running() -> store.Run | None:
    for run_id in store.list_runs(_root())[:3]:
        run = store.Run(_root() / run_id)
        status = run.status
        if status.get("state") in store.FINAL_STATES:
            continue
        if status.get("pid") and not _is_alive(int(status["pid"])):
            run.set_status("failed", error="The tester's process ended.")
            continue
        return run
    return None


def _answer(run: store.Run) -> str:
    status = run.status
    if status.get("state") not in store.FINAL_STATES:
        found = [f"[{f['severity']}] {f['title']}" for f in run.findings]
        return json.dumps({"run_id": run.run_id, "state": status.get("state"), "found_so_far": found,
                           "next": "The game is being played. Change nothing in the editor. Call wait_for_playtest again."})
    report = store.read_json(run.folder / "report.json", {})
    todo = {
        "pass": "The build passed. Say so, with the scores.",
        "needs_work": "Fix every blocker and major in fix_order and every checklist item that is lazy, broken or missing, save, then call request_playtest again.",
        "fail": "Fix the blockers first, then the majors, save, then call request_playtest again.",
    }
    return json.dumps({"state": status["state"], **({"error": status["error"]} if status.get("error") else {}), **report,
                       "next": todo.get(report.get("verdict", ""), "Tell the user that the test did not run, and why.")}, ensure_ascii=False)


@unreal.uclass()
class PlaytestCritic(unreal.ToolsetDefinition):
    """The Critic: an independent game tester (a Google model) that plays the running game with real key presses,
    judges mechanics, feel, level, pacing, story and direction, and returns a verdict with proved bugs, screenshots,
    logs and recommended fixes. Work on a game is not finished before the Critic has tested it."""

    @toolset_registry.tool_call
    @staticmethod
    def request_playtest(what_changed: str, should_do: list[str], focus: str = "", minutes: int = 15, only_these: bool = False) -> str:
        """Starts a playtest of the open level and returns its run_id at once. Save everything first. Then call
        wait_for_playtest and change nothing in the editor until it is done.

        Args:
            what_changed: What was built or fixed since the last test, and what a player should now be able to do.
            should_do: What the game is supposed to do, one checkable promise per line, such as "Dodge plays a full roll and
                avoids damage". Include what the user asked for. Items from earlier tests are kept and checked again.
            focus: What to look at first. Empty means the whole game.
            minutes: How long to play, from 5 to 45.
            only_these: Check nothing but should_do, and leave out the items of earlier tests. For an exam of a finished game.

        Returns:
            JSON with the run_id, or the reason why the test cannot start.
        """
        busy = _running()
        if busy:
            return json.dumps({"error": "A playtest is already running.", "run_id": busy.run_id})
        if unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_game_world():
            return json.dumps({"error": "The game is already being played. Stop it first."})
        loading = unreal.EditorLoadingAndSavingUtils
        unsaved = [p.get_name() for p in [*loading.get_dirty_map_packages(), *loading.get_dirty_content_packages()]]
        if unsaved:
            return json.dumps({"error": "Save first, because a crash would lose this work.", "unsaved": unsaved[:20]})
        root = _root()
        previous = next((r for r in store.list_runs(root) if (root / r / "report.md").exists()), "")
        known = [] if only_these else store.read_json(root / "checklist.json", [])
        checklist = store.merge_checklist(known, list(should_do))
        run = store.Run.create(root, {
            "checklist": checklist, "first": list(should_do), "only_these": only_these,
            "what_changed": what_changed, "focus": focus, "minutes": max(MIN_MINUTES, min(MAX_MINUTES, minutes)),
            "level": unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world().get_path_name(), "previous_run": previous,
        })
        project = unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_dir())
        with (run.folder / "runner_errors.txt").open("wb") as errors:
            process = subprocess.Popen(  # noqa: S603
                [unreal.get_interpreter_executable_path(), "-u", str(_BRIDGE / "slopydev_playtest_runner.py"),
                 "--project-dir", project, "--url", os.environ.get("SLOPYDEV_MCP_URL", DEFAULT_URL), "--run", str(run.folder)],
                stdin=subprocess.DEVNULL, stdout=errors, stderr=errors, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        run.set_status("starting", pid=process.pid)
        return json.dumps({"run_id": run.run_id, "folder": str(run.folder), "next": "Call wait_for_playtest. Change nothing until it is done."})

    @toolset_registry.tool_call
    @staticmethod
    async def wait_for_playtest(run_id: str = "", seconds: int = 100) -> str:
        """Waits for a playtest and returns its report, or its progress if it is still going. Call it again until the
        state is done or failed.

        Args:
            run_id: The run to wait for. Empty means the newest one.
            seconds: How long to wait at most, up to 240.

        Returns:
            JSON with the verdict, scores, findings, recommended fixes and the folder with screenshots and logs.
        """
        runs = store.list_runs(_root())
        chosen = run_id or (runs[0] if runs else "")
        if chosen not in runs:
            return json.dumps({"error": "There is no such playtest.", "runs": runs[:10]})
        run = store.Run(_root() / chosen)
        until = time.monotonic() + max(0, min(MAX_WAIT_S, seconds))
        while run.status.get("state") not in store.FINAL_STATES and time.monotonic() < until:
            await asyncio.sleep(POLL_S)
        _running()  # notices a tester that has died
        return _answer(run)

    @toolset_registry.tool_call
    @staticmethod
    def stop_playtest() -> str:
        """Stops the playtest that is running. What it had found is kept.

        Returns:
            JSON with the run that was stopped.
        """
        run = _running()
        if run is None:
            return json.dumps({"stopped": None})
        pid = run.status.get("pid")
        if pid:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, check=False)  # noqa: S603, S607
        unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).editor_request_end_play()
        probe.restore()  # the tester was ended by force, so it could not tidy up
        run.finish({"verdict": "needs_work", "not_tested": ["The session was stopped by hand."]})
        run.set_status("stopped")
        return json.dumps({"stopped": run.run_id, "findings": len(run.findings), "folder": str(run.folder)})


_registration = Registration([PlaytestCritic])


def install() -> bool:
    return _registration.register()
