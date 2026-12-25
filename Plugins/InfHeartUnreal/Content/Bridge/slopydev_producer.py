"""The Producer: runs a whole game job from one wish. It plans, has a builder work, has the Critic play every step,
keeps each version that passed, and goes back when the game gets worse. It runs beside Unreal, so it survives a crash.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Tuple

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import slopydev_acp_client as acp  # noqa: E402
import slopydev_editor as editor_tools  # noqa: E402
import slopydev_playbook as playbook  # noqa: E402
import slopydev_playtest_server as server  # noqa: E402
import slopydev_playtest_store as store  # noqa: E402
import slopydev_producer_rules as rules  # noqa: E402
import slopydev_snapshots as snapshots  # noqa: E402
import slopydev_turn_result as turn_result  # noqa: E402

Json = Dict[str, Any]
START_TIMEOUT_S = 180
TURN_TIMEOUT_S = 3 * 3600
SILENCE_S = 45 * 60
PLAN_TRIES = 3
TASK_MINUTES, WHOLE_MINUTES, FULL_MINUTES = 12, 20, 40
WHOLE_FOCUS = ("First of all, play the game once in one go from the title screen to its end, part after part: the faults hide where one part "
               "passes into the next. A key that keeps the hero alive is allowed. After that: ")
TEST_GRACE_S = 15 * 60
LIMIT_WAIT_S = 30 * 60
LIMIT_MARGIN_S = 60
LONGEST_FREE_WAIT_S = 6 * 3600
MAX_FAILURES_IN_A_ROW = 4
GRAPHICS_CHECK_S = 30.0
WAIT_S = 5.0
BUILT = "Measured by the Producer just now: the project's modules on disk are up to date with the code. Older notes that say otherwise are outdated."
FRESH = {"state": "todo", "attempts": 0, "is_built": False, "feedback": "", "session": "", "was_worse": False}
CUT_OFF = "You were cut off in the middle of this. Look at what is already there, and go on from it.\n\n"


class Stop(RuntimeError):
    """The work ends here. The message is for the user."""


class TimeUp(Stop):
    """The hours the user gave are over."""


class CutOff(acp.AgentError):
    """The builder's turn ended before its work was done, so there is nothing to test yet."""

    def __init__(self, problem: Json) -> None:
        super().__init__(str(problem.get("text")))
        self.is_limit, self.resets_at = bool(problem.get("is_limit")), float(problem.get("resets_at") or 0)


class Producer:
    def __init__(self, folder: pathlib.Path, editor: editor_tools.Editor, saved: snapshots.Snapshots) -> None:
        self.folder, self.editor, self.saved = folder, editor, saved
        self.project = saved.project
        self.state: Json = store.read_json(folder / "state.json", {})
        self.deadline = float(self.state["deadline"])
        self.agent: Any = None
        self.test_problem = ""
        editor.is_stopped = self.is_stopped

    # ---- State ----
    def keep(self, **changes: Any) -> None:
        self.state = {**self.state, **changes, "updated": store.now_iso()}
        store.write_json(self.folder / "state.json", self.state)

    def log(self, what: str, **more: Any) -> None:
        with (self.folder / "log.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps({"at": store.now_iso(), "what": what, **more}, ensure_ascii=False) + "\n")

    def is_stopped(self) -> bool:
        return (self.folder / "stop").exists()

    def check_limits(self) -> None:
        if self.is_stopped():
            raise Stop("Stopped by the user.")
        if time.time() > self.deadline:
            raise TimeUp("The time is up.")

    def pause(self, seconds: float) -> None:
        until = min(time.time() + seconds, self.deadline)
        while time.time() < until:
            self.check_limits()
            time.sleep(WAIT_S)
        self.check_limits()

    def watch_for_stop(self) -> None:
        """A turn can take an hour, and a stop should not. Nor should Unreal wait for a click that nobody makes."""
        checked = time.monotonic()
        while not self.is_stopped():
            time.sleep(1.0)
            if self.agent and time.monotonic() - checked > GRAPHICS_CHECK_S:
                if self.editor.end_lost_graphics():
                    self.log("graphics_lost", during="building")
                checked = time.monotonic()
        if self.agent:
            self.agent.close()

    # ---- The builder ----
    def open_builder(self, session: str = "") -> str:
        self.close_builder()
        self.agent = acp.Agent(
            [sys.executable, "-u", str(HERE / "slopydev_provider_acp.py"), "--provider", self.state["builder"]], self.project,
            lambda entry: self.log("builder", **{f"b_{k}": v for k, v in entry.items()}), self.folder / "builder_errors.txt", lambda _: False, "The builder")
        self.agent.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, START_TIMEOUT_S)
        params = {"cwd": str(self.project), "mcpServers": [{"name": "unreal-mcp", "type": "http", "url": self.editor.url}]}
        reply = self.agent.request("session/load" if session else "session/new", {**params, **({"sessionId": session} if session else {})}, START_TIMEOUT_S)
        session = session or reply["sessionId"]
        for option, value in (("model", self.state["model"]), ("thought_level", self.state["effort"]), ("mode", "auto")):
            if value:
                self.agent.request("session/set_config_option", {"sessionId": session, "configId": option, "value": value}, START_TIMEOUT_S)
        return session

    def close_builder(self) -> None:
        agent, self.agent = self.agent, None
        if agent:
            agent.close()

    def turn(self, words: str, session: str = "") -> str:
        """One builder turn, repeated after a usage limit or a lost connection. Returns the session."""
        failures, asked, doing = 0, words, self.state.get("doing", "")
        while True:
            self.check_limits()
            began = 0.0
            try:
                session = self.open_builder(session)
                left = min(TURN_TIMEOUT_S, max(60.0, self.deadline - time.time()))
                began = time.time()
                reply = self.agent.request("session/prompt", {"sessionId": session, "prompt": [{"type": "text", "text": asked}]}, left, SILENCE_S)
                self.count(time.time() - began, reply)
                began = 0.0
                self.agent.flush_speech()
                problem = ((reply.get("_meta") or {}).get("slopydev_usage") or {}).get("problem")
                if problem:
                    raise CutOff(problem)
                self.keep(last_words=self.agent.said[-2500:])
                return session
            except (acp.AgentError, OSError) as exc:
                if began:
                    self.count(time.time() - began, {}, is_known=False)
                self.check_limits()
                self.log("builder_failed", error=str(exc)[:500])
                asked = CUT_OFF + words if session else words
                self.close_builder()
                is_limit = exc.is_limit if isinstance(exc, CutOff) else turn_result.is_limit(str(exc))
                if is_limit:
                    self.wait_for_limit("the builder", getattr(exc, "resets_at", 0.0))
                    self.keep(doing=doing)
                    self.editor.ensure_up()  # hours may have passed: never let the builder go on in another project
                    continue
                failures += 1
                if failures >= MAX_FAILURES_IN_A_ROW:
                    raise Stop(f"The builder failed {failures} times in a row: {exc}") from exc
                self.pause(30)
                self.editor.ensure_up()
            finally:
                self.close_builder()

    def wait_for_limit(self, whose: str, resets_at: float) -> None:
        """A plan's limit is nobody's failure: wait for its end, then go on with the same work."""
        seconds = resets_at - time.time() + LIMIT_MARGIN_S if resets_at > time.time() else LIMIT_WAIT_S
        if self.state.get("is_waiting_free") and seconds <= LONGEST_FREE_WAIT_S:
            self.deadline += seconds
            self.keep(deadline=self.deadline)
        until = time.strftime("%H:%M", time.localtime(time.time() + seconds))
        self.keep(doing=f"Waiting until {until}, because the plan of {whose} is used up. The work goes on by itself after that")
        self.log("waiting", whose=whose, until=until)
        began = time.time()
        try:
            self.pause(seconds)
        finally:
            self.keep(waited_s=round(self.state.get("waited_s", 0) + time.time() - began))

    def count(self, seconds: float, reply: Json, is_known: bool = True) -> None:
        """What the work costs, so that versions of SLOPYDEV can be compared. A turn that broke off never tells its cost."""
        used = (reply.get("_meta") or {}).get("slopydev_usage") or {}
        before = self.state.get("usage") or {}
        keys = ("cost_usd", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
        self.keep(building_s=round(self.state.get("building_s", 0) + seconds),
                  usage={**{k: round(before.get(k, 0) + float(used.get(k) or 0), 4) for k in keys}, "turns": before.get("turns", 0) + 1,
                         "turns_without_cost": before.get("turns_without_cost", 0) + (not is_known)})

    # ---- Planning ----
    def plan(self) -> None:
        path = self.project / ".infheart" / "plan.json"
        if path.exists():
            os.replace(path, self.folder / f"plan_before_{int(time.time())}.json")
        hours = (self.deadline - time.time()) / 3600
        words = "\n\n".join([
            (HERE / "producer" / "PLAN.md").read_text(encoding="utf-8"),
            f"## What the user wants\n{self.state['wish']}", f"## Time\nAbout {hours:.1f} hours for everything.",
            f"## Genres to choose from\n{', '.join(playbook.genres())}\n\n## Feelings to choose from\n{', '.join(playbook.feelings())}",
            "## Design targets that hold for every game\n" + (playbook.FOLDER / "CORE.md").read_text(encoding="utf-8"),
        ])
        session = ""
        for number in range(PLAN_TRIES):
            session = self.turn(words, session)
            made = store.read_json(path, None)
            problem = rules.plan_problem(made)
            is_last = number == PLAN_TRIES - 1
            if not problem and (is_last or not rules.plan_advice(made)):
                playbook.save_direction(self.project, made["direction"])
                self.keep(title=str(made.get("title", "")), pitch=str(made.get("pitch", "")), tasks=rules.new_tasks(made))
                self.log("planned", tasks=len(made["tasks"]))
                return
            words = f"The plan in .infheart/plan.json cannot be used yet: {problem or rules.plan_advice(made)} Write the file again."
        raise Stop("No usable plan was made. Nothing in the game was changed.")

    # ---- Testing ----
    def save_all(self) -> str:
        """Returns what is in the way of a test, in words for the builder."""
        note = self.editor.ensure_up()
        left = self.editor.save()
        if left:
            return f"{note} These could not be saved. Save them in a real folder: {', '.join(left[:10])}".strip()
        if "does not build" in note:
            return note
        if not self.editor.has_unbuilt_code():
            return ""
        self.keep(doing="Building the code and restarting Unreal, so that the Critic plays what the user will get")
        self.editor.close()
        problem = self.editor.start()
        self.log("rebuilt", problem=problem[:1000])
        return problem

    def test(self, what_changed: str, should_do: List[str], focus: str, minutes: int, only_these: bool = False) -> Json:
        """A report of the Critic, or nothing when it could not play. `test_problem` says why."""
        self.check_limits()
        self.test_problem = ""
        answer = self.editor.critic("request_playtest", {"what_changed": what_changed[:3000], "should_do": should_do, "focus": focus, "minutes": minutes,
                                                          **({"only_these": True} if only_these else {})})
        if "folder" not in answer:
            self.test_problem = str(answer)
            self.log("test_refused", answer=answer)
            return {}
        run, began = store.Run(pathlib.Path(answer["folder"])), time.time()
        until = time.time() + minutes * 60 + TEST_GRACE_S
        while run.status.get("state") not in store.FINAL_STATES:
            if self.editor.end_lost_graphics():
                self.log("graphics_lost", during="testing")
                self.test_problem = "The graphics card failed while the Critic played."
                self.end_tester(run, self.test_problem)
                return {}
            if self.is_stopped() or time.time() > until:
                self.editor.critic("stop_playtest", {})
                self.check_limits()
                return {}
            time.sleep(WAIT_S)
        self.keep(testing_s=round(self.state.get("testing_s", 0) + time.time() - began))
        report = store.read_json(run.folder / "report.json", {}) if run.status.get("state") == "done" else {}
        self.test_problem = "" if report else str(run.status.get("error", ""))
        self.log("tested", run=run.run_id, state=run.status.get("state"), verdict=report.get("verdict"), score=rules.score(report))
        if report.get("is_blind"):
            self.test_problem = "The Critic could not open its pictures, so its verdict does not count."
            return {}
        return report

    @staticmethod
    def end_tester(run: store.Run, why: str) -> None:
        """Unreal is gone, so it cannot stop the tester itself."""
        pid = run.status.get("pid")
        if pid:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=editor_tools.NO_WINDOW, check=False)
        run.set_status("failed", error=why)

    # ---- One task ----
    def words_for(self, task: Json, feedback: str) -> str:
        if feedback:
            return f"The task is not done yet. Keep the same rules.\n\n{feedback}"
        done = [t["title"] for t in self.state["tasks"] if t["state"] == "done"]
        return "\n\n".join([
            (HERE / "producer" / "BUILD.md").read_text(encoding="utf-8"),
            f"## The game\n{self.state.get('title')}: {self.state.get('pitch')}\nThe user's own words: {self.state['wish']}",
            f"## Your task\n{task['title']}\nWhy: {task['why']}\nIt is done when the Critic confirms each of these:\n" + "\n".join(f"- {d}" for d in task["done_when"]),
            "## Already done, and must keep working\n" + ("\n".join(f"- {d}" for d in done) or "- Nothing yet."),
            "## Faults that the Critic still sees in this version. Repair them along with your task\n"
            + ("\n".join(f"- {f}" for f in self.state["best"].get("faults") or []) or "- None that is known."),
            "## Small faults that the Critic saw. Repair them too, once your task works. Look first whether each one is still there\n"
            + ("\n".join(f"- {f}" for f in self.state["best"].get("small") or []) or "- None that is known."),
            "## Design targets of this game\n" + playbook.for_project(self.project),
            f"## If Unreal crashes\nRead the newest folder in Saved/Crashes, fix the cause, and start it again with:\n{self.editor.command_line()}",
        ])

    def note(self, task: Json, **changes: Any) -> None:
        self.keep(tasks=rules.updated(self.state["tasks"], task["id"], **changes))

    def work_on(self, task: Json) -> None:
        """Builds, tests and judges until the task is confirmed. What a stop needs to go on is kept after each step."""
        feedback, session, was_worse = task.get("feedback", ""), task.get("session", ""), task.get("was_worse", False)
        is_built, report = task.get("is_built", False), {}  # type: bool, Json
        for attempt in range(task["attempts"] + 1, rules.MAX_ATTEMPTS + 1):
            self.keep(doing=f"Building: {task['title']} (attempt {attempt})")
            self.editor.ensure_up()
            if not is_built:
                self.keep(has_unconfirmed_work=True)
                session = self.turn(self.words_for(task, feedback), session)
                self.note(task, session=session, is_built=True)
            is_built, blocked = False, self.save_all()
            if blocked:
                feedback = blocked
                self.note(task, attempts=attempt, feedback=feedback, is_built=False)
                continue
            verdict, report = self.examine(task)
            self.note(task, attempts=attempt, is_built=False)
            if verdict.is_passed or rules.is_enough(task, verdict):
                self.accept(task, report, "done", verdict.untested)
                return
            if rules.is_step_up(verdict, report, self.state["best"], task):
                self.save_better(task, report)
            feedback = self.feedback(verdict, report)
            if verdict.is_worse and was_worse:
                self.go_back()
                was_worse, session = False, ""
                feedback = self.words_for(task, "") + f"\n\n## This was tried and made the game worse, so it was undone. Take another way\n{feedback}"
            else:
                was_worse = verdict.is_worse
            self.note(task, feedback=feedback, session=session, was_worse=was_worse)
        self.give_up(task, was_worse, feedback, report)

    def examine(self, task: Json) -> Tuple[rules.Judgement, Json]:
        """The Critic's judgement. What it did not get to is tested once more before anyone builds again."""
        self.keep(doing=f"The Critic is playing: {task['title']}")
        what, is_whole = f"Task: {task['title']}.", bool(task.get("is_whole_game"))
        report = self.play_until_reported(what, task["done_when"], (WHOLE_FOCUS if is_whole else "") + task["title"], WHOLE_MINUTES if is_whole else TASK_MINUTES)
        verdict = rules.judge(task, report, self.state["best"])
        for number in range(1, rules.MAX_TESTS):
            if verdict.reasons or not verdict.untested or (number > 1 and rules.is_enough(task, verdict)):
                break
            self.keep(doing=f"The Critic is testing what it did not get to: {task['title']}")
            again = self.play_until_reported(what, verdict.untested, rules.what_is_left(report, verdict.untested), TASK_MINUTES)
            report = rules.together(report, again)
            verdict = rules.judge(task, report, self.state["best"])
        self.log("judged", task=task["id"], passed=verdict.is_passed, worse=verdict.is_worse, reasons=verdict.reasons, untested=verdict.untested)
        return verdict, report

    def play_until_reported(self, what: str, should_do: List[str], focus: str, minutes: int, only_these: bool = False) -> Json:
        failures = 0
        while failures < MAX_FAILURES_IN_A_ROW:
            self.editor.ensure_up()
            self.editor.save()  # also ends a game that something left running
            built = "" if self.editor.has_unbuilt_code() else BUILT
            report = self.test(f"{what} {built}\nThe builder's words: {self.state.get('last_words', '')}", should_do, focus, minutes, only_these)
            if report:
                return report
            if turn_result.is_limit(self.test_problem):
                self.wait_for_limit("the Critic", 0.0)
                continue
            failures += 1
            self.pause(60)
        raise Stop("The Critic could not play the game several times in a row, so nothing can be confirmed. See the newest playtest folder.")

    @staticmethod
    def feedback(verdict: rules.Judgement, report: Json) -> str:
        findings = [f"- [{f.get('severity')}] {f.get('title')}: {f.get('actual', '')} Likely cause: {f.get('likely_cause', '')} Suggested: {f.get('recommended_fix', '')}"
                    for f in report.get("findings") or [] if f.get("severity") in ("blocker", "major")]
        return ("## Not accepted because\n" + "\n".join(f"- {r}" for r in [*verdict.reasons, *(f"Could not be confirmed: {u}" for u in verdict.untested)]) + "\n\n## What the Critic found\n" + "\n".join(findings)
                + f"\n\nScreenshots and measurements: {report.get('folder')}\nIf a finding is wrong, prove it in the running game and say so.")

    def accept(self, task: Json, report: Json, state: str, unconfirmed: List[str]) -> None:
        name = self.save_version(f"{state}: {task['title']}", task, report)
        self.note(task, state=state, version=name, unconfirmed=unconfirmed)

    def save_better(self, task: Json, report: Json) -> None:
        self.save_version(f"better, but not finished: {task['title']}", task, report)

    def save_version(self, label: str, task: Json, report: Json) -> str:
        """The version that the work goes back to from now on."""
        name = self.saved.take(label)
        before = self.state["best"]
        known = before.get("small", []) if before.get("task") == task["id"] else []  # an earlier task's were given to this builder
        best = {**rules.measure(report), "works": rules.still_works(report, before.get("works", [])), "snapshot": name, "task": task["id"],
                "small": rules.small_faults(report, known)}
        self.keep(best=best, has_unconfirmed_work=False, scores=[*self.state["scores"], best["score"]])
        self.log("version_saved", name=name, task=task["id"], score=best["score"], label=label)
        return name

    def give_up(self, task: Json, was_worse: bool, why: str, report: Json) -> None:
        """Three tries are enough. The rest of the game should not wait for one task, but a serious fault gets a task of its own."""
        if was_worse:
            self.go_back()
        repair = rules.repair_task(task, report) if report else {}
        self.keep(tasks=rules.after(rules.updated(self.state["tasks"], task["id"], state="open", open_because=why[:3000]), task["id"], repair))
        self.log("given_up", task=task["id"], repair=repair.get("done_when", []))

    def go_back(self, name: str = "") -> None:
        name = name or self.state["best"].get("snapshot") or self.state["first_version"]
        self.keep(doing=f"Going back to version {name}")
        if self.editor.is_open():
            self.editor.ensure_up()
            if self.editor.save():
                raise Stop(f"Version {name} could not be brought back, because Unreal has work that cannot be saved.")
            self.editor.close()
        change = self.saved.restore(name)
        self.log("went_back", name=name, restored=len(change.restored), set_aside=len(change.set_aside))
        self.keep(has_unconfirmed_work=False)
        problem = self.editor.start()
        if problem:
            raise Stop(f"Version {name} is back, but {problem}")

    def leave_a_good_version(self) -> str:
        """When the time ends in the middle of a task, the user should come back to a game that works."""
        good = self.state["best"].get("snapshot")
        if not good or not self.state.get("has_unconfirmed_work"):
            return ""
        self.close_builder()
        self.go_back(good)
        self.keep(tasks=[{**t, **FRESH} if t["state"] == "todo" else t for t in self.state["tasks"]])  # its work is gone, so it starts anew
        return f" The unfinished last task was saved as a version of its own, and the game is at the last good version, {good}."

    def return_to(self, name: str) -> None:
        """The user goes back by choice. What was done after that version is to do again."""
        self.go_back(name)
        tasks = [{**t, **FRESH, "version": ""} if t["state"] == "todo" or t.get("version", "") > name else t for t in self.state["tasks"]]
        self.keep(tasks=tasks, best=self.state["best"] if self.state["best"].get("snapshot") == name else {})

    # ---- The whole job ----
    def begin(self) -> None:
        self.editor.ensure_up()
        left = self.editor.save()
        if left:
            raise Stop(f"Save these in Unreal first: {', '.join(left[:10])}")
        self.keep(doing="Saving the version from before the work")
        root = store.playtests_dir(str(self.project))
        reports = [r for r in (store.read_json(root / n / "report.json", {}) for n in store.list_runs(root)[:5]) if rules.score(r)]
        first = self.saved.take("before the Producer")
        self.keep(first_version=first, best={**rules.measure(reports[0]), "snapshot": first} if reports else {},
                  scores=[rules.score(reports[0])] if reports else [])

    def finish_tasks(self) -> None:
        while task := rules.next_task(self.state["tasks"]):
            self.check_limits()
            self.work_on(task)

    def polish(self) -> None:
        """Plays the whole game, and improves it for as long as that helps."""
        full: List[float] = []
        while True:
            self.keep(doing="The Critic is playing the whole game")
            report = self.play_until_reported(
                f"The planned work is finished. The user's wish: {self.state['wish'][:1500]}", [],
                "The whole game from start to end, then your ideas for what would lift it", FULL_MINUTES)
            full.append(rules.score(report))
            self.keep(verdict=report.get("verdict"), full_scores=full, last_report=report.get("folder"))
            repairs = rules.polish_tasks(report, len(full))
            ideas = rules.idea_tasks(report, len(full), self.state["tasks"], rules.IDEAS_PER_ROUND)
            tasks = [*repairs[:rules.POLISH_PER_ROUND - len(ideas)], *ideas]
            if not tasks or not rules.should_polish(full, len(full) - 1):
                return
            self.keep(tasks=[*self.state["tasks"], *tasks])
            self.finish_tasks()

    def run(self) -> None:
        threading.Thread(target=self.watch_for_stop, daemon=True).start()
        if not self.state.get("first_version"):
            self.begin()
        if not self.state.get("tasks"):
            self.keep(doing="Planning")
            self.plan()
        self.finish_tasks()
        self.polish()

    def report(self, ending: str) -> None:
        marks = {"done": "Done", "open": "Not solved", "todo": "Not started"}
        lines = [f"# {self.state.get('title') or 'Your game'}", "", str(self.state.get("pitch", "")), "", f"**How it ended:** {ending}",
                 f"**The Critic's last verdict on the whole game:** {self.state.get('verdict') or 'not played in full'}",
                 f"**Scores over time:** {', '.join(str(s) for s in [*self.state['scores'], *self.state.get('full_scores', [])]) or 'none'}", "", "## Tasks", ""]
        if self.state.get("has_unconfirmed_work"):
            good = self.state["best"].get("snapshot") or self.state.get("first_version")
            lines[-2:-2] = [f"**Careful:** the project now holds work that the Critic has not confirmed. The last good version is {good}.", ""]
        for task in self.state.get("tasks") or []:
            lines.append(f"- **{marks[task['state']]}**: {task['title']}" + (f" (version {task['version']})" if task.get("version") else ""))
            lines += [f"  - Not confirmed by the Critic: {line}" for line in task.get("unconfirmed") or []]
        lines += ["", "## Versions you can go back to", "", "Ask the agent in SLOPYDEV to go back to one. The present state is saved first.", "", *(f"- {n}: {self.saved.load(n)['label']}" for n in self.saved.names())]
        (self.folder / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    for name in ("--folder", "--uproject", "--engine", "--url"):
        parser.add_argument(name, required=True)
    parser.add_argument("--go-back", default="", help="only bring this saved version back")
    args = parser.parse_args()
    folder, uproject = pathlib.Path(args.folder), pathlib.Path(args.uproject)
    editor = editor_tools.Editor(pathlib.Path(args.engine), uproject, args.url, lambda: False)
    producer = Producer(folder, editor, snapshots.Snapshots(uproject.parent))
    producer.keep(state="running", pid=os.getpid())
    state, ending = "done", "All planned work is finished."
    try:
        if args.go_back:
            producer.return_to(args.go_back)
            state, ending = "stopped", f"The project is back at version {args.go_back}."
        else:
            producer.run()
    except TimeUp as exc:
        state, ending = "stopped", str(exc)
        try:
            ending += producer.leave_a_good_version()
        except (Stop, editor_tools.EditorError, snapshots.SnapshotError, server.ToolError, OSError) as problem:
            ending += f" The last good version could not be brought back: {problem}"
    except Stop as exc:
        state, ending = "stopped", str(exc)
    except (editor_tools.EditorError, snapshots.SnapshotError, server.ToolError, acp.AgentError, OSError) as exc:
        state, ending = "failed", str(exc)
    except Exception as exc:  # the user comes back to an explanation, whatever went wrong
        state, ending = "failed", f"The Producer has a fault: {type(exc).__name__}: {exc}"
        raise
    finally:
        producer.close_builder()
        producer.keep(state=state, doing="", ending=ending)
        producer.report(ending)


if __name__ == "__main__":
    main()
