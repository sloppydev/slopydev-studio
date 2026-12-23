"""A long turn is saved while it runs, and a saved chat reopens with the agent's own memory of it."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

CONTENT = pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content"
APP = (CONTENT / "WebUI/app.js").read_text(encoding="utf-8")

sys.path.insert(0, str(CONTENT / "Bridge"))
import slopydev_chat_links as links  # noqa: E402
import slopydev_provider_acp as acp  # noqa: E402


def js_function(name: str) -> str:
    found = re.search(rf"^  (?:async )?function {name}\(.*?^  }}$", APP, re.M | re.S)
    assert found, f"app.js has no {name}"
    return found.group(0)


def run_js(code: str) -> object:
    if not shutil.which("node"):
        pytest.skip("Node.js is not installed")
    done = subprocess.run(["node", "-"], input=code.encode(), capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr.decode()
    return json.loads(done.stdout)


def saved_messages(state: str) -> list:
    return run_js(
        f"const state = {state};\nconst getActiveModelDisplay = () => 'Claude'; const getActiveRoleDisplayLabel = () => 'Director';\n"
        "const extractNextStepsFromMarkdown = (t) => ({ cleanMarkdown: t });\n"
        f"{js_function('messagesToSave')}\nprocess.stdout.write(JSON.stringify(messagesToSave()));")


def test_the_unfinished_answer_is_saved_with_the_request() -> None:
    saved = saved_messages("{ transcriptHistory: [{ role: 'user', text: 'Build it' }], currentAssistantCard: {}, currentMarkdownBuffer: 'Terrain is in.' }")
    assert [m["role"] for m in saved] == ["user", "assistant"]
    assert saved[1]["text"] == "Terrain is in."


@pytest.mark.parametrize("card, text", [("null", "'old text'"), ("{}", "''")])
def test_nothing_is_added_when_no_answer_is_being_written(card: str, text: str) -> None:
    saved = saved_messages(f"{{ transcriptHistory: [{{ role: 'user', text: 'Hi' }}], currentAssistantCard: {card}, currentMarkdownBuffer: {text} }}")
    assert [m["role"] for m in saved] == ["user"]


def test_many_updates_make_one_save_until_the_wait_is_over() -> None:
    result = run_js(
        "const state = { progressSaveTimer: null }; const waits = []; let saves = 0;\n"
        "const window = { setTimeout: (fn, ms) => { waits.push(fn); return waits.length; } };\n"
        "const PROGRESS_SAVE_MS = 5000; const saveCurrentSession = () => { saves += 1; };\n"
        f"{js_function('saveProgressSoon')}\nsaveProgressSoon(); saveProgressSoon(); saveProgressSoon();\n"
        "const queued = waits.length; waits[0](); saveProgressSoon();\n"
        "process.stdout.write(JSON.stringify([queued, saves, waits.length]));")
    assert result == [1, 1, 2]


def test_the_request_and_each_step_of_a_turn_are_saved() -> None:
    sent = APP.index("const ok = await ue().sendpromptjson")
    assert "saveProgressSoon();" in APP[sent:sent + 600]
    updates = APP[APP.index("if (type === 'session_update'"):]
    assert "saveProgressSoon();" in updates[:400]


@pytest.fixture
def local_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> pathlib.Path:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    return tmp_path


def test_a_chat_reopens_with_the_agents_own_id(local_folder: pathlib.Path) -> None:
    links.remember("panel-1", "claude-1")
    links.remember("panel-2", "claude-2")
    assert links.find("panel-1") == "claude-1"
    assert links.find("unknown") == ""


def test_a_broken_list_does_not_stop_a_chat(local_folder: pathlib.Path) -> None:
    links.links_path().parent.mkdir(parents=True)
    links.links_path().write_text("not json", encoding="utf-8")
    assert links.find("panel-1") == ""
    links.remember("panel-1", "claude-1")
    assert links.find("panel-1") == "claude-1"


def test_only_the_newest_links_are_kept(local_folder: pathlib.Path) -> None:
    for number in range(links.MAX_LINKS + 5):
        links.remember(f"panel-{number}", f"cli-{number}")
    assert links.find("panel-0") == ""
    assert links.find(f"panel-{links.MAX_LINKS + 4}") == f"cli-{links.MAX_LINKS + 4}"


def open_chat(session_id: str) -> acp.SlopyDevAcpAdapter:
    adapter = acp.SlopyDevAcpAdapter("claude")
    adapter.binary = "claude"
    adapter.send_result = lambda *_: None
    adapter.handle_session_open(1, {"sessionId": session_id, "cwd": "."}, True)
    return adapter


def test_reopening_a_chat_uses_the_linked_id_or_its_own(local_folder: pathlib.Path) -> None:
    panel, own = "a" * 36, "b" * 36
    links.remember(panel, "c" * 36)
    assert open_chat(panel).cli_session_id == "c" * 36
    assert open_chat(own).cli_session_id == own


def test_the_agents_id_is_written_down_as_soon_as_it_is_known(local_folder: pathlib.Path) -> None:
    adapter = open_chat("a" * 36)
    adapter.note_cli_session("d" * 36)
    assert adapter.cli_session_id == "d" * 36
    assert links.find("a" * 36) == "d" * 36
