"""The error log counts every failure once, also after an old chat is opened again."""

from __future__ import annotations

import json
import pathlib
import sys
from typing import Any, Dict

import pytest

BRIDGE = pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/Bridge"
sys.path.insert(0, str(BRIDGE))

import slopydev_error_log as error_log  # noqa: E402

HOST = BRIDGE.parents[1] / "Source/InfHeartUnrealEditor/Private/InfHeartACPHost.cpp"


def event(**changes: Any) -> Dict[str, Any]:
    base = {
        "kind": "error", "source": "mcp_tool", "provider": "google", "session_id": "s1", "turn_id": "t1",
        "message": "Expected object parameter: arguments", "tool_name": "MCP Tool call_tool",
    }
    return {**base, **changes}


@pytest.fixture
def ledger(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    return error_log.ledger_path()


def test_failures_replayed_from_an_old_chat_are_not_counted_again(ledger: pathlib.Path) -> None:
    real, replayed = event(), event(session_id="", turn_id="")
    ledger.write_text(json.dumps(real) + "\n" + json.dumps(replayed) + "\n", encoding="utf-8")
    assert error_log.load_events() == [real]


@pytest.mark.parametrize("changes", [{"provider": "mcp_bridge"}, {"source": "harvest_cli"}, {"source": "acp_exit"}])
def test_other_errors_without_a_turn_still_count(ledger: pathlib.Path, changes: Dict[str, str]) -> None:
    other = event(session_id="", turn_id="", **changes)
    ledger.write_text(json.dumps(other) + "\n", encoding="utf-8")
    assert error_log.load_events() == [other]


def test_unreal_only_logs_tool_results_of_a_running_turn() -> None:
    source = HOST.read_text(encoding="utf-8")
    start = source.index('UpdType == TEXT("tool_call_update")')
    line = source[source.rindex("\n", 0, start):source.index("\n", start)]
    assert "bTurnInFlight" in line


@pytest.mark.parametrize("message", [
    "Cannot send prompt: Gemini CLI ACP session is not ready.",
    "CLI provider exited (1073807364): ",
    "GetObjectProperties on '/Game/A.A' (StaticMesh): the following properties could not be read:\n  - 'ExtendedBounds'",
])
def test_problems_fixed_in_2_5_0_are_known(message: str) -> None:
    fix = error_log.match_known_fix("none", message, message, {})
    assert fix is not None and fix["fixed_in_version"] == "2.5.0"
