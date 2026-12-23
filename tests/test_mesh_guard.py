"""A model without texture coordinates gets some before Unreal builds it, because Unreal crashes otherwise."""

from __future__ import annotations

import importlib
import pathlib
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PYTHON = ROOT / "Plugins/InfHeartUnreal/Content/Python"


class Mesh:
    def __init__(self, uv_sets: int, triangles: int = 8) -> None:
        self.uv_sets, self.triangles = uv_sets, triangles

    def get_triangle_count(self) -> int:
        return self.triangles


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    """A stand-in for the unreal module that notes how many UV sets each built mesh had."""
    built: list = []

    class NewAssets:
        @staticmethod
        def create_new_static_mesh_asset_from_mesh(mesh: Mesh, path: str) -> str:
            built.append(mesh.uv_sets)
            return path

        @staticmethod
        def create_new_static_mesh_asset_from_mesh_lods(meshes: list, path: str) -> str:
            built.extend(mesh.uv_sets for mesh in meshes)
            return path

        @staticmethod
        def create_unique_name() -> str:
            return "name"

    class Assets:
        @staticmethod
        def copy_mesh_to_static_mesh(from_dynamic_mesh: Mesh) -> None:
            built.append(from_dynamic_mesh.uv_sets)

    unreal = types.ModuleType("unreal")
    unreal.DynamicMesh, unreal.Array = Mesh, tuple
    unreal.GeometryScript_NewAssetUtils, unreal.GeometryScript_AssetUtils = NewAssets, Assets
    unreal.GeometryScript_MeshQueries = types.SimpleNamespace(get_num_uv_sets=lambda mesh: mesh.uv_sets)
    unreal.GeometryScript_UVs = types.SimpleNamespace(
        set_num_uv_sets=lambda mesh, count: setattr(mesh, "uv_sets", count), set_mesh_u_vs_from_box_projection=lambda *_: None)
    unreal.Transform = unreal.Rotator = unreal.GeometryScriptMeshSelection = lambda *_: None
    unreal.log_warning = lambda _: None
    monkeypatch.setitem(sys.modules, "unreal", unreal)
    monkeypatch.syspath_prepend(str(PYTHON))
    monkeypatch.delitem(sys.modules, "slopydev_mesh_guard", raising=False)
    guard = importlib.import_module("slopydev_mesh_guard")
    guard.install()
    yield types.SimpleNamespace(unreal=unreal, guard=guard, built=built)
    sys.modules.pop("slopydev_mesh_guard", None)


def test_a_mesh_without_uvs_gets_them_before_it_is_built(world: types.SimpleNamespace) -> None:
    path = world.unreal.GeometryScript_NewAssetUtils.create_new_static_mesh_asset_from_mesh(Mesh(0), "/Game/SM_Wreck")
    assert (path, world.built) == ("/Game/SM_Wreck", [1])


def test_named_and_listed_meshes_are_checked_too(world: types.SimpleNamespace) -> None:
    world.unreal.GeometryScript_AssetUtils.copy_mesh_to_static_mesh(from_dynamic_mesh=Mesh(0))
    world.unreal.GeometryScript_NewAssetUtils.create_new_static_mesh_asset_from_mesh_lods([Mesh(0), Mesh(2)], "/Game/SM")
    assert world.built == [1, 1, 2]


def test_a_mesh_with_uvs_and_an_empty_mesh_stay_as_they_are(world: types.SimpleNamespace) -> None:
    assert not world.guard.add_missing_uvs(Mesh(3))
    assert not world.guard.add_missing_uvs(Mesh(0, triangles=0))


def test_other_calls_pass_through_and_a_second_install_changes_nothing(world: types.SimpleNamespace) -> None:
    guarded = world.unreal.GeometryScript_NewAssetUtils
    world.guard.install()
    assert world.unreal.GeometryScript_NewAssetUtils is guarded
    assert guarded.create_unique_name() == "name"


def test_the_guard_starts_with_the_editor() -> None:
    assert "slopydev_mesh_guard.install()" in (PYTHON / "init_unreal.py").read_text(encoding="utf-8")


def test_agents_are_told_to_save_and_to_give_meshes_uvs() -> None:
    app = (ROOT / "Plugins/InfHeartUnreal/Content/WebUI/app.js").read_text(encoding="utf-8")
    rule = app[app.index("'[CRASH SAFETY RULE]'"):][:1500]
    assert "Save the level" in rule and "append_buffers_to_mesh" in rule
