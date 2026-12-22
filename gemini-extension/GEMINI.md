# SLOPYDEV Studio for Unreal Engine 5.9 (Gemini CLI Extension Router)

Connected to live Unreal Engine 5.9 via MCP (`unreal-infheart` / `unreal-mcp`) with 42+ Epic `AllToolsets` + 8 SLOPYDEV C++ Toolsets (including `InfHeartTripoToolset` and `InfHeartDirect3DToolset`).

## Entry & Layered Context Routing

- **Workspace entry & multi-agent handoff/swarm rules:** [../AGENTS.md](../AGENTS.md)
- **UE 5.9 conventions (axes, Inspect-First, single-Undo, 4-Angle, Vera QA):** [../_reference/ue59-conventions.md](../_reference/ue59-conventions.md)
- **MCP toolset routing table (7 SLOPYDEV + Epic UE 5.9 toolsets):** [../_reference/mcp-tool-schemas.md](../_reference/mcp-tool-schemas.md)
- **Tripo 3D V3 generation & direct PBR/GeometryScript/LOD pipeline:** [../_reference/tripo-v3-spec.md](../_reference/tripo-v3-spec.md) and [../_reference/retopo-lod-standards.md](../_reference/retopo-lod-standards.md)
- **Free local Direct3D-V3 1.1 (ComfyUI) 3D generation:** [../_reference/direct3d-comfyui-spec.md](../_reference/direct3d-comfyui-spec.md). If `Direct3DHealthCheck` reports `alwaysUseDirect3D: true`, reuse a project asset if one fits, build simple or exact-size shapes yourself, use Direct3D for organic, detailed or picture-based models, and never start a Tripo job.

## Quick Ground Rules
1. Always pass `"arguments": {}` on `call_tool` (even for zero-arg tools) and inspect live scene state (`InfHeartSpatialToolset.GetSceneSnapshot`) before editing.
2. Never hijack the user's active Viewport camera for routine visual checks — use `InfHeartCaptureToolset.CaptureActorMultiAngle` / `CaptureOffscreenPOV`.
3. For Tripo 3D asset pipelines, follow `01_brief/` → `02_tripo_generate/` → `03_unreal_import/` → `04_retopo_lod/` inside an isolated `runs/<task_id>/` folder.
4. Activate matching skills under `skills/` on demand (`ue59-master-orchestration`, `spatial-verification-and-physics`, `blueprint-and-gameplay-engineering`, `environment-pcg-and-foliage`, `materials-lumen-and-lookdev`, `niagara-and-metasound`, `umg-mvvm-and-slate-testing`, `animation-controlrig-and-sequencer`, `ue59-python-ground-rules`, `scene-health-and-perf-audit`).
