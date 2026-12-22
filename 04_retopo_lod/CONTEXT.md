---
title: "04_retopo_lod - Geometry Script Cleanup, Auto-LODs & Visual QA"
type: stage
stage: 4
description: Run Geometry Script topology repair, StaticMesh auto-LODs, convex collision, and 4-angle + physics contract verification in UE 5.9.
---

# 04_retopo_lod - Geometry Script Cleanup, Auto-LODs & Visual QA

One job: clean the imported StaticMesh with UE 5.9 Geometry Script, build StaticMesh LODs + convex collision, verify visual & physics quality in Unreal, and emit the final QA sign-off.

## Inputs
- Working (this run): `../runs/{task_id}/01_brief/brief.md`
- Working (this run): `../runs/{task_id}/03_unreal_import/import_report.json`
- Working (this run): `../runs/{task_id}/03_unreal_import/check.md`
- Working (this run): `../runs/{task_id}/STATUS.md`
- Reference (every run): `../_reference/retopo-lod-standards.md`
- Reference (every run): `../_reference/mcp-tool-schemas.md`
- Reference (every run): `../_reference/handoff-protocol.md`

Do NOT load: `01_brief/`, `02_tripo_generate/`, `Plugins/` C++ source, `Build/`, or unrelated `runs/*/`.

## Process
1. Verify `runs/{task_id}/03_unreal_import/check.md` line 1 is `pass`. If not, stop.
2. Claim run + UE editor lock: `python -I _tools/swarm_lock.py claim {task_id} --agent <agent> --model <model> --stage 04_retopo_lod --editor-lock` (keep the printed `lock_token`; later commands need it).
3. Run `InfHeartUnrealEditor.InfHeartTripoToolset.ProcessStaticMeshCleanupAndLods` using `ue_asset_path` from `import_report.json` and polycount/LOD settings from `brief.md`:
   - `bRunGeometryCleanup`: `true`, except `false` when the stage 02 manifest says `"game_ready": true` (a finished Direct3D mesh: recomputing its normals would break the normal map baked for them). Get this value from `import_report.json`; stage 03 copies it there.
   - `TargetPolycount`: from `brief.md` (`0` keeps cleaned topology; `>0` runs attribute-aware UV-safe simplification)
   - `bUniformRemesh`: from `brief.md` (`false` default)
   - `LodTrianglePercents`: from `brief.md` (`"1.0,0.5,0.25,0.1"` default)
   - `bGenerateCollision`: `true`
4. Verify in-engine quality (Vera evidence-only QA):
   - Check `InfHeartUnrealEditor.InfHeartDiagnosticsToolset.GetRecentLogs("Error")` for zero import/material/mesh errors.
   - If the brief asks to place the asset in the active level, spawn + `snap_to_ground` in 1 single-Undo `InfHeartBatchEditToolset.ApplyBatchSceneChanges` call, verify `InfHeartSpatialToolset.VerifySceneContract` (`ground_contact`, `no_overlap`), and capture a non-destructive 4-angle turnaround via `InfHeartCaptureToolset.CaptureActorMultiAngle`.
5. Write `runs/{task_id}/04_retopo_lod/qa_report.md` (final `/Game/...` path, triangles before→after, holes filled, per-LOD triangle array, convex hull count, PBR status, and visual/physics verdict) and `runs/{task_id}/04_retopo_lod/check.md`.
6. Release locks and complete run via `python -I _tools/swarm_lock.py complete {task_id} --token <lock_token> --stage 04_retopo_lod --next done`.

## Outputs
- `qa_report.md` -> `runs/{task_id}/04_retopo_lod/`
- `check.md` -> `runs/{task_id}/04_retopo_lod/`
- Final cleaned, LOD-equipped, collision-ready StaticMesh saved in `/Game/GeneratedAssets/<Tripo|Direct3D>/<AssetName>/`

## Check
Confirm `geometry_cleanup_applied == true` (not needed for a `game_ready` mesh), `lod_count >= 2` (4 by default), `convex_hulls >= 1` (when `bGenerateCollision == true`), `triangles_after > 0`, and zero new UE error logs. Write `runs/{task_id}/04_retopo_lod/check.md` starting with `pass` or `fail: <why>`.
