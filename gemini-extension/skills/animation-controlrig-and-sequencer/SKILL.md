---
name: animation-controlrig-and-sequencer
description: Authoring UE 5.9 Animation Blueprints (AnimBlueprintDslToolset), ControlRig setups, Sequencer shots, and automated motion/video verification via SceneCaptureToolset.
---

# Animation, ControlRig & Sequencer in UE 5.9

## Preferred Toolsets
1. **Animation Blueprints**: Use **`AnimBlueprintDslToolset`** (`Docs` → `Read` → `Edit`/`Write`) for clean AnimGraphs, State Machines, transition rules, blendspaces, and comments. Compile and verify `BS_UpToDate` afterward.
2. **ControlRig & Sequencer**: Use **`AnimationAssistantToolset`** (`SequencerDirectorToolset`, Python `ControlRig` tools, and Sequencer skills) plus UE 5.9's `MovieSceneSequenceExtensions` / `SequencerTools` via `PythonScriptingTools` for camera tracks, character tracks, and keyframes.
3. **Motion Verification**:
   - Capture multi-frame sequences or MP4 previews with **`SceneCaptureToolset`** (`RecordViewport` / `CaptureGameViewport`) or keyframe scrub + **`InfHeartCaptureToolset.CaptureOffscreenPOV`**.
   - Check character facing (+X forward in UE!), foot-ground contact (`VerifySceneContract` `ground_contact`), and camera framing across start, mid, and end frames.
