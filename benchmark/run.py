"""Runs the standard test: one fixed wish from an empty project, one fixed exam, one line of results."""

from __future__ import annotations

import argparse
import datetime
import filecmp
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from typing import Any, Dict, List, Tuple

ROOT = pathlib.Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "Plugins" / "InfHeartUnreal"
sys.path.insert(0, str(PLUGIN / "Content" / "Bridge"))
import slopydev_editor as editor_tools  # noqa: E402
import slopydev_playtest_store as store  # noqa: E402
import slopydev_producer as producer_tools  # noqa: E402
import slopydev_producer_rules as rules  # noqa: E402
import slopydev_snapshots as snapshots  # noqa: E402

Json = Dict[str, Any]
HERE = pathlib.Path(__file__).resolve().parent
RESULTS = HERE / "results.jsonl"
URL = "http://127.0.0.1:8015/mcp"  # not 8000, which the user's own Unreal takes when it is opened during a run
POINTS = {"works": 10, "lazy": 5}
EXAM_TIME_S = 3 * 3600
RUNS = pathlib.Path("Saved") / "InfHeartUnreal" / "Producer"
EXAM_RULES = 2  # 1: the Critic also had to check every promise of the plan in the same minutes. 2: only the ten questions.
EXAM_WORDS = ("This is an exam of a finished game that you have not seen before. Judge each given item by its own words only: what the "
              "game's notes and plan promise besides belongs in your findings, and does not lower the item.")
EXAM_FILE = re.compile(r"games\.json|(?<!Slopy)benchmark[\\/]+(run\.py|README|results)", re.I)
SAME_PARTS = ("Content/Bridge", "Content/Python")
EMPTY_PROJECT = {"FileVersion": 3, "EngineAssociation": "5.9", "Category": "", "Description": "", "Plugins": []}
ENGINE_INI = """[/Script/Engine.RendererSettings]
r.ReflectionMethod=1
r.DynamicGlobalIlluminationMethod=1
r.Shadow.Virtual.Enable=1
r.GenerateMeshDistanceFields=True
r.AllowStaticLighting=False

[/Script/WindowsTargetPlatform.WindowsTargetSettings]
DefaultGraphicsRHI=DefaultGraphicsRHI_DX12
+D3D12TargetedShaderFormats=PCD3D_SM6
"""


class CannotRun(RuntimeError):
    """The test would not be fair or safe. The message is for the user."""


def _registered_engines() -> List[str]:
    try:
        import winreg
    except ImportError:
        return []
    places = []
    for root, path, name in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\EpicGames\Unreal Engine\5.9", "InstalledDirectory"),
                             (winreg.HKEY_CURRENT_USER, r"Software\Epic Games\Unreal Engine\Builds", "5.9")):
        try:
            with winreg.OpenKey(root, path) as key:
                places.append(str(winreg.QueryValueEx(key, name)[0]))
        except OSError:
            continue  # not registered there; find_engine says what to do when nothing is found
    return places


def find_engine() -> pathlib.Path:
    """The same places as scripts/engine_path.ps1."""
    places = [os.environ.get("INFHEART_UE_ENGINE_DIR", ""), *_registered_engines()]
    found = next((pathlib.Path(p) for p in places if p and (pathlib.Path(p) / "Engine/Binaries/Win64").is_dir()), None)
    if not found:
        raise CannotRun("Unreal Engine 5.9 was not found. Set INFHEART_UE_ENGINE_DIR to the folder that contains Engine.")
    return found


def outdated_files(installed: pathlib.Path) -> List[str]:
    """What the installed plugin has not got, or has differently."""
    ours = [p for part in SAME_PARTS for p in (PLUGIN / part).rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    return [name for p in ours for name in [p.relative_to(PLUGIN).as_posix()]
            if not (installed / name).is_file() or not filecmp.cmp(p, installed / name, shallow=False)]


def check_ready(engine: pathlib.Path) -> None:
    tasks = subprocess.run(["tasklist", "/FI", "IMAGENAME eq UnrealEditor.exe", "/NH"], capture_output=True, text=True, check=False).stdout
    if "UnrealEditor.exe" in tasks:
        raise CannotRun("Unreal is open. Save your work and close it first.")
    old = outdated_files(engine / "Engine/Plugins/Marketplace/InfHeartUnreal")
    if old:
        raise CannotRun(f"The installed plugin is not the same as this repository ({len(old)} files, such as {old[0]}). Install it first.")


def make_project(into: pathlib.Path, game: str) -> pathlib.Path:
    """An empty project. Its name has no dashes, because Unreal does not allow them."""
    folder = into / f"{game}_{time.strftime('%Y%m%d_%H%M%S')}"
    (folder / "Config").mkdir(parents=True)
    (folder / "Content").mkdir()
    (folder / "Config" / "DefaultEngine.ini").write_text(ENGINE_INI, encoding="utf-8")
    uproject = folder / f"Bench{game.capitalize()}.uproject"
    uproject.write_text(json.dumps(EMPTY_PROJECT, indent=2), encoding="utf-8")
    return uproject


def score_exam(checks: List[str], report: Json) -> Json:
    """Only the fixed checks count, whatever else the tester looked at. An exam that was not held has no score."""
    if not report:
        return {"score": None, "checks": {}, "untested": len(checks)}
    judged = rules.judge({"done_when": checks}, report, {})
    answers = {rules.same(c.get("item", "")): c for c in (report.get("summary") or {}).get("checklist") or []}
    each = {check: str(answers.get(rules.same(check), {}).get("status", "not_tested")) for check in checks}
    return {"score": sum(POINTS.get(s, 0) for s in each.values()) * 10 // len(checks), "checks": each, "untested": len(judged.untested)}


def has_opened_exam(log: pathlib.Path) -> bool:
    """A builder that read the exam questions was not tested fairly."""
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return any('"b_rawInput"' in line and EXAM_FILE.search(line) for line in lines)


def result_of(game: str, args: argparse.Namespace, state: Json, exam: Json, report: Json, started: float, has_seen_exam: bool = False) -> Json:
    version = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False).stdout.strip()
    is_changed = bool(subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "Plugins"], capture_output=True, text=True, check=False).stdout.strip())
    tasks = state.get("tasks") or []
    return {
        "game": game, "date": store.now_iso(), "version": version + ("+changes" if is_changed else ""),
        "builder": f"{args.builder} {args.model} {args.effort}".strip(), "critic": store.Run(pathlib.Path(report["folder"])).status.get("model") if report else None,
        "exam": exam["score"], "exam_rules": EXAM_RULES, "untested": exam["untested"], "checks": exam["checks"], "critic_score": rules.score(report),
        "findings": {s: sum(f.get("severity") == s for f in report.get("findings") or []) for s in ("blocker", "major", "minor")},
        "tasks": len(tasks), "done": sum(t["state"] == "done" for t in tasks), "attempts": sum(t["attempts"] for t in tasks),
        "hours": round((time.time() - started) / 3600, 2), "breaks": state.get("breaks", 0), "building_h": round(state.get("building_s", 0) / 3600, 2),
        "testing_h": round(state.get("testing_s", 0) / 3600, 2), "waited_h": round(state.get("waited_s", 0) / 3600, 2),
        "has_seen_exam": has_seen_exam, "usage": state.get("usage") or {}, "ending": state.get("ending"),
    }


def begin(game: str, args: argparse.Namespace, book: Json) -> Tuple[pathlib.Path, pathlib.Path]:
    uproject = make_project(args.into, game)
    folder = uproject.parent / RUNS / time.strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    store.write_json(folder / "state.json", {
        "wish": book["games"][game]["wish"], "builder": args.builder, "model": args.model, "effort": args.effort,
        "deadline": time.time() + (args.hours or book["hours"]) * 3600, "is_waiting_free": True, "started": store.now_iso(),
        "tasks": [], "best": {}, "scores": []})
    return uproject, folder


def resume(project: pathlib.Path) -> Tuple[pathlib.Path, pathlib.Path]:
    """Goes on with a run that broke off. It gets the hours that it had left, no more."""
    uproject, folder = next(project.glob("*.uproject"), None), next(iter(sorted((project / RUNS).glob("*/state.json"), reverse=True)), None)
    if not uproject or not folder:
        raise CannotRun(f"There is no run in {project}.")
    state = store.read_json(folder, {})
    if state.get("state") != "failed":
        raise CannotRun("Only a run that broke off can go on.")
    ended = datetime.datetime.fromisoformat(state["updated"]).timestamp()
    store.write_json(folder, {**state, "deadline": time.time() + max(0.0, state["deadline"] - ended), "breaks": state.get("breaks", 0) + 1,
                              "paused_s": round(state.get("paused_s", 0) + time.time() - ended)})
    return uproject, folder.parent


def run_game(game: str, args: argparse.Namespace, book: Json) -> Json:
    engine = find_engine()
    check_ready(engine)
    uproject, folder = resume(args.resume) if args.resume else begin(game, args, book)
    before = store.read_json(folder / "state.json", {})
    started = datetime.datetime.fromisoformat(before["started"]).timestamp() + before.get("paused_s", 0)
    print(f"Project: {uproject}\nProgress: {folder / 'log.jsonl'}", flush=True)
    with (folder / "producer_errors.txt").open("ab") as errors:
        subprocess.run([sys.executable, "-u", str(PLUGIN / "Content/Bridge/slopydev_producer.py"), "--folder", str(folder), "--uproject", str(uproject),
                        "--engine", str(engine), "--url", URL], stdin=subprocess.DEVNULL, stdout=errors, stderr=errors, check=False)
    state = store.read_json(folder / "state.json", {})
    print(f"The Producer ended: {state.get('ending')}", flush=True)
    if state.get("state") == "failed":  # no exam: the game is not finished, and the run can go on
        raise CannotRun(f"The run broke off, and nothing was written to the results. Go on with:\npython benchmark/run.py {game} --resume \"{uproject.parent}\"")
    print("The exam begins.", flush=True)
    report = hold_exam(folder, uproject, engine, book["games"][game]["exam"], args.exam_minutes or book["exam_minutes"])
    result = result_of(game, args, state, score_exam(book["games"][game]["exam"], report), report, started, has_opened_exam(folder / "log.jsonl"))
    if not args.is_trial:
        with RESULTS.open("a", encoding="utf-8", newline="\n") as out:
            out.write(json.dumps(result, ensure_ascii=False) + "\n")
    return result


def hold_exam(folder: pathlib.Path, uproject: pathlib.Path, engine: pathlib.Path, checks: List[str], minutes: int) -> Json:
    """The Critic plays without the builder's words. Returns nothing when the exam could not be held."""
    editor = editor_tools.Editor(engine, uproject, URL, lambda: False)
    examiner = producer_tools.Producer(folder, editor, snapshots.Snapshots(uproject.parent))
    examiner.deadline = time.time() + EXAM_TIME_S
    examiner.keep(last_words="")
    try:
        return examiner.play_until_reported(EXAM_WORDS, checks, "Get to every item of the list once, before you look closer at any of them", minutes,
                                            only_these=True)
    except (producer_tools.Stop, editor_tools.EditorError, producer_tools.server.ToolError, OSError) as exc:
        print(f"The exam could not be held: {exc}", file=sys.stderr)
        return {}
    finally:
        editor.close()


def show(results: List[Json]) -> str:
    if not results:
        return "No results yet."
    lines = [f"{'game':<11}{'date':<18}{'version':<17}{'exam':>5}{'critic':>8}{'tasks':>8}{'hours':>7}{'cost $':>8}  builder"]
    for r in results:
        mark = "" if r.get("exam_rules", 1) == EXAM_RULES else "*"
        cost, exam = r["usage"].get("cost_usd"), "-" if r["exam"] is None else f"{r['exam']}{mark}"
        lines.append(f"{r['game']:<11}{r['date'][:16]:<18}{r['version']:<17}{exam:>5}{r['critic_score']:>8}{r['done']:>5}/{r['tasks']:<2}{r['hours']:>7}"
                     f"{cost if cost is not None else '-':>8}  {r['builder']}")
    if any(r["exam"] is not None and r.get("exam_rules", 1) != EXAM_RULES for r in results):
        lines.append("* Held under older rules, with more to check in the same time: such a score can be too low.")
    return "\n".join(lines)


def main() -> int:
    book = json.loads((HERE / "games.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("what", choices=[*book["games"], "report"])
    parser.add_argument("--into", type=pathlib.Path, default=pathlib.Path.home() / "Documents" / "SlopyBenchmark")
    parser.add_argument("--builder", default="claude")
    parser.add_argument("--model", default="claude-opus-5-6")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--hours", type=float, default=0.0, help="shorter than the standard, for a trial")
    parser.add_argument("--resume", type=pathlib.Path, help="the project folder of a run that broke off")
    parser.add_argument("--exam-minutes", type=int, default=0)
    args = parser.parse_args()
    args.is_trial = bool(args.hours or args.exam_minutes)
    if args.what == "report":
        print(show([json.loads(x) for x in RESULTS.read_text(encoding="utf-8").splitlines() if x] if RESULTS.exists() else []))
        return 0
    try:
        print(json.dumps(run_game(args.what, args, book), indent=2, ensure_ascii=False))
    except CannotRun as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
