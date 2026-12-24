"""Runs one playtest: starts a Google agent of its own, gives it the master prompt and the game, and waits for its report.

It is a separate process, so the agent that asked for the test keeps its own chat and its own model.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import sys
import time
from typing import Any, Callable, Dict, List

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import slopydev_acp_client as acp  # noqa: E402
import slopydev_playbook as playbook  # noqa: E402
import slopydev_playtest_server as server  # noqa: E402
import slopydev_playtest_store as store  # noqa: E402

Json = Dict[str, Any]

HERE = pathlib.Path(__file__).resolve().parent
MASTER_PROMPT = HERE / "playtester" / "MASTER_PROMPT.md"
MODEL, EFFORT = "gemini-4-neon", "high"
START_TIMEOUT_S = 90.0
GRACE_S = 420.0  # for the step that was running when the time ended, the findings and the report
MAX_REMINDERS = 3
MAX_CHATS = 3
MAX_MEMORY_CHARS = 12_000
OUR_TOOLS = frozenset(server.TOOLS)
READING = frozenset({"read", "search", "think"})
PICTURE_ENDINGS = (".png", ".jpg", ".jpeg", ".webp")
REMINDER = "You have not called `finish`, so there is no report yet. Go on testing if minutes are left. Otherwise call `finish` now."


class RunFailed(acp.AgentError):
    """The test could not be carried out. The message is for the user."""


def find_google_cli() -> str:
    local = pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"
    found = str(local) if local.is_file() else shutil.which("agy")
    if not found:
        raise RunFailed("Google's agent (agy) is not installed. Choose Google in SLOPYDEV once to install it and sign in.")
    return found


def load_choice() -> Json:
    """The user may pick another Google model in playtester.json. Anything else is ignored."""
    path = pathlib.Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "SlopyDev" / "playtester.json"
    raw = store.read_json(path, {})
    chosen = raw if isinstance(raw, dict) else {}
    model = str(chosen.get("model", MODEL))
    return {"model": model if model.startswith("gemini") else MODEL, "effort": str(chosen.get("effort", EFFORT))}


def is_allowed(params: Json) -> bool:
    """The tester may use its own tools and read files. It may not change anything."""
    call = params.get("toolCall") or {}
    kind = str(call.get("kind") or "other")
    if kind in READING:
        return True
    raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
    names = {str(raw.get(k, "")) for k in ("tool_name", "ToolName")}
    servers = {str(raw.get(k, "")) for k in ("server_name", "ServerName")}
    # Google calls an MCP tool "execute", as it does a shell command. Only the server and the tool tell them apart.
    has_command = any(re.search("command|script|cmd", str(key), re.I) for key in raw)
    return kind in ("execute", "other") and servers - {""} == {"playtest"} and bool(names & OUR_TOOLS) and not has_command


def watch_pictures(run: store.Run) -> Callable[[Json], None]:
    """Keeps the tester's log, and counts whether it can open the pictures it is shown."""
    def log(entry: Json) -> None:
        run.log_agent(entry)
        raw = entry.get("rawInput") if isinstance(entry.get("rawInput"), dict) else {}
        is_picture = any(str(v).lower().endswith(PICTURE_ENDINGS) for v in raw.values())
        if entry.get("kind") == "read" and is_picture and entry.get("status") in ("completed", "failed"):
            run.count_picture(entry["status"] == "completed")
    return log


def checklist_words(request: Json) -> str:
    """What matters now comes first: a session is too short to look at everything again."""
    everything = request.get("checklist") or []
    if request.get("only_these"):
        return ("## The questions\nAnswer exactly these in `finish`, copied word for word, and add none. Reach each of them before you look closer at any.\n"
                + "\n".join(f"- {c}" for c in everything))
    first = {store.same(c) for c in request.get("first") or []}
    now, old = [c for c in everything if store.same(c) in first], [c for c in everything if store.same(c) not in first]
    rule = ("Answer each item in `finish`, copied word for word. Add what the wishes and notes below promise and this list leaves out.")
    if not now:
        return f"## The checklist: what this game is supposed to do\n{rule}\n" + ("\n".join(f"- {c}" for c in old) or "- (empty: write it yourself)")
    parts = [f"## Test these first: what this build is about\n{rule}\n" + "\n".join(f"- {c}" for c in now)]
    if old:
        parts.append("## Must still work\nEarlier sessions confirmed these. Notice when one is broken, but spend no time on them before the list above is "
                     "answered: `not_tested` is a fair answer here.\n" + "\n".join(f"- {c}" for c in old))
    return "\n\n".join(parts)


def user_wishes(project_dir: pathlib.Path) -> str:
    """What the user asked for in the newest saved chats, in their own words."""
    folder = project_dir / "Saved" / "InfHeartUnreal" / "Sessions"
    newest = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:MAX_CHATS] if folder.is_dir() else []
    said: List[str] = []
    for path in reversed(newest):
        saved = store.read_json(path, {})
        try:
            messages = json.loads(saved.get("transcriptJson") or "[]")
        except (ValueError, AttributeError):
            continue
        said += [str(m.get("text", ""))[:1500] for m in messages if isinstance(m, dict) and m.get("role") == "user"]
    return "\n---\n".join(said)[-MAX_MEMORY_CHARS:]


def brief(run: store.Run, project_dir: pathlib.Path, minutes: float) -> str:
    request = run.request
    memory = store.read_json(project_dir / ".infheart" / "memory.json", {})
    parts = [
        MASTER_PROMPT.read_text(encoding="utf-8"),
        "# This session",
        f"You have {minutes:g} minutes. Project folder: {project_dir}",
        f"## What the builder says changed\n{request.get('what_changed') or 'Not said.'}",
        f"## What to look at first\n{request.get('focus') or 'The whole game.'}",
        checklist_words(request),
        "## What the user asked for, in their own words (the later message wins)\n" + (user_wishes(project_dir) or "Nothing saved."),
        "## The game's own notes (its direction and plan)\n" + json.dumps(memory, ensure_ascii=False)[:MAX_MEMORY_CHARS],
    ]
    aims = playbook.for_project(project_dir)
    if aims:
        parts.append("## The targets for this genre and feeling. Measure against them, and name the target you use\n" + aims)
    own = project_dir / ".infheart" / "playtester.md"
    if own.is_file():
        parts.append("## What the user wants from you in this project\n" + own.read_text(encoding="utf-8")[:MAX_MEMORY_CHARS])
    last = run.folder.parent / str(request.get("previous_run") or "none") / "report.md"
    if last.is_file() and not request.get("only_these"):
        parts.append("## The report before this one. Check each fix, and list the result in `retest`\n" + last.read_text(encoding="utf-8")[:40_000])
    parts.append("Start with Pass 0 now. The controls and the goal are for you to find out.")
    return "\n\n".join(parts)


def open_session(agent: acp.Agent, args: argparse.Namespace, run: store.Run, deadline: float) -> str:
    agent.request("initialize", {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}}}, START_TIMEOUT_S)
    tools = {
        "name": "playtest", "command": sys.executable, "env": [],
        "args": ["-u", str(HERE / "slopydev_playtest_server.py"), "--url", args.url, "--run", str(run.folder),
                 "--logs", str(pathlib.Path(args.project_dir) / "Saved" / "Logs"), "--deadline", str(deadline)],
    }
    session = agent.request("session/new", {"cwd": args.project_dir, "mcpServers": [tools]}, START_TIMEOUT_S)["sessionId"]
    choice = load_choice()
    for option, value in (("model", choice["model"]), ("thought_level", choice["effort"])):
        agent.request("session/set_config_option", {"sessionId": session, "configId": option, "value": value}, START_TIMEOUT_S)
    run.set_status("playing", model=choice["model"], effort=choice["effort"])
    return session


def play(args: argparse.Namespace, run: store.Run) -> None:
    minutes = float(run.request.get("minutes", 15))
    deadline = time.time() + minutes * 60
    agent = acp.Agent([args.agy or find_google_cli(), "acp"], pathlib.Path(args.project_dir), watch_pictures(run),
                      run.folder / "tester_errors.txt", is_allowed, "Google's agent")
    try:
        session = open_session(agent, args, run, deadline)
        words = brief(run, pathlib.Path(args.project_dir), minutes)
        for _ in range(MAX_REMINDERS + 1):
            left = deadline + GRACE_S - time.time()
            if left <= 0:
                break
            agent.request("session/prompt", {"sessionId": session, "prompt": [{"type": "text", "text": words}]}, left)
            agent.flush_speech()
            if (run.folder / "report.json").exists():
                return
            words = REMINDER
        raise RunFailed("The tester ended without a verdict.")
    finally:
        agent.close()


def stop_the_game(url: str) -> None:
    try:
        unreal = server.Unreal.connect(url)
        if unreal.value("EditorToolset.EditorAppToolset", "IsPIERunning", {}):
            unreal.value("EditorToolset.EditorAppToolset", "StopPIE", {})
        unreal.probe("restore()")
    except (OSError, server.ToolError) as exc:
        print(f"slopydev playtest: could not stop the game: {exc}", file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser()
    for name in ("--project-dir", "--url", "--run"):
        parser.add_argument(name, required=True)
    parser.add_argument("--agy", default="")
    args = parser.parse_args()
    run = store.Run(pathlib.Path(args.run))
    run.set_status("starting", pid=os.getpid())
    try:
        play(args, run)
        run.set_status("done")
    except Exception as exc:  # whoever asked is waiting for an answer, whatever went wrong
        if (run.folder / "report.json").exists():
            run.set_status("done", note=f"The report was handed in, but then: {exc}")
        else:
            run.finish({"verdict": "needs_work", "not_tested": [f"The session broke off early: {exc}"]})
            run.set_status("failed", error=str(exc))
    finally:
        stop_the_game(args.url)


if __name__ == "__main__":
    main()
