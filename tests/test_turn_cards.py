"""What stays on screen after a turn: no dead Allow buttons, no read file called modified, the mode you chose."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

PLUGIN = pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal"
APP = (PLUGIN / "Content/WebUI/app.js").read_text(encoding="utf-8")
HOST = (PLUGIN / "Source/InfHeartUnrealEditor/Private/InfHeartACPHost.cpp").read_text(encoding="utf-8")


def js_function(name: str) -> str:
    found = re.search(rf"^  function {name}\(.*?^  }}$", APP, re.M | re.S)
    assert found, f"app.js has no {name}"
    return found.group(0)


def cpp_function(name: str) -> str:
    found = re.search(rf"^\S+ FInfHeartACPHost::{name}\(.*?^}}$", HOST, re.M | re.S)
    assert found, f"InfHeartACPHost.cpp has no {name}"
    return found.group(0)


def run_js(code: str) -> object:
    if not shutil.which("node"):
        pytest.skip("Node.js is not installed")
    done = subprocess.run(["node", "-"], input=code.encode(), capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr.decode()
    return json.loads(done.stdout)


def test_a_request_nobody_answered_loses_its_buttons_when_the_turn_ends() -> None:
    page = """const box = (html, open) => ({ innerHTML: html, querySelector: () => (open ? {} : null) });
const waiting = box('<button>Allow</button>', true); const decided = box('Decision: Allow', false);
const document = { querySelectorAll: () => [waiting, decided] };"""
    result = run_js(f"{page}\n{js_function('closeOpenPermissionCards')}\ncloseOpenPermissionCards();"
                    "process.stdout.write(JSON.stringify([waiting.innerHTML, decided.innerHTML]));")
    assert "<button" not in result[0] and "Not answered" in result[0]
    assert result[1] == "Decision: Allow"


@pytest.mark.parametrize("event", ["turn_complete", "session_ready"])
def test_the_cards_are_closed_at_the_end_of_a_turn_and_on_a_new_session(event: str) -> None:
    start = APP.index(f"if (type === '{event}')")
    assert "closeOpenPermissionCards()" in APP[start:start + 200]


@pytest.mark.parametrize("kind, changed", [("read", False), ("search", False), ("fetch", False), ("edit", True), ("delete", True), ("", True)])
def test_only_files_that_were_written_count_as_modified(kind: str, changed: bool) -> None:
    constant = re.search(r"const READ_ONLY_KINDS = \[.*?\];", APP)
    assert constant
    entry = json.dumps({"filePath": "C:/a/b.json", "kind": kind})
    code = f"{constant.group(0)}\n{js_function('isChangedFile')}\nprocess.stdout.write(JSON.stringify(isChangedFile({entry})));"
    assert run_js(code) is changed


def test_the_agents_own_mode_update_does_not_replace_the_mode_you_chose() -> None:
    handler = cpp_function("HandleRpcNotification")
    assert 'TEXT("config_option_update")' in handler and "ShowChosenMode(" in handler


def test_calls_that_you_stopped_are_not_logged_as_errors() -> None:
    assert "bTurnCancelled = true" in cpp_function("CancelTurn")
    assert "bLooksFailed && !bTurnCancelled" in cpp_function("HandleRpcNotification")


def test_a_google_row_names_the_unreal_tool_it_runs() -> None:
    nested = {"ServerName": "slopydev-unreal", "ToolName": "call_tool",
              "Arguments": {"toolset_name": "EditorToolset.LevelToolset", "tool_name": "FindActors", "arguments": {}}}
    code = f"{js_function('describeToolCall')}\nprocess.stdout.write(JSON.stringify(describeToolCall('MCP Tool call_tool', {json.dumps(nested)})));"
    assert run_js(code) == {"cat": "UE", "catClass": "ue", "label": "LevelToolset.FindActors", "isUe": True}


def test_only_real_work_in_unreal_shows_a_before_and_after_picture() -> None:
    code = f"{js_function('describeToolCall')}\nprocess.stdout.write(JSON.stringify(describeToolCall('MCP Tool describe_tools', {{}})));"
    assert run_js(code)["isLookup"] is True


@pytest.mark.parametrize("sent, stopping, shown", [("failed", True, "stopped"), ("error", True, "stopped"), ("failed", False, "failed"),
                                                   ("completed", True, "completed"), ("PENDING", False, "pending")])
def test_a_call_you_stopped_is_shown_as_stopped_and_not_as_an_error(sent: str, stopping: bool, shown: str) -> None:
    code = f"{js_function('shownStatus')}\nprocess.stdout.write(JSON.stringify(shownStatus({json.dumps(sent)}, {json.dumps(stopping)})));"
    assert run_js(code) == shown
