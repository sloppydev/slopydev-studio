"""Keeps a model without texture coordinates from crashing Unreal.

Unreal 5.9 stops with "Assertion failed: NumUVs > 0" when a static mesh is made from a dynamic mesh that has
no UV set. append_buffers_to_mesh without UVs removes the UV sets of the whole mesh, so it is easy to hit.
install() puts a stand-in in front of the Geometry Script calls that write static meshes. It adds simple
box-projected UVs where a mesh has none, then passes the call on unchanged.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, List

import unreal

GUARDED_CALLS = {
    "GeometryScript_NewAssetUtils": (
        "create_new_static_mesh_asset_from_mesh",
        "create_new_static_mesh_asset_from_mesh_lods",
        "create_new_static_mesh_asset_from_mesh_lo_ds",
    ),
    "GeometryScript_AssetUtils": ("copy_mesh_to_static_mesh",),
}
BOX_SIZE_CM = 100.0


def add_missing_uvs(mesh: Any) -> bool:
    """Gives the mesh one UV set when it has none. Returns whether it had to."""
    if mesh.get_triangle_count() == 0 or unreal.GeometryScript_MeshQueries.get_num_uv_sets(mesh) > 0:
        return False
    uvs = unreal.GeometryScript_UVs
    uvs.set_num_uv_sets(mesh, 1)
    box = unreal.Transform([0, 0, 0], unreal.Rotator(0, 0, 0), [BOX_SIZE_CM] * 3)
    uvs.set_mesh_u_vs_from_box_projection(mesh, 0, box, unreal.GeometryScriptMeshSelection())
    unreal.log_warning("SLOPYDEV: a mesh had no UVs, which crashes Unreal. Simple box UVs were added.")
    return True


def meshes_in(values: Iterable[Any]) -> List[Any]:
    found: List[Any] = []
    for value in values:
        if isinstance(value, unreal.DynamicMesh):
            found.append(value)
        elif isinstance(value, (list, tuple, unreal.Array)):
            found.extend(item for item in value if isinstance(item, unreal.DynamicMesh))
    return found


class GuardedLibrary:
    """Stands in for one Geometry Script library and checks the meshes of the guarded calls."""

    def __init__(self, library: Any, guarded: Iterable[str]) -> None:
        self._library = library
        self._guarded = frozenset(guarded)

    def __getattr__(self, name: str) -> Any:
        call = getattr(self._library, name)
        return self._checked(call) if name in self._guarded else call

    def __dir__(self) -> List[str]:
        return dir(self._library)

    @staticmethod
    def _checked(call: Callable[..., Any]) -> Callable[..., Any]:
        def checked_call(*args: Any, **kwargs: Any) -> Any:
            for mesh in meshes_in([*args, *kwargs.values()]):
                add_missing_uvs(mesh)
            return call(*args, **kwargs)
        checked_call.__doc__ = call.__doc__
        return checked_call


def install() -> List[str]:
    """Guards every library that this engine has. Safe to call again. Returns the guarded names."""
    done: List[str] = []
    for name, calls in GUARDED_CALLS.items():
        library = getattr(unreal, name, None)
        if library is None:
            continue
        if not isinstance(library, GuardedLibrary):
            setattr(unreal, name, GuardedLibrary(library, calls))
        done.append(name)
    return done
