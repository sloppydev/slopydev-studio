"""Only one session may hold a run, however many agents ask at once."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parent.parent
STAGE = "01_brief"
EXPIRED = "2020-01-01T00:00:00Z"


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.lock = root / "runs" / "chair" / "LOCK.json"
        self.editor_lock = root / "runs" / ".ue-editor.lock"

    def start(self, *args: str) -> subprocess.Popen:
        cmd = [sys.executable, "-I", str(self.root / "_tools" / "swarm_lock.py"), *args]
        return subprocess.Popen(cmd, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def run(self, *args: str) -> dict[str, Any]:
        out, err = self.start(*args).communicate(timeout=60)
        assert out, err
        return json.loads(out)

    def claim(self, *extra: str, agent: str = "claude", task: str = "chair") -> dict[str, Any]:
        return self.run(*self.claim_args(agent, task), *extra)

    @staticmethod
    def claim_args(agent: str = "claude", task: str = "chair") -> list[str]:
        return ["claim", task, "--agent", agent, "--model", "m", "--stage", STAGE]

    def expire_lock(self) -> None:
        data = json.loads(self.lock.read_text(encoding="utf-8"))
        self.lock.write_text(json.dumps({**data, "lease_expires_utc": EXPIRED}), encoding="utf-8")

    def pass_check(self) -> None:
        check = self.root / "runs" / "chair" / STAGE / "check.md"
        check.parent.mkdir(exist_ok=True)
        check.write_text("pass\n", encoding="utf-8")

    def complete(self, *extra: str) -> dict[str, Any]:
        return self.run("complete", "chair", "--stage", STAGE, "--next", "02_tripo_generate", *extra)


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    shutil.copytree(REPO / "_tools", tmp_path / "_tools", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(REPO / "_templates", tmp_path / "_templates")
    workspace = Workspace(tmp_path)
    assert workspace.run("init", "chair")["ok"]
    return workspace


def test_two_sessions_with_the_same_agent_name_cannot_share_a_run(ws: Workspace) -> None:
    assert ws.claim()["ok"]
    second = ws.claim()
    assert second["error"] == "run_locked"
    assert "lock_token" not in second["owner"]


def test_holder_can_renew_with_its_token(ws: Workspace) -> None:
    token = ws.claim()["lock_token"]
    renewed = ws.claim("--token", token)
    assert renewed["ok"] and renewed["lock_token"] == token
    assert renewed["failover_count"] == 0


def test_only_one_agent_wins_an_expired_lock(ws: Workspace) -> None:
    for _ in range(8):
        if not ws.lock.exists():
            ws.claim(agent="old")
        ws.expire_lock()
        racers = [ws.start(*ws.claim_args(f"agent{i}")) for i in range(6)]
        results = [json.loads(p.communicate(timeout=60)[0]) for p in racers]
        winners = [r for r in results if r["ok"]]
        assert len(winners) == 1
        assert json.loads(ws.lock.read_text(encoding="utf-8"))["lock_token"] == winners[0]["lock_token"]


@pytest.mark.parametrize("content", ["", "{broken", "[]"])
def test_damaged_lock_is_reported_stale_and_can_be_claimed(ws: Workspace, content: str) -> None:
    ws.lock.write_text(content, encoding="utf-8")
    assert ws.run("status", "chair")["runs"][0]["lock_stale"] is True
    assert ws.claim()["ok"]


def test_complete_needs_the_holders_token(ws: Workspace) -> None:
    token = ws.claim()["lock_token"]
    ws.pass_check()
    assert ws.complete()["error"] == "not_lock_holder"
    assert ws.complete("--token", "wrong")["error"] == "not_lock_holder"
    assert ws.lock.exists()
    assert ws.complete("--token", token)["ok"]
    assert not ws.lock.exists()


def test_session_that_lost_its_lease_cannot_disturb_the_new_holder(ws: Workspace) -> None:
    old = ws.claim()["lock_token"]
    ws.expire_lock()
    new = ws.claim(agent="codex")
    assert new["ok"] and new["failover_pickup"]
    ws.pass_check()
    for command in (["complete", "--stage", STAGE, "--next", "done"], ["handoff", "--reason", "x"], ["release"]):
        result = ws.run(command[0], "chair", *command[1:], "--token", old)
        assert result["error"] == "not_lock_holder"
    assert json.loads(ws.lock.read_text(encoding="utf-8"))["lock_token"] == new["lock_token"]


def test_handoff_releases_run_and_editor(ws: Workspace) -> None:
    token = ws.claim("--editor-lock")["lock_token"]
    assert ws.editor_lock.exists()
    result = ws.run("handoff", "chair", "--token", token, "--reason", "rate_limit", "--tripo-task-id", "t1")
    assert result["ok"] and result["tripo_task_id"] == "t1"
    assert not ws.lock.exists() and not ws.editor_lock.exists()
    assert ws.claim(agent="codex")["tripo_task_id"] == "t1"


def test_editor_is_shared_by_one_run_at_a_time(ws: Workspace) -> None:
    ws.run("init", "table")
    ws.claim("--editor-lock")
    blocked = ws.claim("--editor-lock", "--editor-wait", "0", task="table")
    assert blocked["error"] == "editor_locked"
    assert not (ws.root / "runs" / "table" / "LOCK.json").exists()
    ws.run("release", "table", "--force", "--editor-lock")
    assert ws.editor_lock.exists()


def test_failed_editor_wait_keeps_a_lease_already_held(ws: Workspace) -> None:
    ws.run("init", "table")
    ws.claim("--editor-lock", task="table")
    token = ws.claim()["lock_token"]
    assert ws.claim("--token", token, "--editor-lock", "--editor-wait", "0")["error"] == "editor_locked"
    assert ws.lock.exists()


def test_human_can_force_release(ws: Workspace) -> None:
    ws.claim()
    assert ws.run("release", "chair", "--force")["released_run_lock"] is True
    assert ws.claim()["ok"]
