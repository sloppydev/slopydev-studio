---
title: "03_unreal_import - Direct UE 5.9 Import & PBR Wiring"
type: stage
stage: 3
description: Import downloaded Tripo or Local Direct3D GLB/FBX into /Game/GeneratedAssets/<Tripo|Direct3D>/<AssetName> and auto-wire PBR MaterialInstanceConstant channels.
---

# 03_unreal_import - Direct UE 5.9 Import & PBR Wiring

One job: import the downloaded 3D model and PBR maps into Unreal Engine 5.9 under `/Game/GeneratedAssets/Tripo/<AssetName>` or `/Game/GeneratedAssets/Direct3D/<AssetName>` with verified PBR material slots.

## Inputs
- Working (this run): `../runs/{task_id}/01_brief/brief.md`
- Working (this run): `../runs/{task_id}/02_tripo_generate/manifest.json`
- Working (this run): `../runs/{task_id}/02_tripo_generate/check.md`
- Working (this run): `../runs/{task_id}/STATUS.md`
- Reference (every run): `../_reference/retopo-lod-standards.md`
- Reference (every run): `../_reference/mcp-tool-schemas.md`
- Reference (every run): `../_reference/handoff-protocol.md`

Do NOT load: `01_brief/`, `02_tripo_generate/`, `Plugins/` C++ source, `Build/`, or unrelated `runs/*/`.

## Process
1. Verify `runs/{task_id}/02_tripo_generate/check.md` line 1 is `pass`. If not, stop.
2. Claim run + UE editor lock: `python -I _tools/swarm_lock.py claim {task_id} --agent <agent> --model <model> --stage 03_unreal_import --editor-lock` (keep the printed `lock_token`; later commands need it).
3. Verify UE 5.9 MCP connectivity (`infheart_bridge_status` / `infheart_bridge_reconnect` if using external bridge).
4. Call `InfHeartUnrealEditor.InfHeartTripoToolset.TripoImportAndProcessMesh` with:
   - `SourceFilePath`: `manifest.json -> model_path`
   - `AssetName`: `brief.md -> asset_name`
   - `DestinationFolder`: `brief.md -> destination_folder` (default `/Game/GeneratedAssets/Tripo` for Tripo Cloud or `/Game/GeneratedAssets/Direct3D` for Local Direct3D-V3 1.1)
   - `TextureDir`: `manifest.json -> texture_dir` (empty string if embedded in GLB)
   - `bAutoWirePbr`: `true`
   - `bRunGeometryCleanup`: `false` *(Stage 04 owns audited cleanup, LODs, and before/after delta reporting; set `true` only if combining stages 03+04 intentionally and document why in `import_report.json`)*
   - `bGenerateCollision`: `false`
5. Save the returned JSON into `runs/{task_id}/03_unreal_import/import_report.json`, copy `game_ready` from `manifest.json` into it when present, and record `ue_asset_path` (`static_mesh_path`) in `STATUS.md`.
6. Write `runs/{task_id}/03_unreal_import/check.md`, then release locks and advance via `python -I _tools/swarm_lock.py complete {task_id} --token <lock_token> --stage 03_unreal_import --next 04_retopo_lod --asset-path "<static_mesh_path>"`.

## Outputs
- `import_report.json` -> `runs/{task_id}/03_unreal_import/`
- `check.md` -> `runs/{task_id}/03_unreal_import/`
- UE 5.9 StaticMesh + PBR Material/Textures saved in `/Game/GeneratedAssets/<Tripo|Direct3D>/<AssetName>/`

## Check
Confirm `import_report.json` reports `"ok": true`, non-empty `static_mesh_path` under `/Game/GeneratedAssets/Tripo/` or `/Game/GeneratedAssets/Direct3D/`, and `pbr_wiring.status` is either `already_wired_by_interchange` or `auto_wired_pbr_instance` (with linked channels listed). Write `runs/{task_id}/03_unreal_import/check.md` with line 1 `pass` or `fail: <why>`.
