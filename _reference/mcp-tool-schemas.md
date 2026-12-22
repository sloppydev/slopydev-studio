---
title: SLOPYDEV & UE 5.9 MCP Tool Schemas
type: reference
description: Compact routing index for the 8 SLOPYDEV C++ toolsets, bridge control tools, and primary Epic UE 5.9 MCP toolsets.
---

# MCP Tool Schemas & Routing Index

UE 5.9 MCP (`http://127.0.0.1:8000/mcp` or external stdio bridge [infheart_ue_bridge.py](../mcp-bridge/infheart_ue_bridge.py)) runs in progressive discovery mode. Use `describe_tools` on only the toolset your active stage needs.

Agents started by SLOPYDEV (Google and Claude), and agents on the external bridge, reach Unreal through `slopydev_mcp_relay.py`. It corrects clear mistakes in a call (`folder` for `folderPath`, missing `arguments`) and says so in the reply; the corrections are counted in `%LOCALAPPDATA%\SlopyDev\logs\tool_repairs.jsonl`. Google's agent sees this connection as `slopydev-unreal`.

## 1. Bridge Control Tools (`unreal-infheart` external CLI)
- `infheart_bridge_status` — verify live UE 5.9 editor discovery and active port
- `infheart_bridge_reconnect` — rescan `%LOCALAPPDATA%\InfHeartUnreal\instances\*.json` and reconnect
- `infheart_launch_unreal_editor` — launch UE 5.9 with a `.uproject` if no editor is running

## 2. SLOPYDEV 8 Native C++ Toolsets (`InfHeartUnrealEditor.*`)

| Toolset | Core Callable Tools | Primary Pipeline Stage |
|---|---|---|
| `InfHeartUnrealEditor.InfHeartTripoToolset` | `TripoGetAuthStatus`, `TripoTextTo3D`, `TripoImageTo3D`, `TripoDownloadAndImportTask`, `TripoCheckJobStatus`, `TripoImportAndProcessMesh`, `ProcessStaticMeshCleanupAndLods` | `01_brief`, `02_tripo_generate`, `03_unreal_import`, `04_retopo_lod` |
| `InfHeartUnrealEditor.InfHeartDirect3DToolset` | `Direct3DHealthCheck`, `Direct3DConfigure`, `Direct3DSingleView`, `Direct3DMultiView`, `Direct3DCheckJobStatus`, `Direct3DCancelJob`, `Direct3DImportCompletedJob` | `01_brief`, `02_tripo_generate`, `03_unreal_import`, `04_retopo_lod` |
| `InfHeartUnrealEditor.InfHeartSpatialToolset` | `GetSceneSnapshot`, `ScanSceneSemantic`, `GetActorRelations`, `VerifySceneContract`, `AuditLevelCollisionsAndPlayability`, `NavigateToActor` | `01_brief`, `04_retopo_lod` |
| `InfHeartUnrealEditor.InfHeartCaptureToolset` | `CaptureActorMultiAngle`, `CaptureOffscreenPOV`, `CaptureActiveViewportClean` | `04_retopo_lod` |
| `InfHeartUnrealEditor.InfHeartBatchEditToolset` | `PreviewBatchSceneChanges`, `ApplyBatchSceneChanges` (15 single-Undo ops incl. `spawn_asset`, `snap_to_ground`) | `04_retopo_lod` |
| `InfHeartUnrealEditor.InfHeartDiagnosticsToolset` | `GetEditorDiagnostics`, `GetRecentLogs`, `RunMapCheck`, `ReadProjectMemory`, `SaveProjectMemory` | All stages (health & QA) |
| `InfHeartUnrealEditor.InfHeartFoliageToolset` | `ListFoliageTypes`, `ScatterFoliageInBounds`, `EraseFoliageInBounds` | World/Environment tasks |
| `InfHeartUnrealEditor.InfHeartEnhancedInputToolset` | `CreateInputAction`, `CreateInputMappingContext`, `AddInputKeyMapping`, `InspectInputMappingContext` | Gameplay tasks |
| `FabToolset.FabToolset` (Epic, ships with 5.9) | `SearchFabListings` (`bFreeOnly`), `GetFabListingDetails`, `SearchFabMyLibrary`, `InstallFabListing`, `FabSignIn` | Before building or generating an asset; install only what the user picked |

## 3. Key Epic UE 5.9 Native Toolsets (`AllToolsets`)
- **Assets & Meshes:** `AssetToolset`, `StaticMeshToolset`, `SkeletalMeshToolset`, `ActorToolset`, `LevelToolset`
- **Materials & Lookdev:** `MaterialToolset`, `MaterialInstanceToolset`
- **Blueprints & Anim:** `BlueprintDslToolset`, `BlueprintToolset`, `AnimBlueprintDslToolset`, `AnimationAssistantToolset`
- **World, VFX, Audio, UI:** `PCGToolset`, `GeometryToolset`, `NiagaraToolsets`, `MetaSoundToolset`, `MVVMToolset`, `SlateInspectorToolset`
- **Code, PIE & Perf:** `LiveCodingToolset`, `EditorAppToolset`, `PerfToolset`, `PythonScriptingTools`
