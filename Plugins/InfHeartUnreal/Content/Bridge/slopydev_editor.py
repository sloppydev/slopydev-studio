"""Starts, saves and closes the Unreal editor of one project, for work that goes on without a person."""

from __future__ import annotations

import json
import pathlib
import subprocess
import time
import urllib.parse
from typing import Any, Callable, List, Tuple

import slopydev_playtest_server as server

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
POLL_S = 5.0
START_TIMEOUT_S = 25 * 60
BUSY_TIMEOUT_S = 15 * 60
ANSWER_TIMEOUT_S = 60.0
LOG_TAIL_BYTES = 2 * 1024 * 1024
GRAPHICS_LOST = b"GPU crash detected"
CLOSE_TIMEOUT_S = 180
BUILD_TIMEOUT_S = 60 * 60
CODE = frozenset({".cpp", ".h", ".inl", ".cs"})
MAX_COMPILERS = 4
READ_BYTES = 16 * 1024 * 1024
CRITIC = "slopydev_playtest_toolset.PlaytestCritic"

FACTS = """
import json, os, unreal
s = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
w = s.get_editor_world()
project = unreal.Paths.convert_relative_path_to_full(unreal.Paths.get_project_file_path())
level = w.get_path_name().split(".")[0] if w else ""
json.dumps({"pid": os.getpid(), "level": level, "playing": bool(s.get_game_world()), "project": project})
"""
SAVE = """
import json, unreal
u = unreal.EditorLoadingAndSavingUtils
names = lambda: [p.get_name() for p in [*u.get_dirty_map_packages(), *u.get_dirty_content_packages()]]
if not any(n.startswith("/Temp/") for n in names()):
    u.save_dirty_packages(True, True)
json.dumps(names())
"""


class EditorError(RuntimeError):
    """Unreal could not do it. The message is for the user."""


def _is_running(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, creationflags=NO_WINDOW, check=False)
    return str(pid) in out.stdout


def end_crash_window(pid: int) -> None:
    """Closes the crash window of an Unreal that is gone, without sending anything. Its log stays in Saved/Crashes."""
    find = (f"Get-CimInstance Win32_Process -Filter \"Name='CrashReportClientEditor.exe'\" | Where-Object {{ $_.CommandLine -match '-MONITOR={int(pid)}\\b' }}"
            " | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
    subprocess.run(["powershell", "-NoProfile", "-Command", find], capture_output=True, creationflags=NO_WINDOW, check=False)


class Editor:
    def __init__(self, engine: pathlib.Path, uproject: pathlib.Path, url: str, is_stopped: Callable[[], bool]) -> None:
        self.engine, self.uproject, self.url, self.is_stopped = engine, uproject, url, is_stopped
        self.pid, self.level, self.built_at = 0, "", 0.0

    def python(self, code: str, timeout: float = server.relay.TOOL_TIMEOUT_S) -> Any:
        """Runs a script inside Unreal. The value of its last line is JSON."""
        said = server.Unreal.connect(self.url, timeout).value(
            server.PYTHON_TOOLSET, "execute_python", {"script": {"content": code, "language": "Python"}})
        try:
            return json.loads(said) if isinstance(said, str) else said
        except ValueError as exc:
            raise EditorError(f"Unreal gave an answer that could not be read: {str(said)[:300]}") from exc

    def answers(self) -> bool:
        try:
            facts = self.python(FACTS, ANSWER_TIMEOUT_S)
        except (OSError, server.ToolError, EditorError):
            return False
        if pathlib.Path(facts["project"]) != self.uproject.absolute():
            raise EditorError(f"Another project is open in Unreal: {facts['project']}. Close it first. Nothing in it was changed.")
        if self.pid and self.pid != int(facts["pid"]):
            end_crash_window(self.pid)
        self.pid = int(facts["pid"])
        self.level = facts["level"] or self.level
        return True

    def _wait(self, is_done: Callable[[], bool], seconds: float) -> bool:
        until = time.monotonic() + seconds
        while time.monotonic() < until and not self.is_stopped():
            if is_done():
                return True
            time.sleep(POLL_S)
        return False

    def is_open(self) -> bool:
        return self.answers() or bool(self.pid and _is_running(self.pid))

    def end_lost_graphics(self) -> bool:
        """After a failure of the graphics card Unreal waits behind a message for a click, for ever. Ends it. True when that was so."""
        log = self.uproject.parent / "Saved" / "Logs" / f"{self.uproject.stem}.log"
        try:
            with log.open("rb") as text:
                text.seek(max(0, log.stat().st_size - LOG_TAIL_BYTES))
                if GRAPHICS_LOST not in text.read():
                    return False
            written = log.stat().st_mtime
        except OSError:
            return False
        pid, began = self._own_process()
        if not pid or written < began:  # the log is from an Unreal that is gone
            return False
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=NO_WINDOW, check=False)
        time.sleep(POLL_S)
        return True

    def _own_process(self) -> Tuple[int, float]:
        """The Unreal that has this project open and when it began, also when somebody else started it."""
        find = ("Get-CimInstance Win32_Process -Filter \"Name='UnrealEditor.exe'\" | Where-Object { $_.CommandLine -like "
                f"'*{self.uproject.name}*' }} | ForEach-Object {{ \"$($_.ProcessId) $(([DateTimeOffset]$_.CreationDate).ToUnixTimeSeconds())\" }}")
        said = subprocess.run(["powershell", "-NoProfile", "-Command", find], capture_output=True, text=True, creationflags=NO_WINDOW, check=False).stdout.split()
        return (int(said[0]), float(said[1])) if len(said) >= 2 else (0, 0.0)

    def ensure_up(self) -> str:
        """Leaves Unreal running and answering. Returns what had to be done, or nothing."""
        if self.end_lost_graphics():
            return "The graphics card had failed, and Unreal was restarted. " + self.start()
        if self.answers():
            return ""
        if self.pid and _is_running(self.pid):
            if self._wait(lambda: self.answers() or not _is_running(self.pid), BUSY_TIMEOUT_S) and self.answers():
                return ""
            if self.is_stopped():
                raise EditorError("Stopped.")
            self._end_process()
            return "Unreal had frozen and was restarted. " + self.start()
        if self.pid:
            end_crash_window(self.pid)
        return "Unreal was closed or had crashed, and was started again. " + self.start()

    def command(self) -> List[str]:
        """Unreal keeps the address that this project had. Without that, a second open project could take it."""
        port = urllib.parse.urlsplit(self.url).port or 8000
        return [str(self.engine / "Engine/Binaries/Win64/UnrealEditor.exe"), str(self.uproject), "-AutoDeclinePackageRecovery",
                f"-ModelContextProtocolPort={port}"]

    def command_line(self) -> str:
        return subprocess.list2cmdline(self.command())

    def start(self) -> str:
        """Builds the project's own C++, starts Unreal and opens the level. Returns the build's errors, if any."""
        problem = self.build()
        level = self.level
        subprocess.Popen(self.command(),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=DETACHED, close_fds=True)
        if not self._wait(self.answers, START_TIMEOUT_S):
            raise EditorError("Unreal did not start." + (f" The build had failed:\n{problem}" if problem else ""))
        if level and level != self.level and not level.startswith("/Temp/"):
            self.python(f"import json, unreal\njson.dumps(bool(unreal.EditorLoadingAndSavingUtils.load_map({level!r})))")
        return problem

    def build(self) -> str:
        """Without this, C++ that was only live coded is gone after a restart."""
        project = self.uproject.parent
        if not (project / "Source").is_dir() and not any(project.glob("Plugins/*/Source")):
            return ""
        batch = self.engine / "Engine/Build/BatchFiles/Build.bat"
        target = next((p.name[:-len(".Target.cs")] for p in project.glob("Source/*Editor.Target.cs")), "UnrealEditor")
        self._warm_headers()
        done = subprocess.run([str(batch), target, "Win64", "Development", f"-Project={self.uproject}", "-WaitMutex", f"-MaxParallelActions={MAX_COMPILERS}"],
                              capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW, timeout=BUILD_TIMEOUT_S, check=False)
        if done.returncode == 0:
            self.built_at = time.time()
            return ""
        errors = [ln for ln in done.stdout.splitlines() if "error" in ln.lower()]
        return "The project's C++ does not build:\n" + "\n".join(errors[-15:] or done.stdout.splitlines()[-15:])

    def has_unbuilt_code(self) -> bool:
        """An open Unreal locks its modules, so code that was live coded is not in the files that the next start loads."""
        project = self.uproject.parent
        code = [p.stat().st_mtime for pattern in ("Source/**/*", "Plugins/*/Source/**/*") for p in project.glob(pattern) if p.suffix in CODE]
        modules = [p.stat().st_mtime for pattern in ("Binaries/Win64/*.dll", "Plugins/*/Binaries/Win64/*.dll") for p in project.glob(pattern)]
        return bool(code) and max(code) > max([self.built_at, *modules])

    def _warm_headers(self) -> None:
        """Compilers read the shared headers (GBs) in random order, which takes many minutes on a hard disk. In order it takes seconds."""
        for path in self.uproject.parent.glob("Intermediate/Build/Win64/**/SharedPCH*.pch"):
            with path.open("rb") as headers:
                while headers.read(READ_BYTES):
                    pass

    def save(self) -> List[str]:
        """Stops the game and saves everything. Returns what could not be saved."""
        unreal = server.Unreal.connect(self.url)
        if self.python(FACTS)["playing"]:
            unreal.value("EditorToolset.EditorAppToolset", "StopPIE", {})
            self._wait(lambda: not self.python(FACTS)["playing"], 60)
        return self.python(SAVE)

    def close(self) -> None:
        """Closes Unreal. Everything must be saved, because a question about it would wait for ever."""
        if not self.answers():
            return
        try:
            self.python("import json, unreal\nunreal.SystemLibrary.quit_editor()\njson.dumps(True)")
        except (OSError, server.ToolError, EditorError):
            pass  # it may close before it answers; the wait below decides
        if not self._wait(lambda: not _is_running(self.pid), CLOSE_TIMEOUT_S):
            self._end_process()

    def _end_process(self) -> None:
        subprocess.run(["taskkill", "/PID", str(self.pid), "/F"], capture_output=True, creationflags=NO_WINDOW, check=False)
        time.sleep(POLL_S)

    def critic(self, tool: str, arguments: Any) -> Any:
        said = server.Unreal.connect(self.url).value(CRITIC, tool, arguments)
        return json.loads(said) if isinstance(said, str) else said
