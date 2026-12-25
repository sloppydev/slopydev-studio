"""The Critic plays with real keys, proves what it reports, changes nothing, and always leaves a report."""

from __future__ import annotations

import ast
import base64
import json
import math
import pathlib
import re
import subprocess
import sys
import time
import types
from typing import Any, Dict, List
from unittest import mock

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONTENT = ROOT / "Plugins/InfHeartUnreal/Content"
sys.path.insert(0, str(CONTENT / "Bridge"))
import slopydev_acp_client as acp  # noqa: E402
import slopydev_playtest_runner as runner  # noqa: E402
import slopydev_playtest_server as server  # noqa: E402
import slopydev_playtest_store as store  # noqa: E402

APP = (CONTENT / "WebUI/app.js").read_text(encoding="utf-8")
MASTER = (CONTENT / "Bridge/playtester/MASTER_PROMPT.md").read_text(encoding="utf-8")
TOOLSET = (CONTENT / "Python/slopydev_playtest_toolset.py").read_text(encoding="utf-8")
FINDING = {"title": "Dodge does nothing", "severity": "major", "area": "combat", "steps": ["Press C"], "expected": "A roll",
           "actual": "Nothing", "recommended_fix": "Bind IA_Dodge", "screenshots": [1]}
SUMMARY = {"verdict": "pass", "first_impression": "ok", "direction": "ok", "what_works": [], "scores": {"combat": 4}, "not_tested": [],
           "checklist": [{"item": "Dodge rolls", "status": "works", "why": "seen"}]}


class FakeUnreal(server.Unreal):
    def __init__(self) -> None:
        self.calls: List[str] = []
        self.views: List[Dict[str, Any]] = []
        self.is_playing = False

    def call(self, toolset: str, tool: str, arguments: Dict[str, Any]) -> List[Dict[str, Any]]:
        script = (arguments.get("script") or {}).get("content", "")
        self.calls.append(script.split("probe.")[-1] if script else tool)
        if tool == "CaptureGameViewport":
            return [{"type": "image", "data": base64.b64encode(b"picture").decode(), "mimeType": "image/jpeg"}]
        if tool in ("StartPIE", "StopPIE"):
            self.is_playing = tool == "StartPIE"
        value: Any = {"IsPIERunning": self.is_playing, "execute_python": '{"ok": true}'}.get(tool)
        if "probe.face(" in script:
            value = json.dumps(self.views.pop(0) if len(self.views) > 1 else self.views[0])
        if tool == "ApplyInput":
            value = {"entries": [{"heldTicks": 60, "handledTicks": 0, "mappedTo": "", "bHasHandler": False} for _ in arguments["request"]["entries"]]}
        return [{"type": "text", "text": json.dumps({"returnValue": value})}]


@pytest.fixture
def run(tmp_path: pathlib.Path) -> store.Run:
    return store.Run.create(store.playtests_dir(str(tmp_path)), {"what_changed": "a dodge", "minutes": 5})


@pytest.fixture
def game(run: store.Run, tmp_path: pathlib.Path) -> server.Playtest:
    (tmp_path / "Game.log").write_text("old: Error: before the test\n")
    return server.Playtest(FakeUnreal(), run, server.LogTail(tmp_path), time.time() + 600, sleep=lambda _: None)


def call(game: server.Playtest, name: str, **args: Any) -> Dict[str, Any]:
    reply = server.answer({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}, game)
    assert reply
    return reply["result"]


def test_a_dead_key_is_shown_to_the_tester_with_a_picture(game: server.Playtest, run: store.Run) -> None:
    result = call(game, "play", moves=[{"keys": ["C"], "seconds": 1.0}])
    facts = json.loads(result["content"][0]["text"])
    assert facts["moves"][0]["keys"]["C"] == {"handled_ticks": 0, "has_handler": False, "mapped_to": []}
    assert result["content"][-1]["type"] == "image" and run.shot_path(1).read_bytes() == b"picture"


def test_the_game_is_frozen_only_while_the_tester_thinks(game: server.Playtest) -> None:
    call(game, "play", moves=[{"keys": ["W"], "seconds": 0.2}])
    calls = game.unreal.calls
    assert calls.index("resume()") < calls.index("ApplyInput") < calls.index("freeze()") < calls.index("CaptureGameViewport")


def test_only_new_log_problems_are_reported_and_kept(game: server.Playtest, run: store.Run, tmp_path: pathlib.Path) -> None:
    with (tmp_path / "Game.log").open("a") as log:
        log.write("LogTemp: Display: fine\nLogScript: Warning: Accessed None\nLogFab: Error: noise\n")
    facts = json.loads(call(game, "look")["content"][0]["text"])
    assert facts["log"] == ["LogScript: Warning: Accessed None"]
    assert "Accessed None" in (run.folder / "unreal_log.txt").read_text()


@pytest.mark.parametrize("change", [{"screenshots": []}, {"screenshots": [99]}, {"recommended_fix": ""}, {"severity": "awful"}])
def test_a_finding_without_proof_or_fix_is_refused(game: server.Playtest, run: store.Run, change: Dict[str, Any]) -> None:
    call(game, "look")
    assert call(game, "report_finding", **{**FINDING, **change})["isError"] and not run.findings
    assert "isError" not in call(game, "report_finding", **FINDING) and len(run.findings) == 1


def test_a_major_problem_cannot_pass_and_the_report_has_everything(game: server.Playtest, run: store.Run) -> None:
    call(game, "start_game")
    call(game, "report_finding", **{**FINDING, "title": "<b>Dodge</b>"})
    call(game, "finish", **SUMMARY)
    report = store.read_json(run.folder / "report.json", {})
    assert report["verdict"] == "needs_work" and not game.unreal.is_playing
    page = (run.folder / "report.html").read_text(encoding="utf-8")
    assert "<b>Dodge" not in page and "screenshots/001.jpg" in page
    assert "Bind IA_Dodge" in (run.folder / "report.md").read_text(encoding="utf-8")
    assert call(game, "play", moves=[{"keys": ["W"], "seconds": 1}])["isError"]


@pytest.mark.parametrize("moves", [[], "W", [{"keys": "W", "seconds": 1}], [{"keys": ["W"], "seconds": 999}]])
def test_senseless_moves_are_refused(moves: Any) -> None:
    with pytest.raises(server.ToolError):
        server.clean_moves(moves)


@pytest.mark.parametrize("call_info, allowed", [
    ({"kind": "read", "title": "Read Hero.cpp"}, True),
    ({"kind": "execute", "title": "MCP Tool play", "rawInput": {"ServerName": "playtest", "ToolName": "play", "Arguments": {}}}, True),
    ({"kind": "execute", "rawInput": {"ServerName": "playtest", "ToolName": "play", "CommandLine": "del x"}}, False),
    ({"kind": "other", "rawInput": {"ServerName": "unreal-mcp", "ToolName": "play"}}, False),
    ({"kind": "other", "title": "unreal-mcp/call_tool"}, False),
    ({"kind": "edit", "rawInput": {"ServerName": "playtest", "ToolName": "play"}}, False),
    ({"kind": "execute", "title": "git push"}, False),
])
def test_the_tester_can_play_and_read_but_not_change(call_info: Dict[str, Any], allowed: bool) -> None:
    assert runner.is_allowed({"toolCall": call_info}) is allowed


def run_with_fake(run: store.Run, tmp_path: pathlib.Path, mode: str, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    start = acp.subprocess.Popen
    monkeypatch.setenv("FAKE_MODE", mode)
    monkeypatch.setattr(acp.subprocess, "Popen",
                        lambda cmd, **kw: start([sys.executable, str(ROOT / "tests/fake_playtester.py")] if cmd[0] == "fake" else cmd, **kw))
    monkeypatch.setattr(runner, "stop_the_game", lambda url: None)
    monkeypatch.setattr(sys, "argv", ["x", "--project-dir", str(tmp_path), "--url", "http://127.0.0.1:1/mcp", "--run", str(run.folder), "--agy", "fake"])
    runner.main()
    return run.status


def test_a_session_gets_the_master_prompt_and_cannot_edit(run: store.Run, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_with_fake(run, tmp_path, "good", monkeypatch)["state"] == "done"
    prompt = (run.folder / "prompt.txt").read_text(encoding="utf-8")
    assert "# You are the Critic" in prompt and "a dodge" in prompt
    assert store.read_json(run.folder / "answer.json", {})["result"]["outcome"]["optionId"] == "no"


def test_a_tester_that_forgets_its_verdict_is_reminded(run: store.Run, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_with_fake(run, tmp_path, "forgets", monkeypatch)["state"] == "done"


def test_a_report_counts_even_when_the_testers_program_never_ends(run: store.Run, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store.write_json(run.folder / "request.json", {**run.request, "minutes": 0})
    monkeypatch.setattr(runner, "GRACE_S", 3.0)
    status = run_with_fake(run, tmp_path, "hangs", monkeypatch)
    assert status["state"] == "done" and store.read_json(run.folder / "report.json", {})["verdict"] == "pass"


@pytest.mark.parametrize("mode", ["dies", "silent"])
def test_a_broken_session_still_ends_with_a_report_that_does_not_pass(
    run: store.Run, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    status = run_with_fake(run, tmp_path, mode, monkeypatch)
    assert status["state"] == "failed" and status["error"]
    assert store.read_json(run.folder / "report.json", {})["verdict"] == "needs_work"


def test_the_master_prompt_names_every_tool_it_depends_on_and_every_severity() -> None:
    for word in ("report_finding", "finish", "handled_ticks", "Try it twice", *store.SEVERITIES):
        assert word in MASTER, word


def test_every_agent_must_have_its_work_tested() -> None:
    rule = APP[APP.index("'[PLAYTEST RULE]'"):]
    rule = rule[:rule.index("].join")]
    assert "must be tested" in rule
    for name in re.findall(r'(?:tool|call) "(\w+)"', rule):
        assert f"def {name}(" in TOOLSET, name
    assert "slopydev_playtest_toolset.PlaytestCritic" in rule and "class PlaytestCritic(" in TOOLSET


def js_function(name: str) -> str:
    found = re.search(rf"^  (?:async )?function {name}\(.*?^  }}$", APP, re.M | re.S)
    assert found, name
    return found.group(0)


def run_js(code: str) -> Any:
    done = subprocess.run(["node", "-"], input=code.encode(), capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr.decode()
    return json.loads(done.stdout)


def test_untested_work_makes_the_critic_the_recommended_step() -> None:
    code = ("const UNTESTED_TURNS_ALLOWED = 3; const PLAYTEST_PROMPT = 'test it';" + js_function("addPlaytestStep")
            + "const d = { next_steps: [{ title: 'More', recommended: true }] };"
            "process.stdout.write(JSON.stringify([addPlaytestStep(d, 2), addPlaytestStep(d, 3), addPlaytestStep(null, 4)]));")
    early, due, empty = run_js(code)
    assert early["next_steps"][0]["title"] == "More"
    assert [s["recommended"] for s in due["next_steps"]] == [True, False] and due["next_steps"][0]["prompt"] == "test it"
    assert len(empty["next_steps"]) == 1


def test_the_panel_reads_a_wrapped_report_and_escapes_it() -> None:
    report = {"run_id": "1", "verdict": "fail", "folder": "x", "findings": [{"severity": "major", "title": "<img onerror=x>", "screenshots": [1]}]}
    wrapped = json.dumps({"returnValue": json.dumps(report)})
    code = ("const escapeHtml = s => String(s).replace(/</g, '&lt;');" + js_function("readPlaytestReport") + js_function("playtestReportHtml")
            + f"const r = readPlaytestReport({json.dumps(wrapped)});"
            "process.stdout.write(JSON.stringify([r.verdict, playtestReportHtml(r), readPlaytestReport('verdict findings')]));")
    verdict, page, nothing = run_js(code)
    assert verdict == "fail" and "<img onerror" not in page and nothing is None


@pytest.mark.parametrize("name", ["slopydev_playtest_probe.py", "slopydev_playtest_toolset.py", "slopydev_playtest_watch.py"])
def test_the_unreal_side_is_valid_python(name: str) -> None:
    ast.parse((CONTENT / "Python" / name).read_text(encoding="utf-8"))


def test_the_editor_starts_the_critic() -> None:
    assert "slopydev_playtest_toolset.install()" in (CONTENT / "Python/init_unreal.py").read_text(encoding="utf-8")


def test_the_spam_test_presses_again_and_keeps_every_frame(game: server.Playtest, run: store.Run) -> None:
    result = call(game, "watch", keys=["LeftMouseButton"], repeat=8, gap_seconds=0.05, why="spam")
    facts = json.loads(result["content"][0]["text"])
    assert game.unreal.calls.count("ApplyInput") == 8 and facts["presses_sent"] == 8
    assert "watch_start(['LeftMouseButton'])" in game.unreal.calls and "watch_stop()" in game.unreal.calls
    assert facts["frames"] and run.shot_path(facts["frames"][0])


def test_a_promise_kept_in_a_lazy_way_does_not_pass_and_is_checked_again_next_time(game: server.Playtest, run: store.Run) -> None:
    run_file = run.folder / "request.json"
    store.write_json(run_file, {**run.request, "checklist": ["Dodge rolls", "Guards fall when they die"]})
    assert "Guards fall" in call(game, "finish", **SUMMARY)["content"][0]["text"]
    checks = [{"item": "dodge  rolls.", "status": "lazy", "why": "slides, no roll"}, {"item": "Guards fall when they die", "status": "works", "why": "seen"}]
    call(game, "finish", **{**SUMMARY, "checklist": checks})
    assert store.read_json(run.folder / "report.json", {})["verdict"] == "needs_work"
    assert "works, but lazy" in (run.folder / "report.md").read_text(encoding="utf-8")
    assert len(store.read_json(run.folder.parent / "checklist.json", [])) == 2


def test_a_dropped_promise_leaves_the_list(game: server.Playtest, run: store.Run) -> None:
    store.write_json(run.folder.parent / "checklist.json", ["Dodge rolls", "Has a boat"])
    checks = [*SUMMARY["checklist"], {"item": "Has a boat", "status": "dropped", "why": "the user said no boat"}]
    call(game, "finish", **{**SUMMARY, "checklist": checks})
    assert store.read_json(run.folder.parent / "checklist.json", []) == ["Dodge rolls"]
    assert store.read_json(run.folder / "report.json", {})["verdict"] == "pass"


def test_the_critic_reads_what_the_user_asked_for(tmp_path: pathlib.Path, run: store.Run) -> None:
    chats = tmp_path / "Saved/InfHeartUnreal/Sessions"
    chats.mkdir(parents=True)
    said = [{"role": "user", "text": "he doesnt roll"}, {"role": "assistant", "text": "secret plan"}]
    (chats / "a.json").write_text(json.dumps({"transcriptJson": json.dumps(said)}), encoding="utf-8")
    words = runner.brief(run, tmp_path, 5)
    assert "he doesnt roll" in words and "secret plan" not in words


@pytest.fixture
def watch(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setitem(sys.modules, "unreal", mock.MagicMock())
    monkeypatch.syspath_prepend(str(CONTENT / "Python"))
    source = (CONTENT / "Python/slopydev_playtest_watch.py").read_text(encoding="utf-8")
    space: Dict[str, Any] = {"__name__": "watch"}
    exec(compile(source, "watch", "exec"), space)  # noqa: S102 - our own file, with a stand-in for Unreal
    return types.SimpleNamespace(**space)


def film(watch: Any, frames: int, clip: Any, limb: Any, travel: float) -> List[Any]:
    """60 frames a second; clip(i) is (name, position), limb(i) is how far a hand has moved."""
    return [watch.Sample(i / 60, *clip(i), ((0.0, 0.0, 0.0), (limb(i), 0.0, 0.0)), (travel * i, 0.0, 0.0), ()) for i in range(frames)]


def test_a_dodge_without_a_roll_is_measured_as_a_slide(watch: Any) -> None:
    slide = watch.motion(film(watch, 60, lambda i: ("", 0.0), lambda i: 0.0, 8.0))
    roll = watch.motion(film(watch, 60, lambda i: ("RM_Roll", i / 60), lambda i: 40.0 * math.sin(i / 6), 8.0))
    assert slide["slides_without_limbs_moving_s"] > 0.8 and roll["slides_without_limbs_moving_s"] == 0
    assert roll["body_motion_cm_per_s"]["average"] > 50


def test_an_attack_that_can_be_spammed_shows_restarts_without_recovery(watch: Any) -> None:
    spam = watch.starts(film(watch, 60, lambda i: ("Slash", (i % 10) / 60), lambda i: float(i), 0.0))
    answers = watch.key_answers([i / 6 for i in range(6)], spam)
    assert answers["action_animations_started"] == 6 and answers["cut_off_by_the_next"] == 5
    assert answers["shortest_time_between_starts_s"] < 0.2
    paced = watch.starts(film(watch, 60, lambda i: ("Slash", i / 60) if i < 40 else ("", 0.0), lambda i: float(i), 0.0))
    assert len(paced) == 1 and not paced[0]["cut_off_by_next"]


def test_a_pose_that_jumps_is_noticed(watch: Any) -> None:
    jump = watch.motion(film(watch, 30, lambda i: ("", 0.0), lambda i: 80.0 if i >= 15 else 0.0, 0.0))
    assert jump["pose_jumps_at"] == [0.25]


def test_the_critic_can_look_up_the_cause_but_not_outside_the_project(tmp_path: pathlib.Path) -> None:
    (tmp_path / "Source").mkdir()
    (tmp_path / "Saved").mkdir()
    (tmp_path / "Source/Hero.cpp").write_text("void Dodge()\n{ PlayAnim(DodgeAnim); }\n")
    (tmp_path / "Source/RM_Dodge.uasset").write_bytes(b"x")
    (tmp_path / "Saved/old.cpp").write_text("Dodge")
    assert server.search_files(tmp_path, "dodge") == [
        "Source/RM_Dodge.uasset", "Source/Hero.cpp:1: void Dodge()", "Source/Hero.cpp:2: { PlayAnim(DodgeAnim); }"]


def test_extra_arms_are_not_taken_for_the_body(watch: Any) -> None:
    arms = mock.Mock(**{"get_num_bones.return_value": 198, "get_anim_instance.return_value": None})
    body = mock.Mock(**{"get_num_bones.return_value": 198})
    assert watch.body_of([arms, body]) is body and watch.body_of([]) is None


def view(enemies: int = 0, distance: float = 1.0, **more: Any) -> Dict[str, Any]:
    return {"paused": False, "has_player": True, "cursor": False, "enemies": enemies, "name": "Raider", "distance_m": distance, **more}


@pytest.fixture
def fighter(run: store.Run, tmp_path: pathlib.Path) -> server.Playtest:
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    def clock() -> float:
        now[0] += 0.05
        return now[0]

    return server.Playtest(FakeUnreal(), run, server.LogTail(tmp_path), time.time() + 600, sleep=sleep, clock=clock)


def told(reply: Dict[str, Any]) -> Dict[str, Any]:
    return json.loads(reply["content"][0]["text"])


def test_a_whole_wave_is_fought_in_one_step(fighter: server.Playtest, run: store.Run) -> None:
    fighter.unreal.views = [view(3, 6.0), view(3), view(2), view(2), view(1), view(0)]
    done = told(call(fighter, "fight", attack_keys=["LeftMouseButton"], seconds=40, wait_for_more_seconds=3, why="wave one"))
    assert done["ended"] == "no enemies left" and done["blows"] == 4
    assert [e["enemies"] for e in done["enemies_over_time"]] == [3, 2, 1, 0]
    assert fighter.unreal.calls.index("resume()") < len(fighter.unreal.calls) - fighter.unreal.calls[::-1].index("freeze()")


def test_the_fight_goes_on_with_the_next_wave(fighter: server.Playtest) -> None:
    fighter.unreal.views = [view(1), *[view(0)] * 10, view(5), view(0)]
    done = told(call(fighter, "fight", attack_keys=["J", "K"], seconds=40, why="to the next wave"))
    assert [e["enemies"] for e in done["enemies_over_time"]] == [1, 0, 5, 0] and done["blows"] == 2


@pytest.mark.parametrize("last, ending", [
    (view(cursor=True), "a menu or another screen came up"), (view(paused=True), "a menu or another screen came up"),
    (view(has_player=False), "the player is gone"), (view(2), "time over"),
])
def test_the_fight_stops_when_the_game_wants_something_else(fighter: server.Playtest, last: Dict[str, Any], ending: str) -> None:
    fighter.unreal.views = [view(1), last]
    assert told(call(fighter, "fight", attack_keys=["J"], seconds=20, why="to the end"))["ended"] == ending


def test_a_fight_that_is_too_long_is_refused_with_the_limits(fighter: server.Playtest) -> None:
    fighter.unreal.views = [view(1)]
    assert "45" in json.dumps(call(fighter, "fight", attack_keys=["J"], seconds=300, why="all of it"))


def test_an_update_of_slopydev_counts_from_the_next_start_of_the_game(run: store.Run, tmp_path: pathlib.Path) -> None:
    scripts: List[str] = []
    unreal = FakeUnreal()
    seen = unreal.call
    unreal.call = lambda s, t, a: scripts.append((a.get("script") or {}).get("content", "")) or seen(s, t, a)  # type: ignore[method-assign]
    call(server.Playtest(unreal, run, server.LogTail(tmp_path), time.time() + 600, sleep=lambda _: None), "start_game")
    assert "importlib.reload(probe)" in next(s for s in scripts if "prepare()" in s)


def test_the_critic_is_told_how_to_reach_the_end_in_time() -> None:
    assert "`fight`" in MASTER and "half of your time" in MASTER and "own pause menu" in MASTER
