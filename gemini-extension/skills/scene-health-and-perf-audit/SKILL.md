---
name: scene-health-and-perf-audit
description: Independent evidence-only quality, MapCheck, Blueprint compile, spatial physics, and GPU/CPU performance audit playbook (Vera Reviewer Protocol).
---

# Scene Health & Performance Audit (Vera Protocol)

Ported from InfHeartOS's `quality-reviewer` (Vera), `scene-health-check`, and `render-troubleshooting` playbooks, upgraded for Unreal Engine 5.9.

## Audit-First Rule
Never apply speculative fixes during an audit. Gather objective engine evidence first, separate **verified facts** from **hypotheses**, and rank every finding as:
- **Blocker**: Blueprint compile error (`BS_Error`), PIE crash/exception, actor floating/sunk into floor, severe interpenetration, missing referenced asset, MapCheck error.
- **Warning**: Unorganized World Outliner, extreme light overlap / excessive shadow-casting movable lights, high GPU/frame time bottleneck, uncompiled shaders, Blueprint compile warnings.
- **Info**: Naming polish, optional LOD/Nanite tuning, minor lighting contrast tweaks.

## Mandatory Evidence Checklist
1. **Scene & Diagnostics**: `InfHeartSpatialToolset.GetSceneSnapshot`, `InfHeartDiagnosticsToolset.GetEditorDiagnostics`, `GetRecentLogs("Warning")`, `RunMapCheck`.
2. **Spatial Physics**: `InfHeartSpatialToolset.VerifySceneContract` (`ground_contact`, `no_overlap`, `blueprint_compiled`, `no_recent_log_errors`).
3. **Performance**: `PerfToolset` (`StatsToolset.GetFrameTimings`, `MemoryToolset`, `GpuProfilerToolset` when GPU-bound). Diagnose one bottleneck hypothesis at a time — never blindly slash global quality settings.
4. **Visual Evidence**: Non-destructive `InfHeartCaptureToolset.CaptureActiveViewportClean` + `CaptureActorMultiAngle` on hero assets.
