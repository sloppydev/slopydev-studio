---
title: Reference Factory Router
type: catalog
description: Stable UE 5.9, Tripo V3, Geometry Script, MCP, and multi-agent handoff standards loaded selectively per stage.
---

# _reference - SLOPYDEV Factory Standards

Stable reference material shared across all pipeline runs. **Never load this entire folder at once** — each stage `CONTEXT.md` lists the exact file(s) it needs under `## Inputs`.

| File | Load when |
|---|---|
| [ue59-conventions.md](ue59-conventions.md) | Any Unreal Engine 5.9 placement, scale, naming, Python, or QA task |
| [tripo-v3-spec.md](tripo-v3-spec.md) | Checking Tripo credentials/credits or running cloud Text/Image-to-3D generation |
| [direct3d-comfyui-spec.md](direct3d-comfyui-spec.md) | Running free local ComfyUI Direct3D-V3 1.1 generation or Nano Banana auto-concept workflows |
| [retopo-lod-standards.md](retopo-lod-standards.md) | Importing meshes, auto-wiring PBR materials, Geometry Script cleanup, LODs, or collision |
| [mcp-tool-schemas.md](mcp-tool-schemas.md) | Choosing which SLOPYDEV or Epic UE 5.9 MCP toolset to invoke |
| [handoff-protocol.md](handoff-protocol.md) | Claiming a run, locking stages in parallel swarms, or recovering from rate-limit failover |

Generated index: [_index.md](_index.md) (rebuilt via `python -I _tools/index.py _reference`).

## Canonical UE 5.9 Domain Skills

The 10 domain-specific UE 5.9 playbooks live canonically in [gemini-extension/skills/](../gemini-extension/skills/ue59-master-orchestration/SKILL.md) and are mirrored into `Plugins/InfHeartUnreal/Skills/` automatically by `scripts/build_plugin.ps1`.
