"""The folder of one playtest: every step, screenshot, log line and finding, and the report made from them."""

from __future__ import annotations

import base64
import html
import json
import os
import pathlib
import re
import time
from typing import Any, Dict, List, Optional

Json = Dict[str, Any]

SEVERITIES = ("blocker", "major", "minor", "polish")
CHECK_STATES = ("works", "lazy", "broken", "missing", "not_tested", "dropped")
OPEN_CHECKS = frozenset({"lazy", "broken", "missing", "not_tested"})
MAX_CHECKS = 60
RUN_ID = re.compile(r"^[0-9]{8}-[0-9]{6}(-[0-9]+)?$")
FINAL_STATES = frozenset({"done", "failed", "stopped"})


IDEA_AREAS = ("movement", "combat", "camera", "interface", "voices_and_sound", "story", "world", "rewards", "enemies")
EFFORTS = ("small", "medium", "large")
MIN_IDEAS, MAX_IDEAS = 3, 8
IDEAS_NEEDED_FROM_MINUTES = 20


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def write_json(path: pathlib.Path, value: Any) -> None:
    """Never leaves half a file behind for another process to read."""
    spare = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    spare.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    for attempt in range(10):
        try:
            os.replace(spare, path)
            return
        except PermissionError:  # Windows refuses while somebody reads it
            time.sleep(0.05 * (attempt + 1))
    os.replace(spare, path)


def read_json(path: pathlib.Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def playtests_dir(project_dir: str) -> pathlib.Path:
    return pathlib.Path(project_dir) / "Saved" / "InfHeartUnreal" / "Playtests"


def new_run_id(root: pathlib.Path) -> str:
    base = time.strftime("%Y%m%d-%H%M%S")
    run_id, number = base, 2
    while (root / run_id).exists():
        run_id, number = f"{base}-{number}", number + 1
    return run_id


def list_runs(root: pathlib.Path) -> List[str]:
    if not root.is_dir():
        return []
    return sorted((p.name for p in root.iterdir() if p.is_dir() and RUN_ID.match(p.name)), reverse=True)


def same(item: str) -> str:
    return " ".join(str(item).lower().split()).rstrip(".")


def merge_checklist(known: List[str], new: List[str]) -> List[str]:
    """What the game should do, across all tests: a thing that worked last week must still work."""
    kept: Dict[str, str] = {}
    for item in [*known, *new]:
        if str(item).strip():
            kept.setdefault(same(item), str(item).strip()[:300])
    return list(kept.values())[-MAX_CHECKS:]


def checklist_problem(wanted: List[str], answers: Any) -> str:
    """Why the checklist is not complete, or nothing."""
    if not isinstance(answers, list) or not all(isinstance(a, dict) and a.get("item") and a.get("why") for a in answers):
        return "checklist is a list of {item, status, why}."
    if any(a.get("status") not in CHECK_STATES for a in answers):
        return "Each checklist status is one of: " + ", ".join(CHECK_STATES)
    answered = {same(a["item"]) for a in answers}
    left = [item for item in wanted if same(item) not in answered]
    return "These checklist items have no answer (copy the item word for word): " + " | ".join(left) if left else ""


def ideas_problem(ideas: Any, are_needed: bool) -> str:
    """Why the ideas cannot be used, or nothing."""
    if not ideas:
        return f"ideas needs {MIN_IDEAS} to {MAX_IDEAS} things that would lift this game." if are_needed else ""
    if not isinstance(ideas, list) or len(ideas) > MAX_IDEAS or not all(isinstance(i, dict) for i in ideas):
        return f"ideas is a list of at most {MAX_IDEAS} objects."
    for idea in ideas:
        if not idea.get("title") or not idea.get("how") or not idea.get("why") or idea.get("area") not in IDEA_AREAS:
            return "Each idea needs title, now, how, why and an area from: " + ", ".join(IDEA_AREAS)
        lines = idea.get("done_when")
        if not isinstance(lines, list) or not 1 <= len(lines) <= 4 or not all(isinstance(x, str) and len(x) > 10 for x in lines):
            return f"The idea {idea['title']!r} needs 1 to 4 done_when lines that can be checked by playing."
        if idea.get("impact") not in (1, 2, 3, 4, 5) or idea.get("effort") not in EFFORTS:
            return f"The idea {idea['title']!r} needs an impact from 1 to 5 and an effort from: {', '.join(EFFORTS)}."
    return ""


def verdict_for(asked: str, findings: List[Json], checklist: Any = ()) -> str:
    """The tester cannot pass a build with a blocker, a major problem, or a promise that is not really kept."""
    found = {str(f.get("severity")) for f in findings}
    if "blocker" in found:
        return "fail"
    if any(c.get("status") in OPEN_CHECKS for c in checklist or ()):
        return "fail" if asked == "fail" else "needs_work"
    if "major" in found or asked not in ("pass", "needs_work", "fail"):
        return "needs_work"
    return asked


class Run:
    """One playtest on disk."""

    def __init__(self, folder: pathlib.Path) -> None:
        self.folder = folder
        self.shots = folder / "screenshots"

    @classmethod
    def create(cls, root: pathlib.Path, request: Json) -> "Run":
        run = cls(root / new_run_id(root))
        run.shots.mkdir(parents=True)
        write_json(run.folder / "request.json", request)
        write_json(run.folder / "findings.json", [])
        run.set_status("starting")
        return run

    @property
    def run_id(self) -> str:
        return self.folder.name

    @property
    def request(self) -> Json:
        return read_json(self.folder / "request.json", {})

    @property
    def status(self) -> Json:
        return read_json(self.folder / "status.json", {"state": "unknown"})

    @property
    def pictures(self) -> Json:
        """How many pictures the tester really opened. Its runner writes this down."""
        return read_json(self.folder / "pictures.json", {})

    def count_picture(self, is_open: bool) -> None:
        key, known = "opened" if is_open else "failed", self.pictures
        write_json(self.folder / "pictures.json", {**known, key: known.get(key, 0) + 1, "last": key})

    @property
    def findings(self) -> List[Json]:
        return read_json(self.folder / "findings.json", [])

    def set_status(self, state: str, **more: Any) -> None:
        write_json(self.folder / "status.json", {**self.status, "state": state, "updated": now_iso(), **more})

    def log_step(self, action: str, detail: Json) -> None:
        self._append("steps.jsonl", {"at": now_iso(), "action": action, **detail})

    def log_agent(self, entry: Json) -> None:
        self._append("tester_transcript.jsonl", {"at": now_iso(), **entry})

    def log_game(self, lines: List[str]) -> None:
        if lines:
            with (self.folder / "unreal_log.txt").open("a", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")

    def _append(self, name: str, entry: Json) -> None:
        with (self.folder / name).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def save_shot(self, data: str, mime: str, note: str) -> int:
        number = len(list(self.shots.glob("*.*"))) + 1
        ending = ".png" if "png" in mime else ".jpg"
        (self.shots / f"{number:03d}{ending}").write_bytes(base64.b64decode(data))
        self.log_step("screenshot", {"number": number, "note": note})
        return number

    def shot_path(self, number: int) -> Optional[pathlib.Path]:
        return next(iter(sorted(self.shots.glob(f"{number:03d}.*"))), None)

    def add_finding(self, finding: Json) -> int:
        findings = self.findings
        number = len(findings) + 1
        write_json(self.folder / "findings.json", [*findings, {"id": number, **finding}])
        return number

    def _keep_checklist(self, answers: List[Json]) -> None:
        if self.request.get("only_these"):
            return  # the questions of an exam are not promises of the game
        dropped = {same(a["item"]) for a in answers if a.get("status") == "dropped"}
        asked = [a["item"] for a in answers if a.get("status") != "dropped"]
        path = self.folder.parent / "checklist.json"
        known = [i for i in read_json(path, []) if same(i) not in dropped]
        write_json(path, merge_checklist(known, asked))

    def finish(self, summary: Json) -> Json:
        findings = sorted(self.findings, key=lambda f: SEVERITIES.index(f["severity"]))
        report = {
            "run_id": self.run_id,
            "verdict": verdict_for(str(summary.get("verdict", "")), findings, summary.get("checklist")),
            "finished": now_iso(),
            "request": self.request,
            "summary": {k: v for k, v in summary.items() if k not in ("verdict", "is_blind")},
            "is_blind": bool(summary.get("is_blind")),
            "findings": findings,
            "folder": str(self.folder),
        }
        write_json(self.folder / "report.json", report)
        self._keep_checklist(summary.get("checklist") or [])
        (self.folder / "report.md").write_text(as_markdown(report), encoding="utf-8")
        (self.folder / "report.html").write_text(as_html(report, self), encoding="utf-8")
        return report


def _check_line(check: Json) -> str:
    names = {"lazy": "works, but lazy", "not_tested": "not tested"}
    return f"[{names.get(check['status'], check['status'])}] {check['item']}: {check['why']}"


def _idea_line(idea: Json) -> str:
    return (f"[{idea.get('area')}, impact {idea.get('impact')}/5, {idea.get('effort')}] {idea['title']}: now {idea.get('now', 'missing')} "
            f"Do this: {idea.get('how')} Why: {idea.get('why')}")


def _listed(value: Any) -> List[str]:
    if isinstance(value, dict):
        return [f"{k}: {v}" for k, v in value.items()]
    if isinstance(value, list):
        return [str(v) if not isinstance(v, dict) else _check_line(v) if "status" in v else _idea_line(v) if "title" in v else str(v) for v in value]
    return [str(value)] if value else []


SUMMARY_PARTS = (
    ("first_impression", "First impression"), ("direction", "Direction of the game"), ("what_works", "What works"),
    ("checklist", "What the game should do"), ("scores", "Scores (out of 10)"), ("fix_order", "Fix in this order"), ("ideas", "What would lift this game"), ("retest", "Fixes checked from last time"),
    ("not_tested", "Not tested"),
)
FINDING_PARTS = (
    ("steps", "Steps"), ("expected", "Expected"), ("actual", "What happened"), ("how_often", "How often"),
    ("log_lines", "Log"), ("likely_cause", "Likely cause"), ("recommended_fix", "Recommended fix"),
)


def as_markdown(report: Json) -> str:
    out = [f"# Playtest {report['run_id']}: {report['verdict'].replace('_', ' ')}", ""]
    for key, title in SUMMARY_PARTS:
        lines = _listed(report["summary"].get(key))
        if lines:
            out += [f"## {title}", "", *([lines[0]] if len(lines) == 1 else [f"- {line}" for line in lines]), ""]
    out += [f"## Findings ({len(report['findings'])})", ""]
    for finding in report["findings"]:
        out += [f"### {finding['id']}. [{finding['severity']}] {finding['title']}", ""]
        for key, title in FINDING_PARTS:
            lines = _listed(finding.get(key))
            if lines:
                out += [f"**{title}:** " + (lines[0] if len(lines) == 1 else ""), *(f"- {line}" for line in lines[1:] and lines), ""]
        shots = finding.get("screenshots") or []
        if shots:
            out += ["**Screenshots:** " + ", ".join(f"screenshots/{int(n):03d}" for n in shots), ""]
    return "\n".join(out)


STYLE = (
    "body{font:16px/1.55 system-ui;max-width:920px;margin:40px auto;padding:0 20px;background:#141414;color:#e6e6e6}"
    "h1{font-size:28px}article{border-top:1px solid #333;padding:18px 0}img{max-width:100%;border-radius:6px;margin:8px 0}"
    ".blocker{color:#ff6b6b}.major{color:#ffb454}.minor{color:#8ab4f8}.polish{color:#9ccc9c}dt{color:#9a9a9a;margin-top:8px}dd{margin:0}"
)


def as_html(report: Json, run: Run) -> str:
    esc = html.escape

    def lines_html(value: Any) -> str:
        return "<br>".join(esc(line) for line in _listed(value))

    def shots_html(numbers: List[Any]) -> str:
        paths = [run.shot_path(int(n)) for n in numbers]
        return "".join(f'<img src="screenshots/{esc(p.name)}" alt="Screenshot {esc(p.stem)}">' for p in paths if p)

    def parts_html(source: Json, parts: Any) -> str:
        rows = [f"<dt>{title}</dt><dd>{lines_html(source.get(key))}</dd>" for key, title in parts if source.get(key)]
        return "<dl>" + "".join(rows) + "</dl>"

    articles = "".join(
        f"<article><h3><span class='{esc(f['severity'])}'>{esc(f['severity'])}</span> {esc(f['title'])}</h3>"
        f"{parts_html(f, FINDING_PARTS)}{shots_html(f.get('screenshots') or [])}</article>"
        for f in report["findings"]
    )
    return (
        f"<!DOCTYPE html><html lang='en'><meta charset='utf-8'><title>Playtest {esc(report['run_id'])}</title>"
        f"<style>{STYLE}</style><h1>Playtest: {esc(report['verdict'].replace('_', ' '))}</h1>"
        f"{parts_html(report['summary'], SUMMARY_PARTS)}<h2>Findings</h2>{articles or '<p>None.</p>'}</html>"
    )
