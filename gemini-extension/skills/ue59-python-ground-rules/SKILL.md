---
name: ue59-python-ground-rules
description: Safe, undoable, crash-free Unreal Engine 5.9 Python 3.13 scripting guidelines (ported from InfHeartOS scripting discipline).
---

# UE 5.9 Python 3.13 Ground Rules (`PythonScriptingTools`)

1. **Use Dedicated Toolsets First**: Only drop to `PythonScriptingTools.execute_python` when composing multiple toolsets (`await call_tool(...)`) or accessing UE 5.9 `unreal` APIs without a dedicated toolset (e.g., `ULandscapeEditorSubsystem`, `UWidgetBlueprintEditorSubsystem`, `MovieSceneSequenceExtensions`).
2. **Respect AST Guardrails**: `PythonScriptingTools.execute_python` runs on the Game Thread inside an Undo transaction and **rejects blocking calls** (`time.sleep`, `requests`, `subprocess.run`). Never block the editor thread!
3. **Wrap Direct Mutations in Transactions**: When running standalone Python scripts, wrap mutations in `with unreal.ScopedEditorTransaction("Description"):` so Ctrl+Z cleanly reverts everything.
4. **Never Cache Raw `UObject` References Across Async/Map Changes**: Store string object paths (`/Game/...`) and re-resolve via `unreal.EditorAssetLibrary.load_asset(path)` or `unreal.get_editor_subsystem(...)`.
5. **Prefer Subsystems Over Legacy Libraries**:
   - Actors: `unreal.get_editor_subsystem(unreal.EditorActorSubsystem)`
   - Assets: `unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)`
   - Level: `unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)`
   - World/Camera: `unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)`
   - Landscape: `unreal.get_editor_subsystem(unreal.LandscapeEditorSubsystem)`
   - UMG: `unreal.get_editor_subsystem(unreal.WidgetBlueprintEditorSubsystem)`
6. **Introspect Live Before Guessing**: Call `PythonScriptingTools.search_symbols` / `get_symbol` to verify exact UE 5.9 Python method signatures.
7. **Coordinates & Units**: Left-handed, Z-Up, X-Forward, centimeters (`100 = 1m`), `unreal.Rotator(roll, pitch, yaw)` in degrees (double-check constructor order via `get_symbol`!).
