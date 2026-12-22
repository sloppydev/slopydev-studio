---
title: PBR Import, Retopology & LOD Standards
type: reference
description: Direct UE 5.9 Interchange import, PBR MaterialInstanceConstant auto-wiring, Geometry Script cleanup order, LOD chain, and convex collision rules.
---

# PBR Import, Retopology & LOD Standards

Implemented natively in [InfHeartTripoToolset.cpp](../Plugins/InfHeartUnreal/Source/InfHeartUnrealEditor/Private/InfHeartTripoToolset.cpp) (requires UE 5.9 plugins `GeometryScripting`, `MeshModelingToolset`, `StaticMeshEditor`, `EditorScriptingUtilities` — all enabled by `InfHeartUnreal.uplugin`).

## 1. Direct Import & PBR Material Auto-Wiring
- Destination: `/Game/GeneratedAssets/Tripo/<AssetName>/` via `UAssetImportTask` + `IAssetTools::ImportAssetTasks` (`bAutomated=true`, `bReplaceExisting=true`, `bSave=true`).
- **Interchange preservation:** If UE 5.9 Interchange already wired valid PBR materials with bound textures on every slot (and no separate loose `TextureDir` maps need linking), keep them intact (`pbr_wiring.status == "already_wired_by_interchange"`).
- **Fallback PBR Auto-Wiring:** If any slot is null, `WorldGridMaterial`, or lacks bound textures while textures exist in the asset folder or `TextureDir`:
  1. Ensure master material `/Game/GeneratedAssets/Tripo/M_SlopyDev_TripoPBR` exists (`BaseColor`, `Metallic`, `Roughness`, `Normal`, `AmbientOcclusion` `TextureSampleParameter2D` nodes).
  2. Enforce texture settings before binding:
     - Normal maps (`normal`, `_nrm`, `_norm`): `CompressionSettings = TC_Normalmap`, `SRGB = false`.
     - Data maps (`roughness`, `metallic`, `ao`, `occlusion`): `SRGB = false`.
     - Albedo / BaseColor: `SRGB = true`.
  3. Create/update `UMaterialInstanceConstant` `MI_<AssetName>`, bind detected maps, assign to empty/unwired slots, recompile/update, and save.

## 2. Geometry Script Cleanup & Retopology Pipeline
Runs automatically inside `TripoImportAndProcessMesh`, standalone via `ProcessStaticMeshCleanupAndLods`, and automatically on manual imports into `/Game/GeneratedAssets/Tripo/` via `UImportSubsystem::OnAssetPostImport` (with re-entrancy suppression guard).

Exact ordered operations on LOD0 copied into transient `UDynamicMesh` (`CopyMeshFromStaticMeshV2` with `bUseSectionMaterials=true`):
1. `RemoveUnusedVertices`
2. `WeldMeshEdges` (`Tolerance = 1e-4`, `bOnlyUniquePairs = true`)
3. `RepairMeshDegenerateGeometry` (`RepairOrDelete`, `MinTriangleArea = 0.0001`, `MinEdgeLength = 0.0001`)
4. `RemoveSmallComponents` (if `tris > 64`: `MinTriangleCount = 4`, `MinArea = 0.001`, `MinVolume = 0.0001`)
5. `FillAllMeshHoles` (`FillMethod = Automatic`, `bDeleteIsolatedTriangles = true`)
6. Optional polycount budget (when `TargetPolycount > 0`):
   - **Default (`bUniformRemesh = false`):** `ApplySimplifyToTriangleCount` with `Method = AttributeAware`, `bAllowSeamCollapse = false`, `bAllowSeamSmoothing = false` (preserves PBR UV seams!).
   - **Explicit (`bUniformRemesh = true`):** `ApplyUniformRemesh` with `bReprojectToInputMesh = true`, `SmoothingRate = 0.2`.
7. `CompactMesh`
8. `ComputeSplitNormals` (`bSplitByOpeningAngle = true`, `OpeningAngleDeg = 45.0`, angle+area weighted)
9. Write back via `CopyMeshToStaticMesh` (`bEnableRecomputeTangents = true`, `bEnableRemoveDegenerates = true`, `bUseSectionMaterials = true`).

## 3. StaticMesh Auto-LOD & Collision Defaults
- **Nanite:** Interchange imports with Nanite on, and then LOD0 is a stand-in with about 15% of the triangles. For meshes up to 200k triangles the plugin sets the fallback to 100%, so LOD0 and the LODs below it are built from the full mesh. The report shows `nanite_enabled` and `full_detail_lod0`.
- **LOD Chain (`UStaticMeshEditorSubsystem::SetLods`):**
  - `bAutoComputeLODScreenSize = true`
  - Default triangle ratios: **LOD0 `1.0` → LOD1 `0.50` → LOD2 `0.25` → LOD3 `0.10`** (`"1.0,0.5,0.25,0.1"`).
  - Recommended hero prop LOD0 budgets: Small prop `≤ 8k tris`, Furniture/medium prop `≤ 25k tris`, Hero centerpiece `≤ 50k tris`.
- **Collision (`SetConvexDecompositionCollisions`):**
  - Default `HullCount = 8`, `MaxHullVerts = 16`, `HullPrecision = 100000`.
- Always mark dirty and save via `UEditorAssetLibrary::SaveLoadedAsset` before reporting completion.
