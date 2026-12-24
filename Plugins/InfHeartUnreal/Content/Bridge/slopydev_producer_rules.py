"""The Producer's decisions: what is planned, what counts as done, what counts as worse, and what comes next."""

from __future__ import annotations

import re
from typing import Any, Dict, List, NamedTuple

import slopydev_playbook as playbook

Json = Dict[str, Any]
MAX_TASKS = 30
MAX_ATTEMPTS = 3
SCORE_DROP = 1.0
MIN_GAIN = 0.3
MAX_POLISH_ROUNDS = 5
POLISH_PER_ROUND = 5
IDEAS_PER_ROUND = 2  # new things may not crowd out repairs
MIN_IMPACT = 3
OPEN = ("lazy", "broken", "missing")


class Judgement(NamedTuple):
    is_passed: bool
    is_worse: bool
    reasons: List[str]  # what is wrong
    untested: List[str]  # promises that the Critic did not get to: a reason to test again, not to build again


def same(item: str) -> str:
    return " ".join(str(item).lower().split()).rstrip(".")


def plan_problem(plan: Any) -> str:
    """Why the plan cannot be used, or nothing."""
    if not isinstance(plan, dict) or not isinstance(plan.get("tasks"), list) or not isinstance(plan.get("direction"), dict):
        return "The plan needs title, pitch, direction and tasks."
    if not 1 <= len(plan["tasks"]) <= MAX_TASKS:
        return f"The plan needs 1 to {MAX_TASKS} tasks."
    for task in plan["tasks"]:
        if not isinstance(task, dict) or not task.get("title") or not re.fullmatch(r"[a-z0-9-]{2,60}", str(task.get("id"))):
            return "Each task needs a title and an id made of small letters, digits and dashes."
        lines = task.get("done_when")
        if not isinstance(lines, list) or not 1 <= len(lines) <= 6 or not all(isinstance(x, str) and len(x) > 10 for x in lines):
            return f"Task {task['id']} needs 1 to 6 done_when lines that a player can check."
    if len({t["id"] for t in plan["tasks"]}) != len(plan["tasks"]):
        return "Each task id may be used once."
    try:
        playbook.targets(plan["direction"].get("genres") or [], plan["direction"].get("feelings") or [])
    except ValueError as exc:
        return str(exc)
    return ""


def new_tasks(plan: Json) -> List[Json]:
    return [{"id": t["id"], "title": t["title"], "why": str(t.get("why", "")), "done_when": list(t["done_when"]), "state": "todo", "attempts": 0}
            for t in plan["tasks"]]


def score(report: Json) -> float:
    numbers = [float(n) for n in ((report.get("summary") or {}).get("scores") or {}).values() if isinstance(n, (int, float))]
    return round(sum(numbers) / len(numbers), 2) if numbers else 0.0


def _statuses(report: Json) -> Dict[str, Json]:
    return {same(c.get("item", "")): c for c in (report.get("summary") or {}).get("checklist") or []}


def measure(report: Json) -> Json:
    """What a later version is compared with."""
    return {
        "score": score(report),
        "works": [k for k, c in _statuses(report).items() if c.get("status") == "works"],
        "blockers": sum(f.get("severity") == "blocker" for f in report.get("findings") or []),
    }


def judge(task: Json, report: Json, best: Json) -> Judgement:
    """The task is done when every promise works. The build is worse when something that worked is gone."""
    statuses, now = _statuses(report), measure(report)
    reasons: List[str] = []
    untested: List[str] = []
    for line in task["done_when"]:
        found = statuses.get(same(line), {"status": "not_tested", "why": "The Critic gave no answer."})
        if found.get("status") == "not_tested":
            untested.append(line)
        elif found.get("status") not in ("works", "dropped"):
            reasons.append(f"{line}: {found.get('status')}. {found.get('why', '')}")
    is_worse = False
    if best:
        lost = [k for k in best["works"] if statuses.get(k, {}).get("status") in ("broken", "missing")]
        reasons += [f"This worked before and is now {statuses[k]['status']}: {statuses[k]['item']}" for k in lost]
        if now["blockers"] > best["blockers"]:
            reasons.append("There is a new blocker.")
        if now["score"] and now["score"] <= best["score"] - SCORE_DROP:
            reasons.append(f"The score fell from {best['score']} to {now['score']}.")
        is_worse = bool(lost) or now["blockers"] > best["blockers"] or bool(now["score"] and now["score"] <= best["score"] - SCORE_DROP)
    is_passed = not reasons and (now["blockers"] == 0 or bool(best and now["blockers"] <= best["blockers"]))
    if not is_passed and not reasons:
        reasons.append("There is a blocker.")
    return Judgement(is_passed and not untested, is_worse, reasons, untested)


def is_step_up(verdict: Judgement, report: Json, best: Json) -> bool:
    """Not finished, but a better game than the last one that was saved. It must not be lost when the time ends."""
    now = measure(report)
    return not verdict.is_worse and not now["blockers"] and now["score"] > best.get("score", 0)


def together(first: Json, second: Json) -> Json:
    """Two tests of the same build: the second one fills in what the first did not get to, and may find more."""
    answers = _statuses(first)
    answers.update({k: c for k, c in _statuses(second).items() if c.get("status") != "not_tested" or k not in answers})
    summary = {**(first.get("summary") or {}), "checklist": list(answers.values())}
    return {**first, "summary": summary, "findings": [*(first.get("findings") or []), *(second.get("findings") or [])]}


def is_enough(task: Json, verdict: Judgement) -> bool:
    """After a second test, most promises confirmed and none broken is enough. The rest is reported as not confirmed."""
    return not verdict.reasons and not verdict.is_worse and len(verdict.untested) * 2 < len(task["done_when"])


def updated(tasks: List[Json], task_id: str, **changes: Any) -> List[Json]:
    return [{**t, **changes} if t["id"] == task_id else t for t in tasks]


def next_task(tasks: List[Json]) -> Json:
    return next((t for t in tasks if t["state"] == "todo"), {})


def polish_tasks(report: Json, round_number: int) -> List[Json]:
    """What the full playthrough still found, the worst first."""
    order = {"blocker": 0, "major": 1}
    found = sorted((f for f in report.get("findings") or [] if f.get("severity") in order), key=lambda f: order[f["severity"]])
    wishes = [(f["title"], str(f.get("recommended_fix", "")), f"This no longer happens: {f['title']}") for f in found]
    wishes += [(c["item"], str(c.get("why", "")), c["item"]) for c in _statuses(report).values() if c.get("status") in OPEN]
    return [{"id": f"polish-{round_number}-{n}", "title": title[:200], "why": why[:1500], "done_when": [line[:290]], "state": "todo", "attempts": 0}
            for n, (title, why, line) in enumerate(wishes[:POLISH_PER_ROUND], 1)]


def idea_tasks(report: Json, round_number: int, known: List[Json], limit: int) -> List[Json]:
    """The Critic's best ideas for what is missing: the greatest effect for the least work first."""
    effort = {"small": 0, "medium": 1, "large": 2}
    taken = {same(t["title"]) for t in known}
    ideas = [i for i in (report.get("summary") or {}).get("ideas") or [] if same(i["title"]) not in taken and i["impact"] >= MIN_IMPACT]
    ideas.sort(key=lambda i: (-i["impact"], effort.get(i["effort"], 1)))
    return [{"id": f"idea-{round_number}-{n}", "title": i["title"][:200], "why": f"{i['why']} Now: {i.get('now', '')} Do this: {i['how']}"[:1500],
             "done_when": [line[:290] for line in i["done_when"]], "state": "todo", "attempts": 0}
            for n, i in enumerate(ideas[:max(0, limit)], 1)]


def should_polish(scores: List[float], rounds: int) -> bool:
    """More rounds only while they help."""
    if rounds >= MAX_POLISH_ROUNDS:
        return False
    return len(scores) < 2 or scores[-1] - scores[-2] >= MIN_GAIN
