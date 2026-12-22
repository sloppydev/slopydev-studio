---
name: ue59-master-orchestration
description: Master orchestration workflow for building, scanning, navigating, and verifying anything in Unreal Engine 5.9 using UE 5.9 native Toolsets and InfHeartOS C++ Toolsets.
---

# UE 5.9 Master Orchestration (InfHeartOS Protocol)

## Operating Loop
1. **Orient Once (`GetSceneSnapshot`)**: Read map, actor counts, folders, selected actors, lighting, and active errors before making assumptions. Check `InfHeartDiagnosticsToolset.ReadProjectMemory` for project conventions.
2. **Discover Tools Progressively**: In UE 5.9 MCP Tool Search mode, call `list_toolsets` → `describe_toolsets` → `describe_tools` → `call_tool`. Never guess argument names.
3. **Plan by Deliverable**: Break multi-system requests into concrete deliverables (e.g., "Build greybox arena", "Author IA_Move & IMC_Default", "Wire BP_Player movement", "Verify ground contact + PIE smoke test"), not vague phases.
4. **Execute Cleanly & Reversibly**:
   - Multi-actor layout/snapping/lighting/materials/folders → `InfHeartBatchEditToolset.PreviewBatchSceneChanges` + `ApplyBatchSceneChanges` (1 Ctrl+Z Undo step).
   - Blueprints → `BlueprintDslToolset` (`Read`/`Write`/`Edit`/`Diff`) + `BlueprintToolset.CompileBlueprint`.
   - Foliage → `InfHeartFoliageToolset.ScatterFoliageInBounds` / `EraseFoliageInBounds`.
   - Enhanced Input → `InfHeartEnhancedInputToolset`.
   - Procedural geometry/worlds → `PCGToolset` / `GeometryToolset`.
5. **Verify With Engine Proof**: Always finish edits with `InfHeartSpatialToolset.VerifySceneContract` + non-destructive offscreen capture (`InfHeartCaptureToolset.CaptureActorMultiAngle` or `CaptureOffscreenPOV`).
6. **Protect User Workspace**: Never steal or spin the user's active Level Viewport camera for routine self-checks; only call `NavigateToActor` / `SetViewportCameraPose` when asked to navigate/frame.
