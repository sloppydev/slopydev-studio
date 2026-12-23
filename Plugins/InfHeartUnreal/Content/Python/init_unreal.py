"""Runs by itself when the editor starts."""

import unreal

try:
    import slopydev_mesh_guard

    slopydev_mesh_guard.install()
except Exception as exc:  # a failed guard must not stop the editor from starting
    unreal.log_error(f"SLOPYDEV could not start its mesh guard: {exc}")

try:
    import slopydev_playtest_toolset

    slopydev_playtest_toolset.install()
except Exception as exc:  # nor may a failed tester
    unreal.log_error(f"SLOPYDEV could not start its playtest critic: {exc}")

try:
    import slopydev_producer_toolset

    slopydev_producer_toolset.install()
except Exception as exc:
    unreal.log_error(f"SLOPYDEV could not start its Producer: {exc}")
