"""Unreal without a person: building first, and only when there is something to build."""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
from typing import Any, List

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "Plugins" / "InfHeartUnreal" / "Content" / "Bridge"))
import slopydev_editor as editor_tools  # noqa: E402
import slopydev_editor_address as address  # noqa: E402


@pytest.fixture
def editor(tmp_path: pathlib.Path) -> editor_tools.Editor:
    return editor_tools.Editor(tmp_path / "engine", tmp_path / "game.uproject", "http://127.0.0.1:1/mcp", lambda: False)


def answer(code: int, said: str, seen: List[Any]) -> Any:
    def run(command: List[str], **_: Any) -> subprocess.CompletedProcess:
        seen.append(command)
        return subprocess.CompletedProcess(command, code, said, "")
    return run


def test_a_project_without_code_is_not_built(editor: editor_tools.Editor, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: List[Any] = []
    monkeypatch.setattr(editor_tools.subprocess, "run", answer(0, "", seen))
    assert editor.build() == "" and seen == []


def test_the_errors_of_a_failed_build_are_told(editor: editor_tools.Editor, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    (tmp_path / "Plugins/Mars/Source").mkdir(parents=True)
    seen: List[Any] = []
    monkeypatch.setattr(editor_tools.subprocess, "run", answer(6, "Compiling\nHero.cpp(3): error C2065: no\nTotal", seen))
    assert "error C2065" in editor.build() and "UnrealEditor" in seen[0]


def test_unsaved_work_in_a_temporary_map_is_not_saved_by_force() -> None:
    assert editor_tools.SAVE.index('startswith("/Temp/")') < editor_tools.SAVE.index("save_dirty_packages")


def test_a_closed_unreal_does_not_answer(editor: editor_tools.Editor) -> None:
    assert editor.answers() is False


def test_scripts_end_with_a_value_because_unreal_does_not_return_what_is_printed() -> None:
    for script in (editor_tools.FACTS, editor_tools.SAVE):
        assert script.strip().splitlines()[-1].startswith("json.dumps(")


def test_code_newer_than_its_module_counts_as_unbuilt(editor: editor_tools.Editor, tmp_path: pathlib.Path) -> None:
    code, module = tmp_path / "Plugins/Mars/Source/Hero.cpp", tmp_path / "Plugins/Mars/Binaries/Win64/Mars.dll"
    for path, when in ((code, 2000), (module, 1000)):
        path.parent.mkdir(parents=True)
        path.write_text("x")
        os.utime(path, (when, when))
    assert editor.has_unbuilt_code()
    os.utime(module, (3000, 3000))
    assert not editor.has_unbuilt_code()


def test_another_open_project_is_never_touched(editor: editor_tools.Editor, monkeypatch: pytest.MonkeyPatch) -> None:
    facts = {"pid": 1, "level": "", "playing": False, "project": "C:/Work/Important.uproject"}
    monkeypatch.setattr(editor, "python", lambda code, timeout=0: facts)
    with pytest.raises(editor_tools.EditorError, match="Important.uproject"):
        editor.close()
    assert editor.pid == 0


def test_the_crash_window_of_a_gone_unreal_is_closed(editor: editor_tools.Editor, monkeypatch: pytest.MonkeyPatch) -> None:
    closed: list[int] = []
    monkeypatch.setattr(editor_tools, "end_crash_window", closed.append)
    facts = {"pid": 7, "level": "", "playing": False, "project": str(editor.uproject.absolute())}
    monkeypatch.setattr(editor, "python", lambda code, timeout=0: facts)
    assert editor.answers() and closed == []
    facts["pid"] = 8  # it crashed, and the builder started it again
    assert editor.answers() and editor.answers() and closed == [7]


def test_only_the_window_of_that_unreal_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    monkeypatch.setattr(editor_tools.subprocess, "run", lambda command, **_: ran.append(command))
    editor_tools.end_crash_window(3644)
    assert r"-MONITOR=3644\b" in ran[0][-1]


@pytest.mark.parametrize("log, own, is_ended", [
    ("LogD3D12RHI: Error: GPU crash detected:", (9, 0.0), True), ("all is well", (9, 0.0), False),
    ("GPU crash detected", (9, 9e12), False), ("GPU crash detected", (0, 0.0), False)])
def test_unreal_does_not_wait_for_a_click_after_the_graphics_failed(
        editor: editor_tools.Editor, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, log: str, own: tuple, is_ended: bool) -> None:
    folder, seen = tmp_path / "Saved" / "Logs", []
    folder.mkdir(parents=True)
    (folder / "game.log").write_text(log)
    monkeypatch.setattr(editor, "_own_process", lambda: own)
    monkeypatch.setattr(editor_tools, "POLL_S", 0)
    monkeypatch.setattr(editor_tools.subprocess, "run", answer(0, "", seen))
    assert editor.end_lost_graphics() is is_ended
    assert bool(seen) is is_ended


def test_whether_unreal_answers_is_known_within_a_minute(editor: editor_tools.Editor, monkeypatch: pytest.MonkeyPatch) -> None:
    waits: List[float] = []
    monkeypatch.setattr(editor_tools.server.Unreal, "connect", lambda url, timeout: waits.append(timeout) or (_ for _ in ()).throw(OSError("timed out")))
    assert not editor.answers() and waits == [editor_tools.ANSWER_TIMEOUT_S]


def test_unreal_is_started_on_the_address_that_the_producer_talks_to(tmp_path: pathlib.Path) -> None:
    editor = editor_tools.Editor(tmp_path, tmp_path / "game.uproject", "http://127.0.0.1:8015/mcp", lambda: False)
    assert "-ModelContextProtocolPort=8015" in editor.command() and "-ModelContextProtocolPort=8015" in editor.command_line()


def test_each_unreal_knows_its_own_address(tmp_path: pathlib.Path) -> None:
    (tmp_path / "ue59_12.json").write_text('{"mcp_url": "http://127.0.0.1:8001/mcp"}', encoding="utf-8")
    (tmp_path / "ue59_13.json").write_text("{broken", encoding="utf-8")
    assert address.own_url(12, tmp_path) == "http://127.0.0.1:8001/mcp"
    assert address.own_url(13, tmp_path) == address.own_url(14, tmp_path) == address.DEFAULT_URL


def test_the_critic_and_the_producer_use_the_address_of_their_own_unreal() -> None:
    python = pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/Python"
    for name in ("slopydev_playtest_toolset.py", "slopydev_producer_toolset.py"):
        text = (python / name).read_text(encoding="utf-8")
        assert "address.own_url()" in text and "8000" not in text
