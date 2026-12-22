---
name: umg-mvvm-and-slate-testing
description: Building responsive UE 5.9 UMG/CommonUI Widget Blueprints, MVVM ViewModels, static hierarchy audits, and live automated UI testing via SlateInspectorToolset.
---

# UMG, CommonUI, MVVM & Automated Slate Testing

## Authoring Workflow
1. **Widget Tree Construction**: Use `UWidgetBlueprintEditorSubsystem` (47 `PythonCallable` methods via `PythonScriptingTools`: `CreateWidgetBlueprint`, `CreateAndAddWidget`, `MoveWidget`, `WrapWidgets`, `RemoveWidget`, `BindToEventProperty`, `CreateWidgetAnimation`, `ExportWidgetPreviewToPNG`, `CompileWidgetBlueprint`).
2. **Data Binding**: Prefer **`MVVMToolset`** ViewModels over expensive per-frame Blueprint Property Bindings!
3. **CommonUI**: For menus/focus/gamepad-ready navigation, inspect and manage activatable widgets with **`CommonUIToolset`**.
4. **Static Audit**: Run **`WidgetStaticAnalysisToolset`** (`DescribeWidget`, `GetWidgetTreeDepth`, `TraceWidgetPropertyOverrides`, `GetWidgetConnectionMap`, `GetViewModelConnectionMap`) to keep hierarchy depth lean and verify clean bindings.
5. **Live Automated UI Verification**: Use **`SlateInspectorToolset`** (`Snapshot`, `GetUMGInfo`, `Screenshot`, `Click`, `Hover`, `Type`, `PressKey`, `WaitFor`) during PIE or editor preview to prove every button, layout anchor, and input path works end-to-end!
