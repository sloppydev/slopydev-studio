---
name: environment-pcg-and-foliage
description: Building playable UE 5.9 environments from greybox blockout through PCG graphs, Landscape, raycasted Foliage scattering, World Partition organization, and spatial audits.
---

# Environment, PCG & Foliage Design in UE 5.9

## Staged Production Discipline (Ported from InfHeartOS Environment Designer)
1. **Macro Blockout First**: Establish readable silhouettes, sightlines, human-scale proportions (character height ≈ 180 cm, corridors ≥ 250 cm wide, ceilings ≥ 320 cm), and clear navigation routes BEFORE scattering small props.
2. **Atomic Layout & Snapping**: Build modular structures cleanly using `InfHeartBatchEditToolset` (`spawn_asset`, `duplicate_grid`, `align_actors`, `distribute_actors`, `snap_to_ground`, `set_folder`). Keep World Outliner organized into logical folders (`Environment/Architecture`, `Environment/Props`, `Environment/Lighting`, `Environment/Gameplay`).
3. **PCG Procedural Generation**: Use **`PCGToolset`** (`CreateGraph`, `ListNativeNodes`, `GetNativeNodeSchema`, `AddNode`, `ConnectNodePins`, `SpawnGraphInstance`, `ExecuteGraphInstance`, `DrawSpline`) for rule-driven biomes, fences, paths, and scatter volumes.
4. **Foliage Scattering**: Use **`InfHeartFoliageToolset.ScatterFoliageInBounds`** for fast, undoable, terrain-raycasted `AInstancedFoliageActor` placement with slope filtering (`MaxSlopeDegrees`), surface-normal alignment (`bAlignToNormal`), and seeded scale/yaw variation. Use `EraseFoliageInBounds` to carve clean clearings around paths and landmarks.
5. **Landscape**: Use `ULandscapeEditorSubsystem` via `PythonScriptingTools.execute_python` for heightmap/weightmap import/export and target layer info creation.
6. **Mandatory Grounding & Visual Audit**: Verify landmarks and hero props with `VerifySceneContract` (`ground_contact` + `no_overlap`) and `CaptureOffscreenPOV` (including a high top-down overview shot to check flow and composition).
