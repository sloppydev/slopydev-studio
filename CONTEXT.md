---
title: SLOPYDEV ICM Workspace Architecture
type: catalog
description: L1 overview of the 4-stage 3D-to-UE5.9 asset pipeline (Tripo Cloud & Local Direct3D-V3 1.1), isolated swarm run library, and preserved Unreal plugin runtime.
---

# CONTEXT - SLOPYDEV Pipeline & Swarm Architecture

This workspace combines two ICM forms — a **4-stage Pipeline** (`01_`–`04_`) over a **Record Library** (`runs/`) — paired with the live **SLOPYDEV v2.2** Unreal Engine 5.9 C++ plugin runtime (8 native MCP toolsets, Tripo Cloud + Local ComfyUI Direct3D-V3 1.1).

## Pipeline Sequence (Per Run)

```text
User Prompt / Image
   │
   ▼
[01_brief]          Parse intent, UE cm scale, poly/LOD targets, verify Tripo or ComfyUI health
   │  check.md = pass
   ▼
[02_tripo_generate] Submit/resume Tripo V3 or Local Direct3D-V3 1.1 job, poll progress, download GLB/FBX
   │  check.md = pass
   ▼
[03_unreal_import]  Import to /Game/GeneratedAssets/<Tripo|Direct3D>/<AssetName>, auto-wire PBR MIC
   │  check.md = pass
   ▼
[04_retopo_lod]     Geometry Script repair, StaticMesh LODs (100/50/25/10%), collision & 4-angle QA
   │  check.md = pass
   ▼
Game-Ready UE 5.9 StaticMesh Asset
```

- Stage contracts live in [01_brief/CONTEXT.md](01_brief/CONTEXT.md), [02_tripo_generate/CONTEXT.md](02_tripo_generate/CONTEXT.md), [03_unreal_import/CONTEXT.md](03_unreal_import/CONTEXT.md), and [04_retopo_lod/CONTEXT.md](04_retopo_lod/CONTEXT.md).
- Per-run working files never live inside `01_`–`04_`; they live inside isolated `runs/<task_id>/` folders copied from `_templates/run-template/` so parallel agents never collide.
- Track active and completed runs in the auto-generated catalog [runs/_index.md](runs/_index.md) (`python -I _tools/index.py runs`).

## Intentional Invariant Exceptions (Runtime Boundaries)
The following folders remain at their fixed root paths instead of moving into `_reference/` or `_tools/`:
- `Plugins/InfHeartUnreal/` — required by UE 5.9 `RunUAT BuildPlugin`, `FilterPlugin.ini`, and C++ `Plugin->GetContentDir()`.
- `mcp-bridge/infheart_ue_bridge.py` — hardcoded by `~/.gemini/config/mcp_config.json` (`unreal-infheart`) and `gemini-extension/gemini-extension.json`.
- `gemini-extension/` — linked externally by `~/.gemini/extensions/infheart-unreal/.gemini-extension-install.json`. Its `skills/` subfolder is the single canonical source mirrored into `Plugins/InfHeartUnreal/Skills/` by `scripts/build_plugin.ps1`.
- `Build/` — generated UAT staging output (gitignored and skipped by `_tools/links.py --skip Build`).
