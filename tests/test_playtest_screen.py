"""The Critic uses menus with the mouse, always sees its pictures, and is told what matters now."""

from __future__ import annotations

import json
import pathlib
import sys
import time
from typing import Any, Dict, List

import pytest

sys.path[:0] = [str(pathlib.Path(__file__).resolve().parent), str(pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/Bridge")]
import slopydev_playtest_runner as runner  # noqa: E402
import slopydev_playtest_screen as screen  # noqa: E402
import slopydev_playtest_server as server  # noqa: E402
import slopydev_playtest_store as store  # noqa: E402
from test_playtest_critic import SUMMARY, FakeUnreal, call  # noqa: E402

TREE = r'''window "Game - Unreal Editor" [active] [pos=0,0 size=2560,1392] [ref=w_1]
  button "START" [pos=5,5 size=60,20] [ref=b_1]
  viewport [focused] [pos=4,134 size=1523,1222] [ref=vp_1]
    text "THE LAST" [pos=128,382 size=341,63] [ref=x_10]
    button "START" [pos=128,723 size=382,70] [ref=b_23]
      image [pos=133,725 size=7,66] [ref=i_32]
      text "START" [pos=165,739 size=317,39] [ref=x_13]
    button "QUIT" [pos=128,886 size=382,70] [ref=b_25]
      text "QUIT" [pos=165,902 size=317,39] [ref=x_15]
    text "Test starts\n5 wave \"two\"" [pos=583,1261 size=898,66] [ref=x_17]
    text "hidden" [pos=0,0 size=0,0] [ref=x_18]
  button "Content Drawer" [pos=3,1362 size=126,28] [ref=b_40]
window "Panel" [pos=1280,0 size=1280,1392] [ref=w_2]
  viewport [pos=1283,41 size=1274,1312] [ref=vp_3]'''


WINDOWS = [{"title": "Game - Unreal Editor", "ref": "w_1", "width": 2560, "height": 1392}, {"title": "Content Browser", "ref": "w_3", "width": 1012, "height": 612}]
REFUSAL = "(394.3, 406.9) belongs to SImage in window 'Content Browser', not to SButton"


class MenuUnreal(FakeUnreal):
    is_reached = True
    is_covered = False  # by another window of the editor
    sizes = ()  # what that window was resized to

    def __init__(self) -> None:
        super().__init__()
        self.is_playing = True

    def call(self, toolset: str, tool: str, arguments: Dict[str, Any]) -> List[Dict[str, Any]]:
        if tool == "Windows" and arguments["action"] == "resize":
            self.sizes = (*self.sizes, (arguments["ref"], arguments["width"], arguments["height"]))
            self.is_covered = arguments["width"] > 500
        if tool == "Click":
            self.calls.append(f"Click {arguments['ref']}")
            self.is_playing = self.is_playing and arguments["ref"] != "b_25"
        value = {"Snapshot": TREE, "Windows": json.dumps(WINDOWS), "Click": self.is_reached and not self.is_covered, "LastRefusal": json.dumps({"reason": REFUSAL if self.is_covered else "a panel covers it"})}.get(tool)
        return [{"type": "text", "text": json.dumps({"returnValue": value})}] if value is not None else super().call(toolset, tool, arguments)


@pytest.fixture
def run(tmp_path: pathlib.Path) -> store.Run:
    return store.Run.create(store.playtests_dir(str(tmp_path)), {"what_changed": "a menu", "minutes": 5})


@pytest.fixture
def game(run: store.Run, tmp_path: pathlib.Path) -> server.Playtest:
    return server.Playtest(MenuUnreal(), run, server.LogTail(tmp_path), time.time() + 600, sleep=lambda _: None)


def facts_of(result: Dict[str, Any]) -> Dict[str, Any]:
    return json.loads(result["content"][0]["text"])


def test_only_the_games_own_screen_is_read() -> None:
    seen = screen.game_screen(TREE)
    assert [(w.kind, w.text) for w in seen if w.kind == "button"] == [("button", "START"), ("button", "QUIT")]
    assert 'Test starts\n5 wave "two"' in [w.text for w in seen] and "hidden" not in [w.text for w in seen]


def test_a_menu_button_is_clicked_with_the_mouse(game: server.Playtest) -> None:
    result = call(game, "click", text="start")
    assert "Click b_23" in game.unreal.calls and facts_of(result)["clicked"] is True
    assert result["content"][-1]["type"] == "image"


def test_a_button_the_mouse_cannot_reach_is_reported_with_the_reason(game: server.Playtest) -> None:
    game.unreal.is_reached = False
    facts = facts_of(call(game, "click", text="START"))
    assert facts["clicked"] is False and "covers" in facts["reason"]


def test_an_editor_window_in_front_of_the_game_is_no_fault_of_the_game(game: server.Playtest) -> None:
    game.unreal.is_covered = True
    assert facts_of(call(game, "click", text="START"))["clicked"] is True
    assert game.unreal.sizes[-1] == ("w_3", 1012, 612), "the window gets its size back"


def test_a_button_that_is_not_there_is_answered_with_what_is(game: server.Playtest) -> None:
    result = call(game, "click", text="Options")
    assert result["isError"] and "QUIT" in result["content"][0]["text"]


def test_quit_ends_the_game_and_that_is_no_error(game: server.Playtest) -> None:
    result = call(game, "click", text="QUIT")
    assert "isError" not in result and facts_of(result)["game_ended"] is True


def test_the_text_on_the_screen_can_be_read_without_a_picture(game: server.Playtest) -> None:
    facts = facts_of(call(game, "read_screen"))
    assert facts["buttons"] == ["START", "QUIT"] and "THE LAST" in facts["texts"]


def picture(run: store.Run, status: str) -> None:
    path = r"D:\agent\steps\13\media_0.png"
    runner.watch_pictures(run)({"title": f"File {path}", "kind": "read", "status": status, "rawInput": {"Path": path}})


def test_a_picture_that_did_not_open_is_offered_from_the_project(game: server.Playtest, run: store.Run) -> None:
    assert "picture_did_not_open" not in facts_of(call(game, "look"))
    picture(run, "failed")
    facts = facts_of(call(game, "look"))
    assert str(run.shot_path(2)) in facts["picture_did_not_open"]
    picture(run, "completed")
    assert "picture_did_not_open" not in facts_of(call(game, "look"))


def test_a_critic_that_saw_nothing_cannot_judge(game: server.Playtest, run: store.Run) -> None:
    call(game, "look")
    picture(run, "failed")
    for _ in range(server.PICTURE_REMINDERS):
        assert "picture" in call(game, "finish", **SUMMARY)["content"][0]["text"]
    call(game, "finish", **SUMMARY)
    assert store.read_json(run.folder / "report.json", {})["is_blind"] is True


def test_a_critic_that_saw_its_pictures_is_not_held_up(game: server.Playtest, run: store.Run) -> None:
    call(game, "look")
    picture(run, "failed")
    picture(run, "completed")
    call(game, "finish", **SUMMARY)
    assert store.read_json(run.folder / "report.json", {})["is_blind"] is False


def test_near_the_end_the_critic_is_told_to_write_its_report(game: server.Playtest) -> None:
    assert "time_is_short" not in facts_of(call(game, "look"))
    game.deadline = time.time() + 60
    assert "finish" in facts_of(call(game, "look"))["time_is_short"]


def test_after_the_time_is_up_only_the_report_is_left(game: server.Playtest, run: store.Run) -> None:
    game.deadline = time.time() - 1
    refused = call(game, "play", moves=[{"keys": ["W"], "seconds": 1}])
    assert refused["isError"] and "finish" in refused["content"][0]["text"]
    assert "isError" not in call(game, "finish", **SUMMARY) and store.read_json(run.folder / "report.json", {})["verdict"]


def test_whoever_waits_gives_the_critic_time_for_its_report() -> None:
    import slopydev_producer as producer
    assert runner.GRACE_S >= 400 and producer.TEST_GRACE_S > runner.GRACE_S + runner.START_TIMEOUT_S


def test_the_new_promises_come_before_the_old_ones(run: store.Run, tmp_path: pathlib.Path) -> None:
    store.write_json(run.folder / "request.json", {**run.request, "checklist": ["Old promise", "New promise"], "first": ["New promise"]})
    words = runner.brief(run, tmp_path, 12)
    assert words.index("- New promise") < words.index("## Must still work") < words.index("- Old promise")
    assert words.count("- New promise") == 1


def test_an_exam_has_only_its_own_questions(run: store.Run, tmp_path: pathlib.Path) -> None:
    earlier = run.folder.parent / "20200101-000000"
    earlier.mkdir()
    (earlier / "report.md").write_text("the old report")
    store.write_json(run.folder / "request.json", {**run.request, "checklist": ["Q1"], "first": ["Q1"], "only_these": True, "previous_run": earlier.name})
    words = runner.brief(run, tmp_path, 25)
    assert "- Q1" in words and "the old report" not in words and "Must still work" not in words and "add none" in words
    run.finish({**SUMMARY, "checklist": [{"item": "Q1", "status": "works", "why": "seen"}]})
    assert store.read_json(run.folder.parent / "checklist.json", None) is None


def test_menus_that_a_game_makes_itself_are_read_too() -> None:
    """Copied from Unreal 5.9: it adds the widget's own name to everything that the game made."""
    tree = "\n".join([
        'window "Bench - Unreal Editor" [pos=0,0 size=2560,1392] [ref=w_1]',
        '  viewport [focused] [pos=4,134 size=1523,1222] [ref=vp_1]',
        '    text "THE\\nLAST BELL" [pos=99,470 size=607,262] [umg=TextBlock_3(TextBlock)] [ref=x_11]',
        '    button "BEGIN" [pos=99,872 size=487,66] [umg=SiegeButton_0(SiegeButton)] [ref=b_23]',
        '      text "BEGIN" [pos=133,886 size=96,38] [umg=TextBlock_0(TextBlock)] [ref=x_13]',
    ])
    seen = screen.game_screen(tree)
    assert [w.text for w in seen] == ["THE\nLAST BELL", "BEGIN", "BEGIN"]
    assert screen.find(seen, "begin").ref == "b_23"
