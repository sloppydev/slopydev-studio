"""The standard test: the exam is fixed, scored only on its own checks, and never held on old code."""

from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import sys
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "benchmark"))
import run as benchmark  # noqa: E402

BOOK = json.loads((benchmark.HERE / "games.json").read_text(encoding="utf-8"))


def answers(**statuses: str) -> dict:
    return {"summary": {"checklist": [{"item": k, "status": v} for k, v in statuses.items()]}, "findings": []}


@pytest.mark.parametrize("game", BOOK["games"])
def test_each_game_has_ten_different_checks(game: str) -> None:
    assert len(set(BOOK["games"][game]["exam"])) == 10 and BOOK["games"][game]["wish"]


def test_works_counts_full_lazy_half_and_the_rest_nothing() -> None:
    result = benchmark.score_exam(["a", "b", "c", "d"], answers(a="works", b="lazy", c="broken", extra="works"))
    assert (result["score"], result["untested"], result["checks"]["d"]) == (37, 1, "not_tested")


def test_an_exam_that_was_not_held_has_no_score() -> None:
    assert benchmark.score_exam(["a"], {})["score"] is None


def test_a_new_project_is_empty_and_has_a_name_unreal_accepts(tmp_path: pathlib.Path) -> None:
    uproject = benchmark.make_project(tmp_path, "brawler")
    assert uproject.stem.isalnum() and not list((uproject.parent / "Content").iterdir())
    assert json.loads(uproject.read_text(encoding="utf-8"))["EngineAssociation"] == "5.9"


def test_an_installed_plugin_that_differs_is_noticed(tmp_path: pathlib.Path) -> None:
    assert "Content/Bridge/slopydev_producer.py" in benchmark.outdated_files(tmp_path)
    assert benchmark.outdated_files(benchmark.PLUGIN) == []


def test_the_table_shows_a_missing_exam_as_missing() -> None:
    line = {"game": "horror", "date": "2026-12-23T23:00:00", "version": "abc", "exam": None, "critic_score": 5.0, "done": 1, "tasks": 3,
            "hours": 6.1, "usage": {}, "builder": "claude"}
    assert " - " in benchmark.show([line]) and benchmark.show([]) == "No results yet."


@pytest.mark.parametrize("path, is_seen", [(r"X:\\repo\\benchmark\\games.json", True), ("/x/repo/benchmark/run.py", True),
                                           (r"C:\\Documents\\SlopyBenchmark\\brawler\\Source\\Hero.cpp", False)])
def test_a_builder_that_opens_the_exam_is_noticed(tmp_path: pathlib.Path, path: str, is_seen: bool) -> None:
    log = tmp_path / "log.jsonl"
    log.write_text(json.dumps({"what": "builder", "b_rawInput": {"file_path": path}}) + "\n", encoding="utf-8")
    assert benchmark.has_opened_exam(log) is is_seen


def test_the_exam_asks_only_its_own_questions(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = {}
    monkeypatch.setattr(benchmark.producer_tools.Producer, "play_until_reported", lambda self, *args, **more: asked.update(more) or {"ok": 1})
    monkeypatch.setattr(benchmark.editor_tools.Editor, "close", lambda self: None)
    (tmp_path / "state.json").write_text(json.dumps({"deadline": 0, "tasks": []}), encoding="utf-8")
    assert benchmark.hold_exam(tmp_path, tmp_path / "Game.uproject", tmp_path, ["Q1"], 25) == {"ok": 1} and asked == {"only_these": True}


def test_results_of_the_old_exam_are_marked() -> None:
    line = {"game": "brawler", "date": "2026-12-24T23:55:51", "version": "abc", "exam": 80, "critic_score": 8.5, "done": 1, "tasks": 4,
            "hours": 7.35, "usage": {}, "builder": "claude"}
    table = benchmark.show([line, {**line, "exam": 90, "exam_rules": benchmark.EXAM_RULES}])
    assert "80*" in table and "90*" not in table and "* " in table.splitlines()[-1]


def broken_off(project: pathlib.Path, **changes: object) -> pathlib.Path:
    folder = project / benchmark.RUNS / "20261225-085757"
    folder.mkdir(parents=True)
    (project / "Game.uproject").write_text("{}", encoding="utf-8")
    ended = 1_800_000_000
    state = {"state": "failed", "deadline": ended + 7200, "tasks": [{"id": "a"}], "started": "2026-12-25T08:57:57",
             "updated": datetime.datetime.fromtimestamp(ended).isoformat(), **changes}
    (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")
    return folder / "state.json"


def test_a_run_that_broke_off_goes_on_with_the_hours_it_had_left(tmp_path: pathlib.Path) -> None:
    file = broken_off(tmp_path)
    assert benchmark.resume(tmp_path) == (tmp_path / "Game.uproject", file.parent)
    state = json.loads(file.read_text(encoding="utf-8"))
    assert state["deadline"] == pytest.approx(time.time() + 7200, abs=5) and state["breaks"] == 1 and state["tasks"] == [{"id": "a"}]


def test_a_finished_run_cannot_go_on(tmp_path: pathlib.Path) -> None:
    broken_off(tmp_path, state="done")
    with pytest.raises(benchmark.CannotRun):
        benchmark.resume(tmp_path)


def test_a_run_that_broke_off_gets_no_exam_and_no_result(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    broken_off(tmp_path)
    monkeypatch.setattr(benchmark, "find_engine", lambda: tmp_path)
    monkeypatch.setattr(benchmark, "check_ready", lambda _: None)
    monkeypatch.setattr(benchmark.subprocess, "run", lambda *_, **__: None)
    monkeypatch.setattr(benchmark, "RESULTS", tmp_path / "results.jsonl")
    args = argparse.Namespace(resume=tmp_path, is_trial=False)
    with pytest.raises(benchmark.CannotRun, match="--resume"):
        benchmark.run_game("brawler", args, BOOK)
    assert not (tmp_path / "results.jsonl").exists()
