---
title: "02_tripo_generate - Generate & Download 3D Asset"
type: stage
stage: 2
description: Execute Tripo V3 or Local ComfyUI Direct3D-V3 1.1 generation, poll async progress, record job ID for failover, and download GLB/FBX + PBR maps.
---

# 02_tripo_generate - Generate & Download 3D Asset

One job: submit or resume the 3D generation job (`tripo_cloud` or `local_comfyui_direct3d`), poll until completion, and save the downloaded model, preview PNG, and PBR maps into `runs/{task_id}/02_tripo_generate/`.

## Inputs
- Working (this run): `../runs/{task_id}/01_brief/brief.md`
- Working (this run): `../runs/{task_id}/01_brief/check.md`
- Working (this run): `../runs/{task_id}/STATUS.md`
- Reference (provider-matched): `../_reference/tripo-v3-spec.md` (for `tripo_cloud`) OR `../_reference/direct3d-comfyui-spec.md` (for `local_comfyui_direct3d`)
- Reference (every run): `../_reference/handoff-protocol.md`

Do NOT load: `03_unreal_import/`, `04_retopo_lod/`, `Plugins/` C++ source, `Build/`, or unrelated `runs/*/`.

## Process
1. Verify `runs/{task_id}/01_brief/check.md` line 1 is `pass`. If not, stop immediately.
2. Claim via `python -I _tools/swarm_lock.py claim {task_id} --agent <agent> --model <model> --stage 02_tripo_generate` (keep the printed `lock_token`; later commands need it).
3. **Failover guard (0 duplicate credits / GPU runs):** Check `STATUS.md` (`provider`, `tripo_task_id`, `comfyui_prompt_id`) and `runs/{task_id}/02_tripo_generate/manifest.json`.
   - **Path A — `tripo_cloud`:**
     - If `tripo_task_id` exists: resume via `slopydev_tripo_worker.py download-task --task-id <id> --asset-name <name> --out-dir runs/{task_id}/02_tripo_generate/raw --format <glb|fbx>`.
     - Otherwise run `slopydev_tripo_worker.py text-to-3d` or `image-to-3d` per `brief.md`.
   - **Path B — `local_comfyui_direct3d` (Free Local ComfyUI):**
     - If `mode == auto_text_to_3d`: generate clean studio reference image(s) first using Google AI Ultra (`image-generator`) following section 4 of `_reference/direct3d-comfyui-spec.md` (optional grey-clay edit or `Front|Left|Back|Right` 4-view sheet), saving PNGs into `runs/{task_id}/02_tripo_generate/refs/`.
     - If `comfyui_prompt_id` exists: resume via `python Plugins/InfHeartUnreal/Content/Bridge/slopydev_comfyui_direct3d_worker.py fetch-job --prompt-id <id> --target-faces <target_polycount> --asset-name <name> --out-dir runs/{task_id}/02_tripo_generate/raw --icm-run-id {task_id}`.
     - Otherwise run `slopydev_comfyui_direct3d_worker.py single-view` (with `--image`, `--asset-name`, `--out-dir`, `--target-faces <target_polycount>`, `--icm-run-id {task_id}`; optional `--clay-image`, `--vram-profile`, `--seed`) OR `multi-view` (with `--sheet` or `--front/--left/--right/--back`), OR trigger asynchronously in UE 5.9 via `Direct3DSingleView` / `Direct3DMultiView` and poll `Direct3DCheckJobStatus`. A full-quality run takes about 30 minutes: never start a second one to check progress.
     - Stop an unwanted job with `Direct3DCancelJob` or the worker's `cancel --prompt-id <id>`.
4. Record `tripo_task_id` or `comfyui_prompt_id` immediately in `STATUS.md`. On rate limit/interruption, run `python -I _tools/swarm_lock.py handoff {task_id} --token <lock_token> --reason rate_limit --provider <provider> --tripo-task-id <id> --comfy-prompt-id <pid>` and stop cleanly.
5. On `{"event":"complete","ok":true,...}`, save the full JSON result to `runs/{task_id}/02_tripo_generate/manifest.json` (recording `provider`, `task_id` or `prompt_id`, `model_path`, `preview_path`, `texture_dir`, `extracted_textures`; for Direct3D also `game_ready`, `textured`, `alignment`, `warnings`).
6. Write `runs/{task_id}/02_tripo_generate/check.md`, then finalize via `python -I _tools/swarm_lock.py complete {task_id} --token <lock_token> --stage 02_tripo_generate --next 03_unreal_import --provider <provider> --tripo-task-id <id> --comfy-prompt-id <pid>`.

## Outputs
- `manifest.json` -> `runs/{task_id}/02_tripo_generate/`
- `raw/<tripo_task_id>/<AssetName>.glb` (or `.fbx` + `textures/` + preview PNG) -> `runs/{task_id}/02_tripo_generate/`
- `check.md` -> `runs/{task_id}/02_tripo_generate/`

## Check
Verify `manifest.json` has `"ok": true`, a valid `task_id` or `prompt_id`, and `model_path` exists on disk with size `> 1024` bytes. For Direct3D, copy any `warnings` into `check.md`. Write `runs/{task_id}/02_tripo_generate/check.md` starting with `pass` or `fail: <why>`.
