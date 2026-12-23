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
