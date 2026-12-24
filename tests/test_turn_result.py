"""How a turn of an agent CLI ended: its own cost, and whether the plan's limit cut it off."""

from __future__ import annotations

import io
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "Plugins" / "InfHeartUnreal" / "Content" / "Bridge"))
import slopydev_provider_acp as acp  # noqa: E402
import slopydev_turn_result as turn_result  # noqa: E402

LIMIT = "You've hit your 5-hour limit · resets 5:20am (Australia/Sydney)"


@pytest.fixture(autouse=True)
def own_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


def test_a_resumed_chat_costs_only_what_the_last_turn_added() -> None:
    costs = [turn_result.own_cost("a", total, is_resumed) for total, is_resumed in ((10.0, False), (15.0, True), (15.0, True))]
    assert costs == [10.0, 5.0, 0.0]


def test_an_old_chat_with_an_unknown_past_is_estimated_once() -> None:
    assert turn_result.own_cost("old", 40.0, True) is None
    assert turn_result.own_cost("old", 41.5, True) == 1.5


def test_a_cli_that_counts_from_zero_again_is_believed() -> None:
    turn_result.own_cost("a", 10.0, False)
    assert turn_result.own_cost("a", 2.0, True) == 2.0


def test_two_chats_do_not_mix() -> None:
    turn_result.own_cost("a", 10.0, False)
    assert turn_result.own_cost("b", 3.0, False) == 3.0


def run_claude(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, events: list[dict]) -> dict:
    class FakeProcess:
        returncode = 1
        stderr: tuple[str, ...] = ()
        stdin = io.StringIO()
        stdout = [json.dumps(e) + "\n" for e in events]

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(acp, "find_cli_binary", lambda provider: "claude")
    monkeypatch.setattr(acp, "detect_provider_meta", lambda provider, binary: {})
    monkeypatch.setattr(acp.tempfile, "mkdtemp", lambda prefix: str(tmp_path))
    agent = acp.SlopyDevAcpAdapter("claude")
    monkeypatch.setattr(agent, "emit_update", lambda update: None)
    monkeypatch.setattr(acp.subprocess, "Popen", lambda *a, **k: FakeProcess())
    return agent.run_turn_claude_or_grok("hi", [])


def said(text: str, model: str = "<synthetic>") -> dict:
    return {"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": text}]}}


@pytest.mark.parametrize("is_error", [True, False])
def test_a_claude_turn_that_hit_the_limit_says_so(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, is_error: bool) -> None:
    usage = run_claude(monkeypatch, tmp_path, [
        {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1798050000, "isUsingOverage": False}},
        said(LIMIT), {"type": "result", "session_id": "c", "is_error": is_error, "result": LIMIT, "total_cost_usd": 4.36}])
    assert usage["problem"] == {"text": LIMIT, "is_limit": True, "resets_at": 1798050000.0}
    assert usage["cost_usd"] == 4.36


def test_a_finished_claude_turn_has_no_problem(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    usage = run_claude(monkeypatch, tmp_path, [
        {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed_warning", "resetsAt": 1798050000}},
        said("The speed limit works.", "claude-opus-5-6"), {"type": "result", "session_id": "c", "is_error": False, "result": "The speed limit works.", "total_cost_usd": 1}])
    assert usage["problem"] is None


def test_an_error_that_is_no_limit_is_told_apart() -> None:
    assert turn_result.problem({"is_error": True, "result": "Please run /login"}, None) == {"text": "Please run /login", "is_limit": False, "resets_at": 0}
