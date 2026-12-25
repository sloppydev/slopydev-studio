"""The Producer: only confirmed work counts, bad work is undone, and it always ends with an explanation."""

from __future__ import annotations

import json
import pathlib
import sys
import time
from typing import Any, Callable, Dict, List

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "Plugins" / "InfHeartUnreal" / "Content" / "Bridge"))
import slopydev_acp_client as acp  # noqa: E402
import slopydev_playtest_store as store  # noqa: E402
import slopydev_producer as producer  # noqa: E402
import slopydev_producer_rules as rules  # noqa: E402
import slopydev_snapshots as snapshots  # noqa: E402

DODGE, BLOCK = "The dodge plays a full roll", "The hero blocks with the shield"
PLAN = {"title": "Mars", "pitch": "Swords.", "direction": {"genres": ["action"], "feelings": ["power"], "references": []},
        "tasks": [{"id": "dodge", "title": "Dodge", "why": "Fair fights", "done_when": [DODGE]}]}


def report(statuses: Dict[str, str], score: float = 6, findings: List[dict] = (), verdict: str = "needs_work") -> dict:
    checks = [{"item": k, "status": v, "why": "seen"} for k, v in statuses.items()]
    return {"run_id": "r", "verdict": verdict, "findings": list(findings), "folder": "f", "summary": {"scores": {"combat": score}, "checklist": checks}}


class FakeEditor:
    url = "http://127.0.0.1:1/mcp"
    is_stopped: Callable[[], bool]
    is_code_new = False
    is_up = True

    def __init__(self) -> None:
        self.calls: List[str] = []
        self.graphics_lost: List[bool] = []

    def ensure_up(self) -> str:
        return ""

    def save(self) -> List[str]:
        return []

    def has_unbuilt_code(self) -> bool:
        return self.is_code_new

    def is_open(self) -> bool:
        return self.is_up

    def close(self) -> None:
        self.calls.append("close")

    def start(self) -> str:
        self.calls.append("start")
        return ""

    def end_lost_graphics(self) -> bool:
        return self.graphics_lost.pop(0) if self.graphics_lost else False

    def command_line(self) -> str:
        return "UnrealEditor.exe game.uproject"


class Rehearsal(producer.Producer):
    """The real loop, with a scripted builder and Critic."""

    reports: List[dict]
    words: List[str]

    def turn(self, words: str, session: str = "") -> str:
        self.words.append(words)
        if "You are the lead designer" in words:
            (self.project / ".infheart").mkdir(exist_ok=True)
            (self.project / ".infheart/plan.json").write_text(json.dumps(PLAN))
        else:
            (self.project / "Hero.uasset").write_text(f"turn {len(self.words)}")
        return "s1"

    def test(self, what_changed: str, should_do: List[str], focus: str, minutes: int, only_these: bool = False) -> dict:
        self.told, self.asked = what_changed, [*getattr(self, "asked", []), {"should_do": should_do, "focus": focus, "minutes": minutes}]
        return self.reports.pop(0)

    def pause(self, seconds: float) -> None:
        self.check_limits()


@pytest.fixture
def make(tmp_path: pathlib.Path) -> Callable[..., Rehearsal]:
    def build(reports: List[dict], **state: Any) -> Rehearsal:
        project = tmp_path / "game"
        project.mkdir(exist_ok=True)
        (project / "Hero.uasset").write_text("original")
        folder = tmp_path / "run"
        folder.mkdir(exist_ok=True)
        store.write_json(folder / "state.json", {"wish": "a mars game", "builder": "claude", "model": "", "effort": "", "tasks": [], "best": {},
                                                 "scores": [], "deadline": time.time() + 3600, **state})
        made = Rehearsal(folder, FakeEditor(), snapshots.Snapshots(project))
        made.reports, made.words = reports, []
        return made
    return build


def test_a_confirmed_task_is_saved_as_a_version(make: Callable[..., Rehearsal]) -> None:
    job = make([report({DODGE: "works"}), report({DODGE: "works"}, 8, verdict="pass")])
    job.run()
    job.report("done")
    assert job.state["tasks"][0]["state"] == "done"
    assert job.state["best"]["snapshot"] in job.saved.names()
    assert "**Done**: Dodge" in (job.folder / "report.md").read_text()


def test_lazy_work_is_sent_back_with_the_reason(make: Callable[..., Rehearsal]) -> None:
    job = make([report({DODGE: "lazy"}), report({DODGE: "works"}), report({}, 8, verdict="pass")])
    job.run()
    assert job.state["tasks"][0]["attempts"] == 2
    assert f"{DODGE}: lazy" in job.words[2]


def test_work_that_makes_the_game_worse_twice_is_undone(make: Callable[..., Rehearsal]) -> None:
    bad = report({DODGE: "broken", BLOCK: "broken"}, 3)
    job = make([bad, bad, report({DODGE: "works", BLOCK: "works"}), report({}, 8, verdict="pass")])
    job.saved.take("first")
    job.keep(first_version="x", tasks=rules.new_tasks(PLAN), best={"score": 6, "works": [BLOCK.lower()], "blockers": 0, "snapshot": job.saved.names()[0]})
    seen: List[str] = []
    job.editor.start = lambda: seen.append((job.project / "Hero.uasset").read_text())
    job.run()
    assert seen == ["original"] and "close" in job.editor.calls
    assert "Take another way" in job.words[-1] and job.state["tasks"][0]["state"] == "done"


def test_one_hopeless_task_does_not_stop_the_job(make: Callable[..., Rehearsal]) -> None:
    job = make([report({DODGE: "missing"})] * 3 + [report({}, 5, verdict="pass")])
    job.run()
    assert job.state["tasks"][0]["state"] == "open" and job.state["verdict"] == "pass"


def test_polish_ends_when_it_no_longer_helps(make: Callable[..., Rehearsal]) -> None:
    flaw = [{"severity": "major", "title": "Dead stand", "recommended_fix": "ragdoll"}]
    fixed = report({"This no longer happens: Dead stand": "works"}, 6)
    job = make([report({DODGE: "works"}), report({}, 6, flaw), fixed, report({}, 6.1, flaw)])
    job.run()
    assert [t["id"] for t in job.state["tasks"]] == ["dodge", "polish-1-1"]
    assert job.reports == []


def test_the_end_of_the_time_stops_the_work(make: Callable[..., Rehearsal]) -> None:
    job = make([], deadline=time.time() - 1, first_version="x", tasks=rules.new_tasks(PLAN))
    with pytest.raises(producer.Stop, match="time is up"):
        job.run()


def test_a_run_goes_on_where_it_stopped(make: Callable[..., Rehearsal]) -> None:
    job = make([report({DODGE: "works"}), report({}, 8, verdict="pass")], first_version="x", tasks=rules.new_tasks(PLAN))
    job.run()
    assert not any("lead designer" in w for w in job.words)


def test_a_silent_critic_never_counts_as_a_pass(make: Callable[..., Rehearsal]) -> None:
    job = make([{}] * 10)
    with pytest.raises(producer.Stop, match="nothing can be confirmed"):
        job.run()
    assert job.state["tasks"][0]["state"] == "todo"


def test_an_unusable_plan_changes_nothing(make: Callable[..., Rehearsal], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(PLAN, "tasks", [])
    job = make([])
    with pytest.raises(producer.Stop, match="No usable plan"):
        job.run()
    assert len(job.words) == producer.PLAN_TRIES


class ScriptedBuilder:
    """Gives each reply in turn. An exception is raised."""

    said = "done"

    def __init__(self, replies: List[Any]) -> None:
        self.replies, self.asked = replies, []

    def request(self, _method: str, params: dict, *_: Any) -> dict:
        self.asked.append(params["prompt"][0]["text"])
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return {"_meta": {"slopydev_usage": reply}}

    def flush_speech(self) -> None: ...
    def close(self) -> None: ...


def with_builder(job: Rehearsal, monkeypatch: pytest.MonkeyPatch, replies: List[Any]) -> ScriptedBuilder:
    builder = ScriptedBuilder(replies)

    def open_builder(session: str = "") -> str:
        job.agent = builder
        return "s"

    monkeypatch.setattr(job, "open_builder", open_builder)
    return builder


def test_a_turn_cut_off_by_the_limit_is_not_finished_work(make: Callable[..., Rehearsal], monkeypatch: pytest.MonkeyPatch) -> None:
    job, waits = make([]), []
    monkeypatch.setattr(job, "pause", waits.append)
    limit = {"cost_usd": 2.0, "problem": {"text": "You've hit your 5-hour limit", "is_limit": True, "resets_at": time.time() + 5000}}
    builder = with_builder(job, monkeypatch, [limit] * 5 + [{"cost_usd": 1.0, "problem": None}])
    assert producer.Producer.turn(job, "go") == "s"
    assert len(waits) == 5 and all(5000 < w <= 5000 + producer.LIMIT_MARGIN_S for w in waits)
    assert builder.asked == ["go"] + [producer.CUT_OFF + "go"] * 5
    assert job.state["usage"]["cost_usd"] == 11


def test_after_a_wait_the_builder_goes_on_only_in_its_own_project(make: Callable[..., Rehearsal], monkeypatch: pytest.MonkeyPatch) -> None:
    job = make([])
    monkeypatch.setattr(job, "pause", lambda _: None)
    limit = {"problem": {"text": "You've hit your 5-hour limit", "is_limit": True, "resets_at": time.time() + 5000}}
    builder = with_builder(job, monkeypatch, [limit, {"problem": None}])

    def another_project() -> str:
        raise producer.editor_tools.EditorError("Another project is open in Unreal")

    job.editor.ensure_up = another_project
    with pytest.raises(producer.editor_tools.EditorError):
        producer.Producer.turn(job, "go")
    assert builder.asked == ["go"]


def test_a_broken_builder_ends_the_job_instead_of_being_tested(make: Callable[..., Rehearsal], monkeypatch: pytest.MonkeyPatch) -> None:
    job = make([])
    with_builder(job, monkeypatch, [{"problem": {"text": "Please run /login", "is_limit": False, "resets_at": 0}}] * 4)
    with pytest.raises(producer.Stop, match="login"):
        producer.Producer.turn(job, "go")


@pytest.mark.parametrize("is_free, hours, moved", [(True, 2, True), (False, 2, False), (True, 90, False)])
def test_only_a_benchmark_gets_the_waiting_time_back(make: Callable[..., Rehearsal], is_free: bool, hours: int, moved: bool) -> None:
    job = make([], is_waiting_free=is_free)
    before = job.deadline
    job.wait_for_limit("the builder", time.time() + hours * 3600)
    assert (job.deadline > before) == moved and job.state["deadline"] == job.deadline


def test_a_turn_that_broke_off_counts_its_time(make: Callable[..., Rehearsal], monkeypatch: pytest.MonkeyPatch) -> None:
    job = make([])
    with_builder(job, monkeypatch, [acp.AgentError("lost"), {"cost_usd": 1.0}])
    producer.Producer.turn(job, "go")
    assert (job.state["usage"]["turns"], job.state["usage"]["turns_without_cost"]) == (2, 1)


def test_the_limit_of_the_critic_is_waited_out_too(make: Callable[..., Rehearsal], monkeypatch: pytest.MonkeyPatch) -> None:
    job, waits = make([{}] * 6 + [report({}, 8)]), []
    job.test_problem = "Google's agent: quota exceeded"
    monkeypatch.setattr(job, "wait_for_limit", lambda whose, _: waits.append(whose))
    assert job.play_until_reported("x", [], "", 5) and waits == ["the Critic"] * 6


def test_a_usage_limit_is_waited_out(make: Callable[..., Rehearsal], monkeypatch: pytest.MonkeyPatch) -> None:
    job, waits, tries = make([]), [], []

    class Builder:
        said = "done"

        def request(self, *_: Any) -> dict:
            tries.append(1)
            if len(tries) <= 6:
                raise acp.AgentError("You have hit your usage limit")
            return {}

        def flush_speech(self) -> None: ...
        def close(self) -> None: ...

    def open_builder(session: str = "") -> str:
        job.agent = Builder()
        return "s"

    monkeypatch.setattr(job, "open_builder", open_builder)
    monkeypatch.setattr(job, "pause", waits.append)
    assert producer.Producer.turn(job, "go") == "s"
    assert waits == [producer.LIMIT_WAIT_S] * 6


@pytest.mark.parametrize("change, problem", [
    ({"tasks": []}, "1 to"), ({"direction": {"genres": ["x"], "feelings": ["power"]}}, "genres from"),
    ({"tasks": [{"id": "A B", "title": "t", "done_when": ["long enough line"]}]}, "small letters"),
    ({"tasks": [{"id": "ab", "title": "t", "done_when": ["short"]}]}, "done_when"),
])
def test_bad_plans_are_explained(change: dict, problem: str) -> None:
    assert problem in rules.plan_problem({"title": "t", "tasks": PLAN["tasks"], "direction": {"genres": ["action"], "feelings": ["power"]}, **change})


def test_a_task_the_critic_did_not_answer_is_not_done() -> None:
    verdict = rules.judge({"done_when": [DODGE]}, report({}), {})
    assert not verdict.is_passed and verdict.untested == [DODGE] and verdict.reasons == []


def test_what_was_not_reached_is_tested_again_and_not_built_again(make: Callable[..., Rehearsal]) -> None:
    job = make([report({DODGE: "not_tested"}), report({DODGE: "works"}), report({}, 8, verdict="pass")])
    job.run()
    assert len([w for w in job.words if "lead designer" not in w]) == 1
    assert job.state["tasks"][0]["state"] == "done"


@pytest.mark.parametrize("lines, untested, enough", [(5, 1, True), (2, 1, False), (1, 1, False)])
def test_most_promises_must_be_confirmed(lines: int, untested: int, enough: bool) -> None:
    task = {"done_when": [f"promise {n}" for n in range(lines)]}
    assert rules.is_enough(task, rules.Judgement(False, False, [], task["done_when"][:untested])) is enough


def test_a_stop_in_the_middle_keeps_the_feedback_and_the_attempt(make: Callable[..., Rehearsal]) -> None:
    task = {**rules.new_tasks(PLAN)[0], "attempts": 1, "feedback": "The hips stay up", "session": "old"}
    job = make([report({DODGE: "works"}), report({}, 8, verdict="pass")], first_version="x", tasks=[task])
    job.run()
    assert "The hips stay up" in job.words[0]


def test_new_code_is_built_before_the_critic_plays(make: Callable[..., Rehearsal]) -> None:
    job = make([report({DODGE: "works"}), report({}, 8, verdict="pass")])
    job.editor.is_code_new = True
    job.run()
    assert job.editor.calls == ["close", "start"] and job.state["tasks"][0]["state"] == "done"


def test_code_that_does_not_build_goes_back_to_the_builder(make: Callable[..., Rehearsal]) -> None:
    job = make([report({DODGE: "works"}), report({}, 8, verdict="pass")])
    problems = ["The project's C++ does not build: C2065", ""]
    job.editor.is_code_new = True
    job.editor.start = lambda: problems.pop(0)
    job.run()
    assert "C2065" in job.words[2] and job.state["tasks"][0]["attempts"] == 2


def test_a_stop_during_the_test_goes_on_with_the_test(make: Callable[..., Rehearsal]) -> None:
    task = {**rules.new_tasks(PLAN)[0], "is_built": True}
    job = make([report({DODGE: "works"}), report({}, 8, verdict="pass")], first_version="x", tasks=[task])
    job.run()
    assert job.words == [] and job.state["tasks"][0]["state"] == "done"


def test_the_report_warns_about_work_that_was_not_confirmed(make: Callable[..., Rehearsal]) -> None:
    job = make([{}] * 10)
    with pytest.raises(producer.Stop):
        job.run()
    job.report("Stopped")
    assert "**Careful:**" in (job.folder / "report.md").read_text()


def test_the_user_can_go_back_to_a_named_version(make: Callable[..., Rehearsal]) -> None:
    job = make([])
    name = job.saved.take("good")
    (job.project / "Hero.uasset").write_text("changed")
    job.go_back(name)
    assert (job.project / "Hero.uasset").read_text() == "original" and job.editor.calls == ["close", "start"]


IDEA = {"title": "Sprint that feels fast", "area": "movement", "now": "1.2 times running speed.", "how": "Lean, 8 degrees wider view, dust.",
        "why": "Speed is the promise of low gravity.", "done_when": ["Sprinting is at least 1.5 times as fast as running"], "impact": 5, "effort": "small"}


def test_the_best_ideas_become_tasks_once() -> None:
    weak, large = {**IDEA, "title": "Weak", "impact": 2}, {**IDEA, "title": "Parry", "effort": "large"}
    made = rules.idea_tasks({"summary": {"ideas": [weak, large, IDEA]}}, 1, [], 5)
    assert [t["title"] for t in made] == ["Sprint that feels fast", "Parry"]
    assert rules.idea_tasks({"summary": {"ideas": [IDEA]}}, 2, made, 5) == []


def test_a_game_that_passed_is_still_lifted_by_an_idea(make: Callable[..., Rehearsal]) -> None:
    full = report({}, 7, verdict="pass")
    full["summary"]["ideas"] = [IDEA]
    job = make([report({DODGE: "works"}), full, report({IDEA["done_when"][0]: "works"}, 8), report({}, 8, verdict="pass")])
    job.run()
    assert [(t["id"], t["state"]) for t in job.state["tasks"]] == [("dodge", "done"), ("idea-1-1", "done")]


@pytest.mark.parametrize("change, problem", [({"area": "magic"}, "area from"), ({"done_when": []}, "done_when"), ({"impact": 9}, "impact")])
def test_unusable_ideas_are_explained(change: dict, problem: str) -> None:
    assert problem in store.ideas_problem([{**IDEA, **change}], False)


def test_ideas_are_needed_in_long_sessions_only() -> None:
    assert store.ideas_problem([], True) and not store.ideas_problem([], False) and not store.ideas_problem([IDEA], True)


def test_ideas_are_in_the_report(tmp_path: pathlib.Path) -> None:
    run = store.Run.create(tmp_path, {"checklist": []})
    run.finish({"verdict": "pass", "ideas": [IDEA]})
    assert "What would lift this game" in (run.folder / "report.md").read_text() and "8 degrees" in (run.folder / "report.html").read_text()


def test_a_refused_full_playthrough_is_tried_again(make: Callable[..., Rehearsal]) -> None:
    job = make([report({DODGE: "works"}), {}, report({}, 8, verdict="pass")])
    job.run()
    assert job.state["verdict"] == "pass"


def test_the_critic_is_told_whether_the_code_is_built(make: Callable[..., Rehearsal]) -> None:
    job = make([report({DODGE: "works"})] * 2)
    job.play_until_reported("Task.", [DODGE], "", 12)
    assert producer.BUILT in job.told
    job.editor.is_code_new = True
    job.play_until_reported("Task.", [DODGE], "", 12)
    assert producer.BUILT not in job.told


def test_going_back_works_while_unreal_is_closed(make: Callable[..., Rehearsal]) -> None:
    job = make([])
    name = job.saved.take("good")
    job.editor.is_up = False
    job.go_back(name)
    assert job.editor.calls == ["start"]


def test_when_the_time_ends_in_the_middle_the_game_is_at_the_good_version(make: Callable[..., Rehearsal]) -> None:
    job = make([])
    good = job.saved.take("good")
    (job.project / "Hero.uasset").write_text("half finished")
    job.keep(best={"snapshot": good}, has_unconfirmed_work=True,
             tasks=[{**task, "is_built": True, "session": "s1", "feedback": "old"} for task in rules.new_tasks(PLAN)])
    assert good in job.leave_a_good_version()
    assert (job.project / "Hero.uasset").read_text() == "original"
    task = job.state["tasks"][0]
    assert (task["is_built"], task["session"], task["feedback"]) == (False, "", "")


def test_confirmed_work_is_left_alone_when_the_time_ends(make: Callable[..., Rehearsal]) -> None:
    job = make([])
    job.keep(best={"snapshot": job.saved.take("good")}, has_unconfirmed_work=False)
    assert job.leave_a_good_version() == "" and job.editor.calls == []


def test_going_back_makes_later_tasks_open_again(make: Callable[..., Rehearsal]) -> None:
    job = make([])
    name = job.saved.take("good")
    early, late = ({**rules.new_tasks(PLAN)[0], "id": i, "state": "done", "version": v} for i, v in (("early", name), ("late", "99999999-000000")))
    job.keep(tasks=[early, late], best={"snapshot": "99999999-000000"})
    job.return_to(name)
    assert [t["state"] for t in job.state["tasks"]] == ["done", "todo"] and job.state["best"] == {}


def test_the_cost_of_each_turn_is_added_up(make: Callable[..., Rehearsal]) -> None:
    job = make([])
    for _ in range(2):
        job.count(30, {"_meta": {"slopydev_usage": {"cost_usd": 1.5, "output_tokens": 10}}})
    job.count(30, {})
    assert (job.state["usage"]["cost_usd"], job.state["usage"]["output_tokens"], job.state["usage"]["turns"], job.state["building_s"]) == (3.0, 20, 3, 90)


def test_a_better_game_is_kept_although_its_task_is_not_finished(make: Callable[..., Rehearsal]) -> None:
    job = make([report({DODGE: "lazy"}, 5), report({DODGE: "lazy"}, 8), report({DODGE: "lazy"}, 7.8)])
    job.keep(first_version=job.saved.take("first"), tasks=rules.new_tasks(PLAN))
    job.finish_tasks()
    assert job.state["tasks"][0]["state"] == "open" and job.state["scores"] == [5, 8]
    job.leave_a_good_version()
    assert (job.project / "Hero.uasset").read_text() == "turn 2"


@pytest.mark.parametrize("score, findings, before, is_better", [
    (8, [], {"score": 6, "works": [], "blockers": 0}, True), (6, [], {"score": 6, "works": [], "blockers": 0}, False),
    (8, [{"severity": "blocker"}], {"score": 6, "works": [], "blockers": 1}, False), (8, [], {"score": 6, "works": [DODGE.lower()], "blockers": 0}, False)])
def test_only_a_really_better_game_is_kept(score: float, findings: List[dict], before: dict, is_better: bool) -> None:
    seen = report({DODGE: "broken"}, score, findings)
    assert rules.is_step_up(rules.judge(PLAN["tasks"][0], seen, before), seen, before, PLAN["tasks"][0]) is is_better


@pytest.mark.parametrize("first,known,score,findings,is_better", [
    ("works", [], 7.3, [], True),  # a new promise works: a slightly lower score is only the Critic's mood
    ("works", ["blows feel heavy"], 7.3, [], False),  # it worked before, so nothing was gained
    ("lazy", [], 7.3, [], False),
    ("works", [], 6.9, [], False),
    ("works", [], 7.3, [{"title": "Crash", "severity": "blocker"}], False),
])
def test_a_new_part_that_works_is_kept_although_the_score_did_not_rise(first: str, known: List[str], score: float, findings: List[dict], is_better: bool) -> None:
    task = {"id": "temple", "title": "Temple", "done_when": ["Blows feel heavy", "The gate looks whole"]}
    before = {"score": 7.4, "works": known, "blockers": 0}
    seen = report({"Blows feel heavy": first, "The gate looks whole": "broken"}, score, findings)
    assert rules.is_step_up(rules.judge(task, seen, before), seen, before, task) is is_better


def test_what_was_confirmed_earlier_is_remembered_until_it_breaks(make: Callable[..., Rehearsal]) -> None:
    job = make([])
    job.keep(first_version=job.saved.take("first"), best={"score": 6, "works": [DODGE.lower(), "the gate opens", "the bell rings"], "blockers": 0})
    job.save_version("done", PLAN["tasks"][0], report({BLOCK: "works", DODGE: "not_tested", "The gate opens": "dropped"}))
    assert job.state["best"]["works"] == [BLOCK.lower(), DODGE.lower(), "the bell rings"]


def test_a_test_ends_at_once_when_the_graphics_card_failed(make: Callable[..., Rehearsal], tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job, run = make([]), store.Run.create(tmp_path / "tests", {"minutes": 12})
    run.set_status("playing")
    job.editor.critic = lambda tool, _: {"folder": str(run.folder)}
    job.editor.graphics_lost = [True]
    monkeypatch.setattr(producer, "WAIT_S", 0)
    assert producer.Producer.test(job, "x", [], "", 12) == {}
    assert run.status["state"] == "failed" and "graphics card" in job.test_problem


TWO = {**PLAN, "tasks": [{"id": "whole", "title": "Whole game", "why": "w", "done_when": [DODGE, BLOCK], "is_whole_game": True},
                         {"id": "look", "title": "Look", "why": "w", "done_when": ["The temple has torches"]}]}


def test_the_critic_plays_the_whole_game_in_one_go_as_soon_as_it_exists(make: Callable[..., Rehearsal]) -> None:
    whole, look = rules.new_tasks(TWO)
    assert rules.WHOLE_PROMISE in whole["done_when"] and rules.WHOLE_PROMISE not in look["done_when"]
    job = make([report({line: "works" for line in whole["done_when"]})], tasks=[whole], first_version="x")
    job.finish_tasks()
    assert job.asked[0]["minutes"] == producer.WHOLE_MINUTES and "in one go" in job.asked[0]["focus"]


def test_what_two_tests_confirmed_is_added_up(make: Callable[..., Rehearsal]) -> None:
    first = report({DODGE: "works", BLOCK: "not_tested"})
    first["summary"]["checklist"][1]["why"] = "the block works, the sound was not reached"
    job = make([first, report({BLOCK: "works"})], tasks=rules.new_tasks({**TWO, "tasks": [{**TWO["tasks"][0], "is_whole_game": False}]}), first_version="x")
    job.finish_tasks()
    assert job.state["tasks"][0]["state"] == "done" and len(job.words) == 1
    assert job.asked[1]["should_do"] == [BLOCK] and "the sound was not reached" in job.asked[1]["focus"]


def test_a_third_test_is_cheaper_than_building_again(make: Callable[..., Rehearsal]) -> None:
    unsure = report({DODGE: "not_tested", BLOCK: "not_tested"})
    job = make([unsure, unsure, report({DODGE: "works", BLOCK: "works"})],
               tasks=rules.new_tasks({**TWO, "tasks": [{**TWO["tasks"][0], "is_whole_game": False}]}), first_version="x")
    job.finish_tasks()
    assert job.state["tasks"][0]["state"] == "done" and len(job.words) == 1


def test_the_reasons_of_two_unfinished_tests_are_both_kept() -> None:
    first, second = report({DODGE: "not_tested"}), report({DODGE: "not_tested"})
    second["summary"]["checklist"][0]["why"] = "the roll was seen"
    why = rules.together(first, second)["summary"]["checklist"][0]["why"]
    assert "seen" in why and "the roll was seen" in why


GATE = {"severity": "major", "title": "The chief is stuck behind the gate", "actual": "50 s", "recommended_fix": "open it"}


def test_a_serious_fault_stays_on_the_list_when_its_task_is_given_up(make: Callable[..., Rehearsal]) -> None:
    job = make([report({DODGE: "broken"}, 6, [GATE])] * 3 + [report({"This no longer happens: The chief is stuck behind the gate": "works", DODGE: "works"})],
               tasks=rules.new_tasks(PLAN), first_version="x")
    job.keep(first_version=job.saved.take("first"))
    job.finish_tasks()
    assert [(t["id"], t["state"]) for t in job.state["tasks"]] == [("dodge", "open"), ("repair-dodge", "done")]
    assert "open it" in job.words[-1]


def test_a_repair_that_fails_is_not_repaired_for_ever() -> None:
    task = {**rules.new_tasks(PLAN)[0], "id": "repair-dodge"}
    assert rules.repair_task(task, report({DODGE: "broken"}, 6, [GATE])) == {}


def test_work_that_was_only_not_confirmed_needs_no_repair() -> None:
    assert rules.repair_task(rules.new_tasks(PLAN)[0], report({DODGE: "not_tested"})) == {}


def test_faults_in_an_accepted_version_reach_the_next_builder(make: Callable[..., Rehearsal]) -> None:
    whole, look = rules.new_tasks({**TWO, "tasks": [{**TWO["tasks"][0], "is_whole_game": False}, TWO["tasks"][1]]})
    job = make([report({DODGE: "works", BLOCK: "works"}, 6, [GATE]), report({look["done_when"][0]: "works"}, 6)], tasks=[whole, look])
    job.keep(first_version=job.saved.take("first"))
    job.finish_tasks()
    assert "stuck behind the gate" in job.words[1]


def test_a_promise_with_many_parts_must_be_split_but_never_stops_the_job(make: Callable[..., Rehearsal], monkeypatch: pytest.MonkeyPatch) -> None:
    long = "The chief enters with a camera moment, a named bar, three attacks and " + "more " * 40
    monkeypatch.setitem(PLAN, "tasks", [{"id": "chief", "title": "Chief", "why": "w", "done_when": [long]}])
    assert "Split" in rules.plan_advice(PLAN) and rules.plan_problem(PLAN) == ""
    job = make([])
    job.plan()
    assert len(job.words) == producer.PLAN_TRIES and job.state["tasks"][0]["id"] == "chief"


def test_a_plan_with_several_tasks_names_the_one_that_makes_the_game_whole() -> None:
    unnamed = {**TWO, "tasks": [{**t, "is_whole_game": False} for t in TWO["tasks"]]}
    assert "is_whole_game" in rules.plan_advice(unnamed) and rules.plan_advice(TWO) == "" and rules.plan_advice(PLAN) == ""


def test_a_critic_that_saw_no_pictures_is_not_believed(make: Callable[..., Rehearsal], tmp_path: pathlib.Path) -> None:
    job, run = make([]), store.Run.create(tmp_path / "tests", {"minutes": 12})
    store.write_json(run.folder / "report.json", {**report({DODGE: "works"}), "is_blind": True})
    run.set_status("done")
    job.editor.critic = lambda tool, _: {"folder": str(run.folder)}
    assert producer.Producer.test(job, "x", [], "", 12) == {} and "pictures" in job.test_problem


def small(title: str, severity: str = "minor") -> dict:
    return {"title": title, "severity": severity, "actual": "seen", "recommended_fix": "mend it"}


def test_small_faults_reach_the_next_builder_too(make: Callable[..., Rehearsal]) -> None:
    whole, look = rules.new_tasks({**TWO, "tasks": [{**TWO["tasks"][0], "is_whole_game": False}, TWO["tasks"][1]]})
    first = report({DODGE: "works", BLOCK: "works"}, 6, [small("Text is hard to read"), small("Shield clips the hand", "polish")])
    job = make([first, report({look["done_when"][0]: "works"}, 6)], tasks=[whole, look])
    job.keep(first_version=job.saved.take("first"))
    job.finish_tasks()
    assert "Text is hard to read. Suggested: mend it" in job.words[1] and "Shield clips" in job.words[1]
    assert job.state["best"]["small"] == []  # that builder was told, and the Critic did not see them again


def test_small_faults_are_few_and_the_newest_come_first() -> None:
    many = report({}, 6, [small(f"polish {n}", "polish") for n in range(9)] + [small("minor one")])
    faults = rules.small_faults(many, ["old one"])
    assert len(faults) == rules.MAX_SMALL and faults[0].startswith("minor one") and "old one" not in faults


def test_the_last_round_repairs_the_small_faults_in_one_task() -> None:
    tasks = rules.polish_tasks(report({DODGE: "lazy"}, 7, [small("Text is hard to read"), small("Shield clips")]), 1)
    assert [t["id"] for t in tasks] == ["polish-1-1", "polish-1-small"] and len(tasks[1]["done_when"]) == 2
    crowded = report({f"promise number {n}": "broken" for n in range(9)}, 7, [small("Text is hard to read")])
    assert len(rules.polish_tasks(crowded, 1)) == rules.POLISH_PER_ROUND
