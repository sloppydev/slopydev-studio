# Exported ComfyUI API Workflows for SLOPYDEV Direct3D-V3 1.1

The files here work as they are. The worker fills in your pictures, cuts away every branch that is not used, and
adds its own texture pass (`slopydev_direct3d_graph.py`). You only need the steps below to replace a workflow.

Place your **ComfyUI API-format** JSON exports from `pixelartistry/PixelArtistry-Direct3D-V3-1.1` in this folder (or point SLOPYDEV's **Workflows Dir** setting at another folder):

1. Open ComfyUI (`>= 0.49.0`, listening on `http://127.0.0.1:8188`).
2. Enable **Settings → Enable Dev Mode Options**.
3. Load each workflow from `PixelArtistry_Direct3D11/` and click **Workflow → Export (API)** using these filenames:
   - `direct3d11_single_full_api.json` ← `PixelArtistry_Direct3D11_01_Full_Quality.json`
   - `direct3d11_single_lowvram_api.json` ← `PixelArtistry_Direct3D11_03_Low_VRAM.json`
   - `direct3d11_multiview_api.json` ← `PixelArtistry_Direct3D11_02_Pixal3D_MultiView.json`
   - `direct3d11_grey_clay_api.json` *(optional)* ← `PixelArtistry_Direct3D11_00_Grey_Clay_Image.json`
   - `direct3d11_native_api.json` *(optional zero-custom-node fallback)* ← `PixelArtistry_Direct3D11_05_Native_Single_or_MultiView.json`
