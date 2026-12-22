---
title: "01_brief - Parse Intent & Asset Spec"
type: stage
stage: 1
description: Turn a user request into a verified UE 5.9 asset spec, target polycount/LOD budget, and Tripo or Local ComfyUI Direct3D pre-flight.
---

# 01_brief - Parse Intent & Asset Spec

One job: turn the user's asset request into an unambiguous, checkable specification inside an isolated `runs/{task_id}/` folder before spending any Tripo credits.

## Inputs
- Working (this run): user prompt and optional source image path
- Working (this run): `../runs/{task_id}/STATUS.md`
- Reference (every run): `../_reference/ue59-conventions.md`
- Reference (every run): `../_reference/tripo-v3-spec.md` (if `tripo_cloud`) or `../_reference/direct3d-comfyui-spec.md` (if `local_comfyui_direct3d`)
- Reference (every run): `../_reference/handoff-protocol.md`

Do NOT load: other stages' `CONTEXT.md`, `Plugins/` source files, `Build/`, or other `runs/*/` folders.

## Process
1. Initialize & claim from repo root:
   - `python -I _tools/swarm_lock.py init {task_id} --title "<Asset Name>" --desc "<Summary>"`
   - `python -I _tools/swarm_lock.py claim {task_id} --agent <agent> --model <model> --stage 01_brief` (keep the printed `lock_token`; later commands need it)
2. Select `provider` (`tripo_cloud` or `local_comfyui_direct3d`) and run pre-flight verification before continuing. If the Direct3D health report says `"alwaysUseDirect3D": true`, the user switched on "Smart free 3D": use `local_comfyui_direct3d`, do not ask, and never fall back to Tripo. A simple or exact-size shape (wall, stairs, arch, crate, modular piece) needs no run at all: build it in Unreal or Blender.
   - **`tripo_cloud`:** Call `InfHeartTripoToolset.TripoGetAuthStatus` or run `python Plugins/InfHeartUnreal/Content/Bridge/slopydev_tripo_worker.py status`. Stop with `fail:` if unauthenticated or `balance <= 0` (unless resuming an existing `tripo_task_id`).
   - **`local_comfyui_direct3d`:** Call `InfHeartDirect3DToolset.Direct3DHealthCheck` or run `python Plugins/InfHeartUnreal/Content/Bridge/slopydev_comfyui_direct3d_worker.py health`. Stop with `fail:` if ComfyUI is unreachable (ask the user to start it) or `readyForSingleView` / `readyForMultiView` is false for the mode you need.
3. Write `runs/{task_id}/01_brief/brief.md` specifying:
   - `provider`: `tripo_cloud` | `local_comfyui_direct3d`
   - `mode`: `text` | `image` | `task` (Tripo) or `auto_text_to_3d` | `single_view` | `multi_view` | `fetch_job` (Direct3D; plus prompt or verified reference image paths / existing job ID)
   - `asset_name`: sanitized UE name (ASCII alphanumeric + `_`, ≤ 48 chars)
   - `destination_folder`: `/Game/GeneratedAssets/Tripo` or `/Game/GeneratedAssets/Direct3D`
   - `target_dimensions_cm`: real-world UE centimeter bounding dimensions (`Z-Up`)
   - `generator_settings`: Tripo settings (`model_version`, `style`, `pbr`, `face_limit`, `quad`, `format`) OR Direct3D settings (`base_generator`: empty, or one from `availableGenerators`; `vram_profile`: `full_quality_bf16|low_8gb`; `watertight`; `texture`; `seed`)
   - `retopo_lod_targets`: `target_polycount` (`0` for clean Tripo meshes; `25000` for Direct3D), `uniform_remesh` (`false` default), `lod_percents` (`1.0,0.5,0.25,0.1`), `generate_collision` (`true`)
   - `preflight_check`: verified Tripo credits OR ComfyUI GPU/nodes/workflows readiness.
4. Write `runs/{task_id}/01_brief/check.md` (line 1 `pass` or `fail: <why>`), then finalize via `python -I _tools/swarm_lock.py complete {task_id} --token <lock_token> --stage 01_brief --next 02_tripo_generate`.

## Outputs
- `brief.md` -> `runs/{task_id}/01_brief/`
- `check.md` -> `runs/{task_id}/01_brief/`

## Check
Confirm (human or executing agent) that `brief.md` has non-empty prompt/image/task_id, valid UE asset name, centimeter scale, and verified Tripo auth/credits (`balance > 0` or existing `task_id`). Write `runs/{task_id}/01_brief/check.md` with first line `pass` or `fail: <why>`.
