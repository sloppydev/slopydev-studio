"""Runs by itself when the editor starts."""

import unreal

try:
    import slopydev_mesh_guard

    slopydev_mesh_guard.install()
except Exception as exc:  # a failed guard must not stop the editor from starting
    unreal.log_error(f"SLOPYDEV could not start its mesh guard: {exc}")
