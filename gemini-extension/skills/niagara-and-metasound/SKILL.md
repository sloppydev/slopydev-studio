---
name: niagara-and-metasound
description: Authoring and debugging real-time UE 5.9 Niagara VFX systems and MetaSound procedural audio graphs using native NiagaraToolsets and MetaSoundToolset.
---

# Niagara VFX & MetaSound Audio in UE 5.9

## Niagara (`NiagaraToolsets`)
1. Always inspect existing system/emitter structure before adding modules (`describe_toolsets("NiagaraToolsets")`).
2. Keep real-time budgets tight: prefer GPU simulation for high-count ambient particles (with fixed bounds!), keep overdraw low, and use soft depth-fade materials for smoke/fire/fog.
3. After modifying emitters, modules, dynamic inputs, or renderers, run Niagara compile & automated issue diagnostics from `NiagaraToolsets`, and verify visually in the level with `InfHeartCaptureToolset.CaptureOffscreenPOV` or `SceneCaptureToolset.RecordViewport`.

## MetaSounds (`MetaSoundToolset`)
1. Inspect existing MetaSound inputs, outputs, and nodes before connecting pins.
2. Prefer clean modular sub-graphs (Trigger → Envelope/WavePlayer/Oscillator → Filter → Gain → Output) with exposed Gameplay parameters (e.g., `ImpactVelocity`, `PitchShift`, `Intensity`).
3. Verify zero log errors via `InfHeartDiagnosticsToolset.GetRecentLogs("Error", "MetaSound")`.
