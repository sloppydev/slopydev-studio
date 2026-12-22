"""Nothing in the repository may depend on one person's PC, and Claude must not start without safety checks."""

from __future__ import annotations

import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "Plugins/InfHeartUnreal/Content/Bridge"), str(ROOT / "mcp-bridge")]
import infheart_ue_bridge as bridge  # noqa: E402
import slopydev_error_log as error_log  # noqa: E402
import slopydev_provider_acp as acp  # noqa: E402

PRIVATE_PATH = re.compile(r"""[a-z]:[\\/]+(users[\\/]+[a-z0-9]|infounreal|new folder|unreal\b)""", re.IGNORECASE)


def test_no_file_names_a_private_folder() -> None:
    names = subprocess.check_output(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, text=True).splitlines()
    files = [ROOT / name for name in names if not name.endswith(".png") and (ROOT / name).is_file()]
    found = [str(f.relative_to(ROOT)) for f in files if PRIVATE_PATH.search(f.read_text(encoding="utf-8", errors="ignore"))]
    assert found == []


def test_engine_folder_can_be_set_by_hand(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INFHEART_UE_ENGINE_DIR", r"D:\Games\UE_5.9")
    assert bridge.find_engine_dir() == r"D:\Games\UE_5.9"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_projects_come_from_unreals_recent_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, encoding: str
) -> None:
    game = tmp_path / "games" / "MyGame"
    game.mkdir(parents=True)
    (game / "MyGame.uproject").write_text("{}")
    config = tmp_path / "UnrealEngine/5.9/Saved/Config/WindowsEditor"
    config.mkdir(parents=True)
    line = f'RecentlyOpenedProjectFiles=(ProjectName="{(game / "MyGame.uproject").as_posix()}",LastOpenTime=2026.12.22-10.19.22)'
    (config / "EditorSettings.ini").write_text(line, encoding=encoding)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(pathlib.Path, "home", lambda: tmp_path)

    assert error_log.discover_ue_projects() == [game.resolve()]


def test_grok_approves_everything_only_in_full_auto() -> None:
    source = pathlib.Path(acp.__file__).read_text(encoding="utf-8")
    assert re.findall(r'if self\.current_mode (.+?):.*\n\s+cmd\.append\("--always-approve"\)', source) == ['== "bypassPermissions"']


def test_claude_starts_with_its_safety_check_on() -> None:
    source = pathlib.Path(acp.__file__).read_text(encoding="utf-8")
    assert re.findall(r'self\.current_mode = "(\w+)"', source) == ["auto", "auto", "auto"]
