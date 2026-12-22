---
name: materials-lumen-and-lookdev
description: Physically calibrated PBR Material & Material Instance authoring, Lumen GI/Reflections lighting passes, SkyAtmosphere/Fog/Exposure balancing, and offscreen lookdev verification in UE 5.9.
---

# Materials, Lumen & Lookdev in UE 5.9

## PBR & Material Graph Discipline
1. **Master + Material Instance Architecture**: Author reusable master materials with named parameters via **`MaterialToolset`** (`ListExpressionClasses`, `AddExpression`, `ConnectExpressions`, `ConnectToOutput`, `LayoutExpressions`, `Recompile`, `GetStatistics`), and create fast variations via **`MaterialInstanceToolset`** (`SetScalarParameter`, `SetVectorParameter`, `SetTextureParameter`, `SetStaticSwitchParameter`).
2. **Physical Calibration**:
   - Dielectrics: `Metallic = 0.0`, `BaseColor` luminance roughly `0.04–0.85` (never crushed `0.0` pure black or blown-out `1.0` pure white).
   - Metals: `Metallic = 1.0`, `BaseColor` ≥ `0.5` tinted reflectance.
   - `Roughness` drives form readability — avoid uniform glossy plastic `0.5` across every surface; add micro-variation or texture breakup.
   - Use **`TextureGraphToolset`** when procedural PBR textures are needed.

## Lumen Lighting & Atmosphere Balance
- Standard outdoor stack: 1 `DirectionalLight` (Atmosphere Sun Light, Movable for Lumen), `SkyAtmosphere`, `SkyLight` (Real Time Capture enabled), `ExponentialHeightFog` (subtle volumetric fog), and an unbound `PostProcessVolume` with sane manual or clamped Auto Exposure (`Min/Max EV100`).
- Tune lights cleanly via **`InfHeartBatchEditToolset`** (`set_light` with Kelvin `temperature`, `intensity`, `attenuation_radius`, `cast_shadows`).
- Always verify lookdev non-destructively using **`InfHeartCaptureToolset.CaptureActiveViewportClean`** and **`CaptureActorMultiAngle`** after shader compilation (`GetEditorDiagnostics.shaders_compiling_remaining == 0`).
