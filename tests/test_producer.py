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

    def test(self, what_changed: str, should_do: List[str], focus: str, minutes: int) -> dict:
        self.told = what_changed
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
