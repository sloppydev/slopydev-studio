---
name: blueprint-and-gameplay-engineering
description: Authoring, refactoring, compiling, and PIE-testing UE 5.9 Blueprints (via BlueprintDslToolset), Enhanced Input assets, Gameplay Ability System (GAS), and C++ Live Coding.
---

# Blueprint & Gameplay Engineering in UE 5.9

## Preferred Tool Order
1. **Blueprint Logic**: Prefer **`BlueprintDslToolset`** (`Docs` → `Read` → `Edit` or `Write` → `Diff`) over wiring individual pins manually! It handles Events (`self.ReceiveBeginPlay`, `EnhancedInput|/Game/Input/IA_Move`, component dispatchers, custom events), Functions (`params`/`returns`/`locals`), `UserConstructionScript`, `Level Blueprints`, control flow, and clean automatic graph layout.
2. **Structural Blueprint Ops**: Use **`BlueprintToolset`** for `Create`, `AddComponent`, `AddVariable`, `SetVariableReplication`, `AddEventDispatcher`, `AddTimeline`, `AddInterface`, and `CompileBlueprint`.
3. **Enhanced Input**: Use **`InfHeartEnhancedInputToolset`**:
   - `CreateInputAction` (`Boolean`, `Axis1D`, `Axis2D`, `Axis3D`)
   - `CreateInputMappingContext`
   - `AddInputKeyMapping` (for WASD `Axis2D`: `W` = `bSwizzleYXZ: true`; `S` = `bSwizzleYXZ: true, bNegate: true`; `D` = default; `A` = `bNegate: true`).
4. **GAS**: Use **`GASToolsets`** (`AttributeSetToolset`, `GameplayAbilityToolset`, `GameplayCueToolset`, `AbilitySystemInspectorToolset`).
5. **C++ Changes**: Edit source files, then trigger **`LiveCodingToolset.CompileLiveCoding`** and check **`InfHeartDiagnosticsToolset.GetRecentLogs("Error", "LiveCoding")`**.

## Mandatory Verification Gate
- Compile every edited Blueprint (`BlueprintToolset.CompileBlueprint`).
- Verify `{"type":"blueprint_compiled", "blueprint_path":"/Game/..."}` via `InfHeartSpatialToolset.VerifySceneContract`.
- Run a quick PIE smoke test (`EditorAppToolset.StartPIE` → `SceneCaptureToolset.CaptureGameViewport` → `StopPIE` → `InfHeartDiagnosticsToolset.GetRecentLogs("Warning")`) to catch Accessed None and runtime issues.
