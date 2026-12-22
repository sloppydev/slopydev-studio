"""Command line options of slopydev_comfyui_direct3d_worker.py."""

from __future__ import annotations

import argparse

import slopydev_direct3d_jobs as d3djobs


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="slopydev_comfyui_direct3d_worker")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_h = sub.add_parser("health")
    sp_h.add_argument("--url", default="")
    sp_h.add_argument("--check-colab", action="store_true", help="also ask Colab for the unit balance (a few seconds)")

    sp_c = sub.add_parser("set-config")
    sp_c.add_argument("--url", default="")
    sp_c.add_argument("--workflow-dir", default="")
    sp_c.add_argument("--vram-profile", default="")
    sp_c.add_argument("--base-generator", default="")
    sp_c.add_argument("--target-polycount", type=int, default=None)

    def add_job_options(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--out-dir", required=True)
        parser.add_argument("--url", default="")
        parser.add_argument("--timeout", type=float, default=d3djobs.DEFAULT_RUN_LIMIT_SEC,
                            help="seconds ComfyUI may work on the job; waiting in its queue does not count")
        parser.add_argument("--icm-run-id", default="")
        parser.add_argument("--texture", default="true")
        parser.add_argument("--texture-size", type=int, default=2048)
        parser.add_argument("--target-faces", type=int, default=-1)
        parser.add_argument("--mirror-back", default="true")
        parser.add_argument("--cancel-file", default="", help="the job is cancelled as soon as this file exists")

    def add_sculpt_options(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--vram-profile", default="")
        parser.add_argument("--watertight", default="true")
        parser.add_argument("--workflow", default="")
        parser.add_argument("--seed", type=int, default=-1)
        parser.add_argument("--run-on", default="", choices=["", "local", "colab"],
                            help="where to sculpt; empty follows the user's Colab checkbox")

    sp_s = sub.add_parser("single-view")
    sp_s.add_argument("--image", required=True)
    sp_s.add_argument("--clay-image", default="")
    sp_s.add_argument("--auto-grayscale-refiner", default="true")
    sp_s.add_argument("--asset-name", default="")
    sp_s.add_argument("--base-generator", default="")
    add_sculpt_options(sp_s)
    add_job_options(sp_s)

    sp_m = sub.add_parser("multi-view")
    for name in ("sheet", "front", "left", "right", "back"):
        sp_m.add_argument(f"--{name}", default="")
    sp_m.add_argument("--asset-name", default="Direct3DCharacter")
    add_sculpt_options(sp_m)
    add_job_options(sp_m)

    sp_f = sub.add_parser("fetch-job")
    sp_f.add_argument("--prompt-id", required=True, help='a ComfyUI prompt id, or "latest"')
    sp_f.add_argument("--asset-name", default="")
    add_job_options(sp_f)

    sp_x = sub.add_parser("cancel")
    sp_x.add_argument("--prompt-id", required=True)
    sp_x.add_argument("--url", default="")

    return p
