#!/usr/bin/env python3
"""
SLOPYDEV Local Direct3D-V3 1.1 (ComfyUI) worker (v2.5)
======================================================
Command line entry point the Unreal plugin runs. Prints one JSON object per line; the last line is
the result. See slopydev_direct3d_graph.py for the workflow logic, slopydev_direct3d_jobs.py for
the ComfyUI side, slopydev_direct3d_images.py for the reference pictures and slopydev_direct3d_colab.py
for running on a rented Google Colab machine instead of this PC.

  health       is ComfyUI ready, which generators and views really work on this machine; can Colab be used
  set-config   save settings (%LOCALAPPDATA%/SlopyDev/direct3d_config.json)
  single-view  one front picture -> sculpt -> textured game mesh
  multi-view   a Front|Left|Back|Right sheet, or four pictures -> sculpt -> textured game mesh
  fetch-job    pick up a job by prompt id, or "latest"
  cancel       cancel one job, queued or running
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import re
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Force UTF-8 on stdio so Windows cp1252 ("charmap") never crashes or corrupts Unicode
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import slopydev_direct3d_colab as d3dcolab  # noqa: E402
import slopydev_direct3d_graph as d3dgraph  # noqa: E402
import slopydev_direct3d_jobs as d3djobs  # noqa: E402
from slopydev_direct3d_cli import build_parser  # noqa: E402
from slopydev_direct3d_images import (  # noqa: E402
    Image, create_grayscale_refiner_image, detect_sheet_boxes, stitch_four_view_sheet, without_transparency,
)
from slopydev_direct3d_jobs import (  # noqa: E402
    OUTPUT_PREFIX, FinishOptions, JobError, comfy_http_json, comfy_upload_image, emit_event, sanitize_name,
)


DEFAULT_COMFYUI_URL = "http://127.0.0.1:8188"
WORKFLOW_FILENAMES = {
    "single_full": "direct3d11_single_full_api.json",
    "single_lowvram": "direct3d11_single_lowvram_api.json",
    "multiview": "direct3d11_multiview_api.json",
    "grey_clay": "direct3d11_grey_clay_api.json",
    "native": "direct3d11_native_api.json",
}

NODE_GROUPS = {
    "builtin_direct3d": [
        "Direct3DV3Conditioning",
        "Direct3DV3UpsampleStage",
        "Direct3DV3Decode",
        "SaveGLB",
        "RemeshMesh",
        "DecimateMesh",
    ],
    "mostaadtech_direct3d": [
        "Direct3DV3_11_Refine",
        "Direct3DV3_11_RefineMultiview",
    ],
    "ve_shape": [
        "VecShapeModelLoader",
        "VecShapeSampler",
        "VecShapeDecode",
    ],
    "pixal3d": [
        "Pixal3DConditioning",
        "Pixal3DMultiViewConditioning",
    ],
    "trellis2": [
        "Trellis2Conditioning",
        "Trellis2ShapeStage",
    ],
    "wtivo_watertight": [
        "WTiVoNativeMeshToMesh",
    ],
    "ultratex": [
        "UTXFastSurfaceTextureBaker",
    ],
    "grey_clay_qwen": [
        "TextEncodeQwenImage21",
    ],
}


# ---------------------------------------------------------------------------
# Helpers & Configuration
# ---------------------------------------------------------------------------

def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def config_path() -> pathlib.Path:
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return pathlib.Path(local) / "SlopyDev" / "direct3d_config.json"


def default_workflow_dir() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parent / "workflows"


def is_bundled_workflow_dir(path: str) -> bool:
    """True for any copy of the plugin's own folder. Installing the plugin replaces that folder."""
    normal = str(path).replace("\\", "/").rstrip("/").lower()
    return normal.endswith("infheartunreal/content/bridge/workflows")


def load_config() -> Dict[str, Any]:
    cfg: Dict[str, Any] = {
        "comfyui_url": os.environ.get("SLOPYDEV_COMFYUI_URL") or DEFAULT_COMFYUI_URL,
        "workflow_dir": str(default_workflow_dir()),
        "comfyui_output_dir": "",
        "default_vram_profile": "full_quality_bf16",
        "default_base_generator": "trellis2",
        "always_use_direct3d": False,
        "colab_in_pipeline": False,
        "colab_fallback_local": True,
        "colab_gpu": d3dcolab.DEFAULT_GPU,
        "default_target_polycount": 25000,
        "workflows": {},
    }
    p = config_path()
    if p.is_file():
        try:
            saved = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update({k: v for k, v in saved.items() if v is not None})
        except Exception:
            pass
    if not cfg.get("workflow_dir") or is_bundled_workflow_dir(cfg["workflow_dir"]):
        cfg["workflow_dir"] = str(default_workflow_dir())
    url = str(cfg.get("comfyui_url") or DEFAULT_COMFYUI_URL).strip().rstrip("/")
    if not url.startswith("http://") and not url.startswith("https://"):
        url = "http://" + url
    cfg["comfyui_url"] = url
    return cfg


def save_config(updates: Dict[str, Any]) -> Dict[str, Any]:
    cfg = load_config()
    for k, v in updates.items():
        if v is None:
            continue
        if k == "comfyui_url":
            u = str(v).strip().rstrip("/")
            if u:
                if not u.startswith("http://") and not u.startswith("https://"):
                    u = "http://" + u
                cfg["comfyui_url"] = u
        elif k == "workflows" and isinstance(v, dict):
            cur = cfg.get("workflows") if isinstance(cfg.get("workflows"), dict) else {}
            cur.update(v)
            cfg["workflows"] = cur
        elif str(v).strip() != "" or isinstance(v, (int, bool)):
            cfg[k] = v
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    # The plugin's own folder is found on its own; a stored path to it goes stale on the next install.
    stored = {k: v for k, v in cfg.items() if k != "workflow_dir" or not is_bundled_workflow_dir(str(v))}
    partial = p.with_name(p.name + ".part")
    partial.write_text(json.dumps(stored, indent=2), encoding="utf-8")
    partial.replace(p)
    return cfg


def discover_workflow_files(cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    search_dirs: List[pathlib.Path] = []
    if cfg.get("workflow_dir"):
        search_dirs.append(pathlib.Path(cfg["workflow_dir"]))
    search_dirs.append(default_workflow_dir())
    # Also check workspace _reference/comfyui-workflows and ComfyUI user workflows if present
    docs_wf = pathlib.Path(os.path.expanduser("~")) / "Documents" / "ComfyUI" / "user" / "default" / "workflows" / "PixelArtistry_Direct3D11"
    search_dirs.append(docs_wf)

    overrides = cfg.get("workflows") if isinstance(cfg.get("workflows"), dict) else {}
    out: Dict[str, Dict[str, Any]] = {}

    for key, fname in WORKFLOW_FILENAMES.items():
        found_path: Optional[pathlib.Path] = None
        if key in overrides and overrides[key]:
            cand = pathlib.Path(str(overrides[key]))
            if cand.is_file():
                found_path = cand
        if found_path is None:
            for d in search_dirs:
                cand = d / fname
                if cand.is_file():
                    found_path = cand
                    break

        info: Dict[str, Any] = {
            "expected": fname,
            "exists": found_path is not None,
            "path": str(found_path) if found_path else "",
            "format": "missing",
            "nodeCount": 0,
            "classTypes": [],
        }
        if found_path is not None:
            try:
                raw = json.loads(found_path.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict) and isinstance(raw.get("nodes"), list):
                    info["format"] = "ui_graph_needs_api_export"
                    info["nodeCount"] = len(raw["nodes"])
                elif isinstance(raw, dict) and any(isinstance(v, dict) and "class_type" in v for v in raw.values()):
                    info["format"] = "api"
                    cts = sorted({str(v["class_type"]) for v in raw.values() if isinstance(v, dict) and v.get("class_type")})
                    info["nodeCount"] = len(raw)
                    info["classTypes"] = cts
                else:
                    info["format"] = "unknown"
            except Exception as exc:
                info["format"] = f"invalid_json:{exc}"
        out[key] = info
    return out


# ---------------------------------------------------------------------------
# Health Check
# ---------------------------------------------------------------------------

def probe_single_view(cfg: Dict[str, Any], report: Dict[str, Any], obj_info: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """(generators that would really run, model files missing for the default one)."""
    path, _err = pick_workflow_path(cfg, report, ["single_full", "single_lowvram", "native"])
    graph, _err = load_api_workflow(path) if path else (None, "")
    if graph is None:
        return [], []
    usable: List[str] = []
    missing_by_generator: Dict[str, List[str]] = {}
    for name in d3dgraph.GENERATOR_NODES:
        patched = d3dgraph.patch_sculpt_graph(graph, color_ref="x", clay_ref="x", base_generator=name)
        if patched.base_generator != name:
            continue
        missing_by_generator[name] = d3dgraph.missing_models(patched.graph, obj_info)
        if not missing_by_generator[name]:
            usable.append(name)
    return usable, [] if usable else sorted({m for names in missing_by_generator.values() for m in names})


def probe_multi_view(cfg: Dict[str, Any], report: Dict[str, Any], obj_info: Dict[str, Any]) -> List[str]:
    path, _err = pick_workflow_path(cfg, report, ["multiview", "native"])
    graph, _err = load_api_workflow(path) if path else (None, "")
    if graph is None:
        return []
    return d3dgraph.missing_models(d3dgraph.patch_sculpt_graph(graph, sheet_ref="x").graph, obj_info)


def build_health_report(url_override: Optional[str] = None) -> Dict[str, Any]:
    cfg = load_config()
    base_url = (url_override or cfg["comfyui_url"]).strip().rstrip("/")
    if not base_url.startswith("http://") and not base_url.startswith("https://"):
        base_url = "http://" + base_url

    workflows = discover_workflow_files(cfg)
    report: Dict[str, Any] = {
        "ok": True,
        "provider": "local_comfyui_direct3d",
        "comfyuiUrl": base_url,
        "workflowDir": cfg.get("workflow_dir") or str(default_workflow_dir()),
        "defaultVramProfile": cfg.get("default_vram_profile") or "full_quality_bf16",
        "defaultBaseGenerator": d3dgraph.normalize_generator(cfg.get("default_base_generator") or ""),
        "alwaysUseDirect3D": _parse_bool(cfg.get("always_use_direct3d")),
        "colab": d3dcolab.describe_settings(cfg),
        "availableGenerators": [],
        "canTexture": False,
        "missingModels": [],
        "defaultTargetPolycount": int(cfg.get("default_target_polycount") or 25000),
        "reachable": False,
        "readyForSingleView": False,
        "readyForMultiView": False,
        "comfyVersion": "",
        "gpuName": "",
        "vramTotalGb": 0.0,
        "vramFreeGb": 0.0,
        "ramTotalGb": 0.0,
        "nodeCount": 0,
        "capabilities": {},
        "missingNodes": [],
        "workflows": workflows,
        "error": "",
        "guidance": [],
    }

    code_stats, stats, err_stats = comfy_http_json(base_url, "/system_stats", timeout=4.0)
    if code_stats != 200 or not isinstance(stats, dict):
        report["error"] = f"ComfyUI not reachable at {base_url} ({err_stats or 'connection refused'})."
        report["guidance"] = [
            f"Start ComfyUI (>= 0.49.0) listening on {base_url} (avoid port 8000 to prevent colliding with UE 5.9 MCP).",
            "Do not switch to another 3D provider on your own: ask the user to start ComfyUI.",
            "Install Direct3D-V3 1.1 nodes & models via pixelartistry/PixelArtistry-Direct3D-V3-1.1 (Install-Direct3D-V3-1.1.bat).",
            f"Export API workflow JSON files via ComfyUI Dev Mode -> Workflow -> Export (API) into {report['workflowDir']}.",
        ]
        return report

    report["reachable"] = True
    sys_info = stats.get("system") or {}
    report["comfyVersion"] = str(sys_info.get("comfyui_version") or "")
    ram_total = float(sys_info.get("ram_total") or 0)
    if ram_total > 0:
        report["ramTotalGb"] = round(ram_total / (1024 ** 3), 1)

    devices = stats.get("devices") or []
    if devices and isinstance(devices[0], dict):
        d0 = devices[0]
        report["gpuName"] = str(d0.get("name") or "")
        if d0.get("vram_total"):
            report["vramTotalGb"] = round(float(d0["vram_total"]) / (1024 ** 3), 1)
        if d0.get("vram_free"):
            report["vramFreeGb"] = round(float(d0["vram_free"]) / (1024 ** 3), 1)

    code_obj, obj_info, err_obj = comfy_http_json(base_url, "/object_info", timeout=12.0)
    if code_obj != 200 or not isinstance(obj_info, dict):
        report["error"] = f"ComfyUI reached at {base_url}, but /object_info failed: {err_obj}"
        return report

    installed_nodes = set(obj_info.keys())
    report["nodeCount"] = len(installed_nodes)

    caps: Dict[str, Dict[str, Any]] = {}
    all_missing: List[str] = []
    for grp, req_nodes in NODE_GROUPS.items():
        present = [n for n in req_nodes if n in installed_nodes]
        missing = [n for n in req_nodes if n not in installed_nodes]
        caps[grp] = {
            "installed": len(missing) == 0,
            "partial": len(present) > 0 and len(missing) > 0,
            "present": present,
            "missing": missing,
        }
        if grp in ("builtin_direct3d", "pixal3d"):
            all_missing.extend(missing)

    if not caps["builtin_direct3d"]["installed"]:
        all_missing.extend(caps["mostaadtech_direct3d"]["missing"])

    report["capabilities"] = caps
    report["missingNodes"] = sorted(set(all_missing))

    # Validate each discovered API workflow against live /object_info
    for wf_key, wf_meta in workflows.items():
        if wf_meta.get("format") == "api":
            missing_in_wf = [ct for ct in wf_meta.get("classTypes", []) if ct not in installed_nodes]
            wf_meta["missingNodes"] = missing_in_wf
            wf_meta["validOnServer"] = len(missing_in_wf) == 0
        else:
            wf_meta["missingNodes"] = []
            wf_meta["validOnServer"] = False

    has_single_wf = any(
        workflows[k].get("validOnServer") for k in ("single_full", "single_lowvram", "native")
    )
    has_multi_wf = any(
        workflows[k].get("validOnServer") for k in ("multiview", "native")
    )
    has_direct3d_core = caps["builtin_direct3d"]["installed"] or caps["mostaadtech_direct3d"]["installed"]

    generators, single_missing = probe_single_view(cfg, report, obj_info)
    multi_missing = probe_multi_view(cfg, report, obj_info)
    report["availableGenerators"] = generators
    report["missingModels"] = sorted(set(single_missing) | set(multi_missing))
    report["canTexture"] = all(node in installed_nodes for node in d3dgraph.FINISH_NODES)
    report["readyForSingleView"] = bool(has_direct3d_core and has_single_wf and generators)
    report["readyForMultiView"] = bool(
        has_direct3d_core and caps["pixal3d"]["installed"] and has_multi_wf and not multi_missing)

    guidance: List[str] = []
    if report["missingModels"]:
        guidance.append("Model files missing in ComfyUI: " + ", ".join(report["missingModels"])
                        + ". Run Install-Direct3D-V3-1.1.bat to download them.")
    if not report["canTexture"]:
        guidance.append("This ComfyUI has no mesh baking nodes, so meshes arrive without textures. Update ComfyUI to 0.49.0 or newer.")
    if Image is None:
        guidance.append(f"Pillow is missing in {sys.executable}: 4-view sheets and the automatic grey refiner need it (python -m pip install pillow).")
    if not has_direct3d_core:
        guidance.append("Direct3D-V3 1.1 nodes missing in ComfyUI. Update ComfyUI to >= 0.49.0 and run Install-Direct3D-V3-1.1.bat.")
    if not has_single_wf:
        guidance.append(
            f"Export API JSON workflows (direct3d11_single_full_api.json / direct3d11_single_lowvram_api.json) via ComfyUI Dev Mode -> Workflow -> Export (API) into {report['workflowDir']}."
        )
    if not has_multi_wf:
        guidance.append(
            f"Export direct3d11_multiview_api.json (from PixelArtistry_Direct3D11_02_Pixal3D_MultiView.json) into {report['workflowDir']} for 4-view character sheets."
        )
    if report["ramTotalGb"] and report["ramTotalGb"] < 40.0:
        guidance.append(
            f"Detected {report['ramTotalGb']} GB RAM: for 4-view Pixal3D MultiView, ensure a 40+ GB Windows pagefile or use 1024 detail / Low VRAM mode."
        )
    report["guidance"] = guidance
    return report


# ---------------------------------------------------------------------------
# API Workflow Files
# ---------------------------------------------------------------------------

def load_api_workflow(wf_path: pathlib.Path) -> Tuple[Optional[Dict[str, Any]], str]:
    if not wf_path.is_file():
        return None, f"API workflow JSON not found: {wf_path}"
    try:
        raw = json.loads(wf_path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return None, f"Failed parsing workflow JSON {wf_path}: {exc}"
    if isinstance(raw, dict) and isinstance(raw.get("nodes"), list):
        return None, (
            f"{wf_path.name} is a ComfyUI UI graph file (not API format). "
            "Open it in ComfyUI with Dev Mode Options enabled and click Workflow -> Export (API)."
        )
    if not isinstance(raw, dict) or not any(isinstance(v, dict) and "class_type" in v for v in raw.values()):
        return None, f"{wf_path.name} is not a valid ComfyUI API prompt JSON."
    return raw, ""


# ---------------------------------------------------------------------------
# ICM STATUS.md State Writer (Optional, Safe No-Op If Not In ICM Run)
# ---------------------------------------------------------------------------

def update_icm_run_state(
    icm_run_id: str,
    stage_status: str,
    prompt_id: str = "",
    note: str = "",
    manifest: Optional[Dict[str, Any]] = None,
) -> None:
    if not icm_run_id:
        return
    # Locate repo runs/ folder (walk up from Bridge script or check cwd)
    candidates = [
        pathlib.Path.cwd() / "runs" / icm_run_id,
        pathlib.Path(__file__).resolve().parents[4] / "runs" / icm_run_id,
    ]
    run_dir = next((c for c in candidates if c.is_dir()), None)
    if run_dir is None:
        return

    stage_dir = run_dir / "02_tripo_generate"
    stage_dir.mkdir(parents=True, exist_ok=True)
    if manifest is not None:
        try:
            (stage_dir / "direct3d_job.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        except Exception:
            pass

    status_file = run_dir / "STATUS.md"
    if not status_file.is_file():
        return
    try:
        txt = status_file.read_text(encoding="utf-8")
        if prompt_id:
            if re.search(r"^comfyui_prompt_id:", txt, re.M):
                txt = re.sub(r"^comfyui_prompt_id:.*$", f'comfyui_prompt_id: "{prompt_id}"', txt, count=1, flags=re.M)
            elif re.search(r"^tripo_task_id:", txt, re.M):
                txt = re.sub(r"^(tripo_task_id:.*)$", f'\\1\ncomfyui_prompt_id: "{prompt_id}"', txt, count=1, flags=re.M)
        if stage_status:
            txt = re.sub(r"^status:.*$", f"status: {stage_status}", txt, count=1, flags=re.M)
        if note:
            txt = txt.rstrip() + f"\n- [{utc_now_iso()}] local_comfyui_direct3d: {note}\n"
        status_file.write_text(txt, encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Subcommand Handlers
# ---------------------------------------------------------------------------

def cmd_health(args: argparse.Namespace) -> int:
    report = build_health_report(url_override=args.url)
    if args.check_colab or report["colab"]["inPipeline"]:
        report = {**report, "colab": {**report["colab"], **d3dcolab.colab_status(load_config())}}
    if report["colab"]["inPipeline"]:
        where = "is ready, so jobs run there and ComfyUI on this PC is only the fallback" if report["colab"]["ready"] else "cannot be used now"
        report = {**report, "guidance": [f"The user switched on Google Colab for this pipeline. Colab {where}. {report['colab']['detail']}",
                                         *report["guidance"]]}
    emit_event(report)
    return 0


def cmd_set_config(args: argparse.Namespace) -> int:
    raw = sys.stdin.read().strip()
    updates: Dict[str, Any] = {}
    if raw.startswith("{"):
        try:
            updates = json.loads(raw)
        except Exception:
            updates = {}
    if args.url:
        updates["comfyui_url"] = args.url
    if args.workflow_dir:
        updates["workflow_dir"] = args.workflow_dir
    if args.vram_profile:
        updates["default_vram_profile"] = args.vram_profile
    if args.base_generator:
        updates["default_base_generator"] = args.base_generator
    if args.target_polycount is not None:
        updates["default_target_polycount"] = int(args.target_polycount)
    save_config(updates)
    emit_event(build_health_report())
    return 0


def pick_workflow_path(cfg: Dict[str, Any], health: Dict[str, Any], preferred_keys: List[str], explicit_path: str = "") -> Tuple[Optional[pathlib.Path], str]:
    if explicit_path:
        p = pathlib.Path(explicit_path)
        if p.is_file():
            return p, ""
        return None, f"Specified workflow file does not exist: {explicit_path}"

    wfs = health.get("workflows") or {}
    for k in preferred_keys:
        meta = wfs.get(k) or {}
        if meta.get("validOnServer") and meta.get("path"):
            return pathlib.Path(meta["path"]), ""
    for k in preferred_keys:
        meta = wfs.get(k) or {}
        if meta.get("exists") and meta.get("path"):
            if meta.get("format") != "api":
                return None, (
                    f"Workflow '{meta.get('expected')}' is in ComfyUI UI graph format, not API format. "
                    "Export it via ComfyUI Dev Mode -> Workflow -> Export (API)."
                )
            miss = meta.get("missingNodes") or []
            return None, f"Workflow '{meta.get('expected')}' requires missing ComfyUI nodes: {', '.join(miss[:8])}."
    expected = ", ".join(WORKFLOW_FILENAMES[k] for k in preferred_keys if k in WORKFLOW_FILENAMES)
    return None, (
        f"No exported ComfyUI API workflow JSON found in {health.get('workflowDir')}. "
        f"Export one of [{expected}] via ComfyUI Dev Mode -> Workflow -> Export (API)."
    )


def run_sculpt_job(
    args: argparse.Namespace,
    cfg: Dict[str, Any],
    base_url: str,
    patched: d3dgraph.PatchedGraph,
    asset_name: str,
    extra_warnings: Sequence[str] = (),
) -> Dict[str, Any]:
    """Submits the sculpt, waits for it, then textures it. Returns the result event."""
    for warning in (*patched.warnings, *extra_warnings):
        emit_event({"event": "progress", "status": "preparing", "progress": 5, "stage": f"Note: {warning}"})

    def on_queued(prompt_id: str) -> None:
        emit_event({"event": "progress", "prompt_id": prompt_id, "status": "queued", "progress": 6,
                    "stage": f"Queued in ComfyUI (prompt {prompt_id[:8]})..."})
        update_icm_run_state(
            args.icm_run_id, stage_status="in_progress", prompt_id=prompt_id,
            note=f"Queued Direct3D-V3 1.1 prompt_id={prompt_id}",
            manifest={"prompt_id": prompt_id, "asset_name": asset_name, "status": "queued", "queued_utc": utc_now_iso()})

    prompt_id, entry = d3djobs.run_prompt(
        base_url, patched.graph, 6, 84, "Sculpting", float(args.timeout), on_queued)
    result = finish_and_record(args, cfg, base_url, prompt_id, entry, asset_name)
    return {
        **result,
        "warnings": [*patched.warnings, *extra_warnings, *result.get("warnings", [])],
        "base_generator_used": patched.base_generator,
        "detail_resolution": patched.final_resolution,
    }


def resolve_target_faces(requested: int, cfg: Dict[str, Any]) -> int:
    """-1 = the saved default. 0 = as detailed as Unreal can import safely."""
    if requested >= 0:
        return requested
    try:
        return max(0, int(cfg.get("default_target_polycount") or 0))
    except (TypeError, ValueError):
        return 25000


def finish_and_record(
    args: argparse.Namespace, cfg: Dict[str, Any], base_url: str, prompt_id: str, entry: Dict[str, Any], asset_name: str,
) -> Dict[str, Any]:
    target_faces = resolve_target_faces(args.target_faces, cfg)
    options = FinishOptions(
        enabled=_parse_bool(args.texture), target_faces=target_faces,
        texture_size=int(args.texture_size), mirror_back=_parse_bool(args.mirror_back))
    result = d3djobs.collect_result(
        base_url, prompt_id, entry, pathlib.Path(args.out_dir) / prompt_id, asset_name, options,
        str(cfg.get("comfyui_output_dir") or ""))
    result = {**result, "target_faces": target_faces}
    model = pathlib.Path(result["model_path"])
    update_icm_run_state(
        args.icm_run_id, stage_status="in_progress", prompt_id=prompt_id,
        note=f"Downloaded {model.name} ({result['triangles']} triangles, textured={result['textured']})", manifest=result)
    return result


def ready_server(args: argparse.Namespace) -> Tuple[Dict[str, Any], str, Dict[str, Any]]:
    cfg = load_config()
    base_url = (args.url or cfg["comfyui_url"]).rstrip("/")
    health = build_health_report(url_override=base_url)
    if not health.get("reachable"):
        raise JobError(str(health.get("error") or "ComfyUI is offline.")
                       + " Ask the user to start ComfyUI, then queue the job again.")
    return cfg, base_url, health


def load_workflow_for(cfg: Dict[str, Any], health: Dict[str, Any], keys: List[str], explicit: str) -> Dict[str, Any]:
    path, error = pick_workflow_path(cfg, health, keys, explicit_path=explicit)
    graph: Optional[Dict[str, Any]] = None
    if path is not None:
        graph, error = load_api_workflow(path)
    if graph is None:
        raise JobError(error)
    return graph


def upload_or_fail(base_url: str, path: pathlib.Path) -> str:
    ok, ref, error = comfy_upload_image(base_url, path)
    if not ok:
        raise JobError(error)
    return ref


def cmd_single_view(args: argparse.Namespace) -> Dict[str, Any]:
    src_img = pathlib.Path(args.image)
    if not src_img.is_file():
        raise JobError(f"Source image not found: {src_img}")
    if args.clay_image and not pathlib.Path(args.clay_image).is_file():
        raise JobError(f"Clay refiner image not found: {args.clay_image}")
    cfg, base_url, health = ready_server(args)
    vram = (args.vram_profile or cfg.get("default_vram_profile") or "full_quality_bf16").lower()
    keys = ["single_full", "single_lowvram", "native"]
    graph = load_workflow_for(cfg, health, ["single_lowvram", *keys] if "low" in vram else keys, args.workflow)

    asset_name = sanitize_name(args.asset_name or src_img.stem, "Direct3DAsset")
    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    emit_event({"event": "progress", "status": "uploading", "progress": 2, "stage": f"Uploading {src_img.name} to ComfyUI..."})
    color_ref = upload_or_fail(base_url, without_transparency(src_img, out_dir))
    clay_ref, notes = color_ref, []
    if args.clay_image:
        clay_ref = upload_or_fail(base_url, without_transparency(pathlib.Path(args.clay_image), out_dir))
    elif _parse_bool(args.auto_grayscale_refiner):
        if Image is None:
            notes.append("Pillow is missing, so the colour picture was used as the refiner instead of a grey one.")
        else:
            clay_ref = upload_or_fail(base_url, create_grayscale_refiner_image(src_img, out_dir / f"{asset_name}_refiner_gray.png"))

    patched = d3dgraph.patch_sculpt_graph(
        graph, color_ref=color_ref, clay_ref=clay_ref,
        base_generator=args.base_generator or cfg.get("default_base_generator") or "", vram_profile=vram,
        watertight=_parse_bool(args.watertight), seed=args.seed, filename_prefix=f"{OUTPUT_PREFIX}{asset_name}")
    return run_sculpt_job(args, cfg, base_url, patched, asset_name, notes)


def cmd_multi_view(args: argparse.Namespace) -> Dict[str, Any]:
    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    asset_name = sanitize_name(args.asset_name or "Direct3DMultiView", "Direct3DMultiView")
    if args.sheet and pathlib.Path(args.sheet).is_file():
        sheet_path = pathlib.Path(args.sheet)
        boxes, how = detect_sheet_boxes(sheet_path)
        notes = [] if how == "detected" else [
            "The four views on the sheet could not be told apart, so it was cut into four equal parts. "
            "Leave plain background between the views."]
    elif args.front and args.left and args.right and args.back:
        ok, stitched, error = stitch_four_view_sheet(
            pathlib.Path(args.front), pathlib.Path(args.left), pathlib.Path(args.right), pathlib.Path(args.back),
            out_dir / f"{asset_name}_4view_sheet.png")
        if not ok:
            raise JobError(error)
        sheet_path, notes = pathlib.Path(stitched), []
        with Image.open(sheet_path) as im:
            boxes = d3dgraph.equal_quarters(*im.size)
    else:
        raise JobError("Provide either --sheet <4view.png> OR all 4 images (--front, --left, --right, --back).")

    cfg, base_url, health = ready_server(args)
    graph = load_workflow_for(cfg, health, ["multiview", "native"], args.workflow)
    emit_event({"event": "progress", "status": "uploading", "progress": 4, "stage": f"Uploading 4-view sheet {sheet_path.name} to ComfyUI..."})
    patched = d3dgraph.patch_sculpt_graph(
        graph, sheet_ref=upload_or_fail(base_url, without_transparency(sheet_path, out_dir)), sheet_boxes=boxes, base_generator="pixal3d",
        vram_profile=(args.vram_profile or cfg.get("default_vram_profile") or "full_quality_bf16").lower(),
        watertight=_parse_bool(args.watertight), seed=args.seed, filename_prefix=f"{OUTPUT_PREFIX}{asset_name}")
    return run_sculpt_job(args, cfg, base_url, patched, asset_name, notes)


def cmd_fetch_job(args: argparse.Namespace) -> Dict[str, Any]:
    cfg = load_config()
    base_url = (args.url or cfg["comfyui_url"]).rstrip("/")
    prompt_id = args.prompt_id.strip()
    if prompt_id.lower() in ("", "latest"):
        prompt_id = d3djobs.find_latest_prompt(base_url)
    emit_event({"event": "progress", "prompt_id": prompt_id, "status": "running", "progress": 6,
                "stage": f"Picking up ComfyUI prompt {prompt_id[:8]}..."})
    progress = d3djobs.Progress({}, prompt_id, 6, 84, "Sculpting")
    entry = d3djobs.follow_prompt(base_url, prompt_id, progress, f"{OUTPUT_PREFIX}resume", None, float(args.timeout))
    own_name = d3djobs.saved_prefix(d3djobs.history_graph(entry))[len(OUTPUT_PREFIX):]
    asset_name = sanitize_name(args.asset_name or own_name or f"Direct3D_{prompt_id[:8]}", "Direct3DAsset")
    return finish_and_record(args, cfg, base_url, prompt_id, entry, asset_name)


def cmd_cancel(args: argparse.Namespace) -> Dict[str, Any]:
    base_url = (args.url or load_config()["comfyui_url"]).rstrip("/")
    cancelled = d3djobs.cancel_prompt(base_url, args.prompt_id.strip())
    return {"event": "complete", "ok": True, "cancelled": cancelled, "prompt_id": args.prompt_id.strip()}


def run_job_command(command: Any, args: argparse.Namespace) -> int:
    """Runs a job command and always ends with one result line."""
    def on_colab_cancelled(problem: str) -> None:
        update_icm_run_state(args.icm_run_id, "", "", "Direct3D job cancelled")
        emit_event({"event": "complete", "ok": False, "cancelled": True, "error": f"The job was cancelled. {problem}".strip()})
        os._exit(1)

    try:
        if command in (cmd_single_view, cmd_multi_view):
            result = d3dcolab.run_where_asked(command, args, load_config(), on_colab_cancelled)
        else:
            result = command(args)
    except JobError as exc:
        result = d3djobs.failure_event(exc)
        update_icm_run_state(getattr(args, "icm_run_id", ""), "", exc.prompt_id, f"Direct3D job failed: {exc}")
    except Exception as exc:  # the plugin needs a JSON line even for a bug
        result = {"event": "complete", "ok": False, "error": f"Direct3D worker error: {type(exc).__name__}: {exc}"}
    emit_event(result)
    return 0 if result.get("ok") else 1


JOB_COMMANDS = {
    "single-view": cmd_single_view,
    "multi-view": cmd_multi_view,
    "fetch-job": cmd_fetch_job,
    "cancel": cmd_cancel,
}


def main() -> int:
    args = build_parser().parse_args()
    if args.cmd == "health":
        return cmd_health(args)
    if args.cmd == "set-config":
        return cmd_set_config(args)
    return run_job_command(JOB_COMMANDS[args.cmd], args)


if __name__ == "__main__":
    sys.exit(main())
