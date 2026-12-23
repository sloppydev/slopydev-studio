"""Saved versions of a project: nothing is lost on the way back."""

from __future__ import annotations

import os
import pathlib
import sys
from collections import namedtuple

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "Plugins" / "InfHeartUnreal" / "Content" / "Bridge"))
import slopydev_playbook as playbook  # noqa: E402
import slopydev_snapshots as snapshots  # noqa: E402


@pytest.fixture
def project(tmp_path: pathlib.Path) -> pathlib.Path:
    for name, text in {"game.uproject": "{}", "Content/Hero.uasset": "hero 1", "Content/Same.uasset": "same", "Saved/log.txt": "x"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    return tmp_path


def test_going_back_restores_changed_deleted_and_new_files(project: pathlib.Path) -> None:
    saved = snapshots.Snapshots(project)
    first = saved.take("good")
    (project / "Content/Hero.uasset").write_text("hero 2 broken")
    (project / "Content/Same.uasset").unlink()
    (project / "Content/New.uasset").write_text("new")

    change = saved.restore(first)

    assert (project / "Content/Hero.uasset").read_text() == "hero 1"
    assert (project / "Content/Same.uasset").read_text() == "same"
    assert not (project / "Content/New.uasset").exists()
    assert change.set_aside == ["Content/New.uasset"]
    assert [p.read_text() for p in saved.root.glob("set_aside/*/Content/New.uasset")] == ["new"]


def test_the_replaced_state_can_be_brought_back(project: pathlib.Path) -> None:
    saved = snapshots.Snapshots(project)
    first = saved.take("good")
    (project / "Content/Hero.uasset").write_text("hero 2")
    saved.restore(first)
    saved.restore(saved.names()[1])
    assert (project / "Content/Hero.uasset").read_text() == "hero 2"


def test_unchanged_files_are_not_stored_twice_and_saved_is_left_out(project: pathlib.Path) -> None:
    saved = snapshots.Snapshots(project)
    saved.take("one")
    before = sum(1 for p in saved.objects.rglob("*") if p.is_file())
    name = saved.take("two")
    assert sum(1 for p in saved.objects.rglob("*") if p.is_file()) == before == 3
    assert "Saved/log.txt" not in saved.load(name)["files"]


def test_an_incomplete_version_changes_nothing(project: pathlib.Path) -> None:
    saved = snapshots.Snapshots(project)
    name = saved.take("good")
    sha = saved.load(name)["files"]["Content/Hero.uasset"]["sha"]
    (saved.objects / sha[:2] / sha).unlink()
    (project / "Content/Hero.uasset").write_text("now")
    with pytest.raises(snapshots.SnapshotError, match="Nothing was changed"):
        saved.restore(name)
    assert (project / "Content/Hero.uasset").read_text() == "now"


def test_a_full_disk_is_refused(project: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(snapshots.shutil, "disk_usage", lambda _: usage(1, 1, 1))
    with pytest.raises(snapshots.SnapshotError, match="too full"):
        snapshots.Snapshots(project).take("good")


def test_direction_gives_the_targets_of_the_project(tmp_path: pathlib.Path) -> None:
    assert playbook.for_project(tmp_path) == ""
    playbook.save_direction(tmp_path, {"genres": ["Action"], "feelings": ["power", "wonder"], "references": ["God of War"]})
    text = playbook.for_project(tmp_path)
    assert "God of War" in text and "## Genre: action" in text and "## Feeling: wonder" in text and "## Genre: horror" not in text


@pytest.mark.parametrize("genres, feelings", [([], ["power"]), (["nonsense"], ["power"]), (["action"], ["power", "joy", "calm", "fear"])])
def test_an_unknown_direction_is_refused(tmp_path: pathlib.Path, genres: list, feelings: list) -> None:
    with pytest.raises(ValueError, match="Choose 1 to"):
        playbook.save_direction(tmp_path, {"genres": genres, "feelings": feelings})


def test_every_genre_and_feeling_has_content() -> None:
    for genre in playbook.genres():
        assert len(playbook.targets([genre], ["flow"])) > 500
    assert os.path.isfile(playbook.FOLDER / "CORE.md")


def test_restored_code_looks_new_to_the_compiler_and_assets_keep_their_time(project: pathlib.Path) -> None:
    for name in ("Hero.cpp", "Hero.uasset"):
        (project / name).write_text("old")
        os.utime(project / name, (1000, 1000))
    saved = snapshots.Snapshots(project)
    first = saved.take("good")
    for name in ("Hero.cpp", "Hero.uasset"):
        (project / name).write_text("newer")
    saved.restore(first)
    assert (project / "Hero.cpp").stat().st_mtime > 1000
    assert (project / "Hero.uasset").stat().st_mtime == 1000


def test_live_coding_leftovers_are_left_alone(project: pathlib.Path) -> None:
    patch = project / "Binaries/Win64/Mars.patch_0.exe"
    patch.parent.mkdir(parents=True)
    patch.write_text("1")
    saved = snapshots.Snapshots(project)
    name = saved.take("good")
    patch.write_text("2")
    change = saved.restore(name)
    assert patch.read_text() == "2" and change == snapshots.Change([], [])


@pytest.mark.skipif(os.name != "nt", reason="only Windows locks open files")
def test_a_held_file_is_named_and_the_second_try_finishes(project: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshots, "HELD_WAIT_S", 0.0)
    saved = snapshots.Snapshots(project)
    name = saved.take("good")
    hero = project / "Content/Hero.uasset"
    hero.write_text("changed")
    with hero.open("rb"), pytest.raises(snapshots.SnapshotError, match="go back to"):
        saved.restore(name)
    assert hero.read_text() == "changed"
    saved.restore(name)
    assert hero.read_text() == "hero 1"


def test_a_loaded_module_is_moved_out_of_the_way(project: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    saved = snapshots.Snapshots(project)
    name = saved.take("good")
    hero = project / "Content/Hero.uasset"
    hero.write_text("changed")
    real = os.replace

    def replace(source: object, target: object) -> None:
        if str(target) == str(hero) and hero.exists():
            raise PermissionError(5, "Access is denied")
        real(source, target)

    monkeypatch.setattr(snapshots.os, "replace", replace)
    saved.restore(name)
    assert hero.read_text() == "hero 1"
    assert [p.read_text() for p in saved.root.glob("set_aside/*/Content/Hero.uasset")] == ["changed"]
