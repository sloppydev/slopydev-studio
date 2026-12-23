---
title: Local Direct3D-V3 1.1 (ComfyUI) Reference Spec
type: reference
description: Setup, API workflow filenames, Nano Banana clean-reference prompt templates, and async job lifecycle for free local 3D generation.
---

# Local Direct3D-V3 1.1 (ComfyUI) Specification

Free local 3D mesh generation backend powered by [PixelArtistry-Direct3D-V3-1.1](https://github.com/pixelartistry/PixelArtistry-Direct3D-V3-1.1) running on a local ComfyUI server. Alternative to paid Tripo Cloud (`tripo_cloud`).

## 1. Local ComfyUI Server & Config
- **Default API URL:** `http://127.0.0.1:8188` *(avoid port `8000` — UE 5.9 MCP listens on `127.0.0.1:8000/mcp`)*
- **Config file:** `%LOCALAPPDATA%\SlopyDev\direct3d_config.json` (managed by `Direct3DConfigure` or SLOPYDEV Subscriptions popover; also holds the user's `always_use_direct3d` and `colab_in_pipeline` switches, which agents must not change)
- **Worker scripts** in `Plugins/InfHeartUnreal/Content/Bridge/`: `slopydev_comfyui_direct3d_worker.py` (commands), `slopydev_direct3d_jobs.py` (ComfyUI jobs), `slopydev_direct3d_graph.py` (workflow changes and texture pass), `slopydev_direct3d_images.py` (reference pictures), `slopydev_direct3d_aim.py` (the angle a picture was drawn from), `slopydev_direct3d_cli.py` (options), `slopydev_direct3d_colab.py` and `slopydev_colab_host.py` (Google Colab, section 7)
- **Minimum requirements:** ComfyUI `>= 0.49.0`, 64-bit Python 3.12, `Install-Direct3D-V3-1.1.bat` installed custom nodes & weights.
- **Hardware guidance (RTX 4090 / 32 GB RAM):** 24 GB VRAM handles `full_quality_bf16` easily, but 4-view can peak ~51 GB system RAM — use `low_8gb` or a 40+ GB Windows pagefile on 32 GB RAM machines.

## 2. Workflow Files (included)
The workflow files SLOPYDEV needs are already in `Plugins/InfHeartUnreal/Content/Bridge/workflows/`, so there is nothing to export. Only the grey clay refiner is not included; it is optional. To replace a workflow with your own version, export it from ComfyUI in API format under the same filename: see the [steps in that folder](../Plugins/InfHeartUnreal/Content/Bridge/workflows/README.md).

| Mode / Profile | Required Filename | Upstream Source Workflow |
|---|---|---|
| Single-View (`full_quality_bf16`) | `direct3d11_single_full_api.json` | `01_Full_Quality_BF16_SingleView.json` |
| Single-View (`low_8gb`) | `direct3d11_single_lowvram_api.json` | `03_Low_VRAM_8GB_SingleView.json` |
| 4-View Sheet (`pixal3d`) | `direct3d11_multiview_api.json` | `02_Pixal3D_MultiView.json` |
| Optional Grey Clay Refiner | `direct3d11_grey_clay_api.json` | `00_Grey_Clay_Image.json` |
| Optional Native Single/Multi | `direct3d11_native_api.json` | `05_Native_Single_or_MultiView.json` |

## 3. How a Job Runs
1. **SCULPT** (`patch_sculpt_graph`): TRELLIS.2 (one picture) or Pixal3D MultiView (4-view sheet) makes a rough mesh, and Direct3D-V3 1.1 refines it at 1536 detail (`low_8gb`: 1024). It saves two meshes: one of at most 150,000 triangles, and a `_highpoly` one of 1,500,000 to bake from. Node previews are never used as results.
2. **AIM** (`find_aim`, one picture only, about 15 seconds): the sculpt always faces front, but the picture may show the object turned or from above. The sculpt is rendered from many angles and the one whose inner edges match the picture is used to project the colours (`picture_yaw`, `picture_pitch` in the result). If no angle is clearly better, straight from the front is used. Range: 60 degrees to each side, 0 to 38 degrees from above.
3. **FINISH** (`build_finish_graph`, about 30 seconds): simplify to the target triangle count, unwrap UVs, bake normals and occlusion from the high-poly mesh, and project the reference picture(s) as colour. With one picture, the back is coloured from the mirrored front, and the strips between front and back get soft colours grown from the edges.
4. **Check:** `alignment` compares the mesh outline with the picture outline. Under 0.80 a warning says the colours may be misplaced.
5. **Import:** a `game_ready` mesh gets LODs and collision, but no second cleanup in Unreal, because recomputed normals would not match its normal map.

If the texture pass fails, the plain mesh is imported and `warnings` says why.

## 4. Health Check, Generators and the Provider Switch
- `Direct3DHealthCheck` (or `slopydev_comfyui_direct3d_worker.py health`) reports `readyForSingleView`, `readyForMultiView`, `canTexture`, `missingModels`, and `availableGenerators`: the generators whose nodes **and** model files are installed. Leave the generator empty unless you need a specific one. If the one asked for cannot run, TRELLIS.2 is used and `warnings` says so.
- **`alwaysUseDirect3D: true`** means the user turned on "Smart free 3D" in the cockpit. Take the first that fits, without asking:
  1. **Reuse** a project asset that matches the size and style.
  2. **Build it yourself** when it is simple or needs exact sizes (walls, floors, stairs, arches, pillars, crates, modular kits): Geometry Script in Unreal, or Blender if connected. Save a real StaticMesh with UVs, material and collision under `/Game/GeneratedAssets/Built/<AssetName>`.
  3. **Direct3D** when it is organic, ornate or worn, or has to match a picture (creatures, characters, statues, hero props). If ComfyUI is offline, ask the user to start it.

  A method the user names wins, but Tripo generation is refused while the switch is on. Only the user changes this switch. Resuming an already paid `tripo_task_id` still works.

## 5. Reference Picture Rules
Direct3D is **image-to-3D only**. For text requests, generate the picture first (Google AI Ultra `image-generator` / Nano Banana):
1. **Single view: exactly straight from the front, at eye level.** Not three-quarter: the picture is projected onto the mesh from the front, so an angled view puts every colour in the wrong place.
2. **Plain light background** with no floor, props or ground shadow.
3. **Flat, even light.** Highlights and shadows in the picture end up painted on the model.
4. **Whole subject, centred, about 10-15% padding.** Nothing cropped.
5. **Solid silhouette:** no floating particles, smoke, loose hair strands or clear glass.
6. **Characters:** neutral A-pose. Prefer a 4-view sheet, in the order **`Front | Left | Back | Right`**, same scale, with a clear gap of background between views. Views may have different widths: the worker finds the gaps. Four separate pictures also work and are joined in that order.
7. **Optional grey-clay picture** (`ClayRefinerImagePath`): same subject, pose, size and framing. Without one, a grey version is made automatically.

## 6. Job Lifecycle
- `Direct3DSingleView` / `Direct3DMultiView` return a `jobId` at once. A full-quality run takes about 30 minutes on an RTX 4090. Poll `Direct3DCheckJobStatus(JobId)` about once a minute. Starting the same request again returns the running job.
- There is no time limit for waiting in ComfyUI's queue. A running job is given 2 hours; after that SLOPYDEV stops waiting but does not cancel it.
- After a restart or failover: `Direct3DImportCompletedJob(PromptId)`, or `latest` for the newest SLOPYDEV job. Store `comfyui_prompt_id` in `STATUS.md`. ComfyUI forgets its job list when it restarts, but finished meshes stay in its `output` folder.
- `Direct3DCancelJob(JobId)` stops one job, queued or running, and leaves other jobs in the queue alone.
- Seeds are fixed, so the same picture gives the same mesh. Pass `Seed` for a variation.
- `TargetPolycount`: `-1` = saved default (25,000), `0` = 150,000, the most Unreal's importer handles safely.

## 7. Running on Google Colab (Blackwell)
Optional, off by default, and it uses the user's Colab compute units. The same job runs on a rented G4 machine (RTX PRO 6000 Blackwell, 96 GB) instead of this PC.
- **Pipeline checkbox** "Run on Google Colab" (`colab_in_pipeline`): every single-view and 4-view job uses Colab, also those started by agents. Only the user changes it. ComfyUI on this PC may then be offline.
- **Per job:** `RunOn` = empty (follow the checkbox), `local` or `colab`. Agents leave it empty unless the user asked for one.
- **Fallback:** if there is no machine (no G4 free, no units, not signed in), the job runs on this PC and `warnings` says why. Set `colab_fallback_local` to `false` in the config file to stop instead. A sculpt that already started on Colab is not repeated here.
- **Result fields:** `ran_on` (`local` or `colab`) and `colab_minutes`. A Colab job cannot be resumed with `Direct3DImportCompletedJob`: the machine is gone.
- **Needs:** Ubuntu in WSL with Google's tool (`uv tool install google-colab-cli`), and one sign-in by the user ("Sign in to Colab" in the 3D Studio). The **Colab box must be ticked** on Google's permissions page, otherwise Colab answers 401.
- **How it works:** `slopydev_colab_host.py` runs in WSL. It rents the machine, installs ComfyUI v0.49.0 (checked commit), downloads the same model files from Hugging Face (about 19 GB, plus 6 GB for 4-view), and forwards the port. The worker then uses it like a local ComfyUI. Every job rents its own machine, and Colab refused a second graphics machine while one was running (tested 2026-12-22), so a second Colab job started meanwhile falls back to this PC.
- **Other cards:** `colab_gpu` in the config file can name another card, but not `T4`: it is far too slow for 1024 detail, and PyTorch's solver library has no code for it, so the texture step fails (tested 2026-12-22). The G4 is covered by that library.
- **Switching off:** the machine is stopped when the job ends, fails or is cancelled, and also when the worker is killed, because the host stops it as soon as its stdin closes. If Colab does not confirm the stop, `warnings` says so. If this PC loses power or its connection, the machine gets no sign of life any more and ends itself after 10 minutes. To look for yourself: Runtime > Manage sessions on colab.research.google.com.
