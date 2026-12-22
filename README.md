# SLOPYDEV Studio for Unreal Engine 5.9

![SLOPYDEV building a campsite in Unreal, sped up](docs/demo/preview.webp)

*One message in a new, empty project. Claude built this campsite in about 21 minutes; the preview is cut and sped up.*

The full one-minute clip (no sound):

https://github.com/user-attachments/assets/2545789b-7a32-4fc6-aea3-9bf46179a069

An AI studio inside the Unreal editor. Chat with an AI agent in a docked panel, and it builds in your open level: it places and edits actors, writes Blueprints and C++, makes 3D models and checks its own work.

You use the AI plans you already pay for. SLOPYDEV runs the official command-line apps, and each person signs in with their own account. No keys or sign-ins are stored in this repository.

> **Early version, Windows only.** Agents change your project for real. Use source control or a backup, and try it in a test project first.

## What it does

- **Pick your AI:** Google AI Ultra, Claude, ChatGPT or Grok, switchable in the panel.
- **Unreal tools:** 8 SLOPYDEV toolsets on top of Unreal 5.9's own MCP toolsets.
- **3D models, two ways:**
  - **Direct3D-V3 1.1:** free, runs on your own graphics card through ComfyUI, or on a rented Google Colab machine that uses your Colab units.
  - **Tripo:** paid cloud service with your own Tripo account.
- **Smart free 3D:** a switch that makes agents reuse what you have, build simple shapes themselves, and use Direct3D only for detailed models. It never spends Tripo credits.
- **Import included:** materials, LODs and collision are set up for you.
- **Slopy:** a desk pet that types and drools while the agent works. Type `/pet` to hide it.

## Screenshots

The finished campsite:

![A campsite at night with a fire, log seats, a tent and pine trees](docs/demo/campsite.jpg)

![The same campsite from further back](docs/demo/campsite-wide.jpg)

SLOPYDEV at work next to the level, with Slopy at the bottom right:

![The Unreal editor and the SLOPYDEV panel side by side, by day](docs/demo/building-by-day.jpg)

![The same view after the agent added the night sky and firelight](docs/demo/building-by-night.jpg)

| Pick your AI | 3D studio | Ready-made wizards |
|---|---|---|
| ![The AI menu with Google, Claude, ChatGPT and Grok](docs/demo/pick-your-ai.png) | ![The 3D studio window](docs/demo/3d-studio.png) | ![The list of slash commands](docs/demo/slash-wizards.png) |

When it's done, it suggests next steps and keeps an undo button ready:

![Suggested next steps and the undo button](docs/demo/next-steps-and-undo.png)

## What you need

- Windows 10 or 11, 64-bit
- Unreal Engine 5.9
- Visual Studio 2022 with the C++ tools (MSVC 14.44), to build the plugin
- Python 3.9 or newer on your PATH, with `pip install pillow websocket-client`
- A paid plan or account for at least one of the AIs above
- For free local 3D: [ComfyUI](https://github.com/Comfy-Org/ComfyUI) 0.49.0 or newer with [PixelArtistry-Direct3D-V3-1.1](https://github.com/pixelartistry/PixelArtistry-Direct3D-V3-1.1) installed. See the [Direct3D setup notes](_reference/direct3d-comfyui-spec.md).

## Install

Close Unreal first. Then, in PowerShell in this folder:

```powershell
.\scripts\build_plugin.ps1
```

```powershell
.\scripts\install_to_engine.ps1
```

The scripts find Unreal 5.9 by themselves. If they can't, add `-EngineDir "D:\Path\To\UE_5.9"` or set `INFHEART_UE_ENGINE_DIR`.

To install it in one project only, use this instead of the second command:

```powershell
.\scripts\install_to_project.ps1 -ProjectFile "D:\MyGame\MyGame.uproject"
```

Open Unreal, open the **SLOPYDEV** tab, and sign in to your AI from the menu at the top.

## How much the agent may do

The mode menu under the chat box sets this. For Claude:

| Mode | What happens |
|---|---|
| **Auto** (default) | Works on its own; Claude's own safety check can still block risky steps. |
| **Accept Edits** | May change files; other tools are refused unless you allowed them in Claude Code. |
| **Plan** | Only plans; changes nothing. |
| **Ask** | Refuses anything that needs your OK, because the panel can't show Claude's questions yet. |
| **Full Auto** | Skips every safety check. Use it only in a project you can afford to lose. |

The other AIs have similar modes with their own rules.

## Known limits

- With a single picture, Direct3D paints the mirrored front onto the back of the model. Use a 4-view sheet for anything seen from behind.
- A full-quality Direct3D model takes about 30 minutes on an RTX 4090.
- Only tested on Windows with Unreal Engine 5.9.

## For developers and agents

AI agents working on this repository start at [AGENTS.md](AGENTS.md).

| Folder | What it is |
|---|---|
| `Plugins/InfHeartUnreal/` | The Unreal plugin: C++ toolsets, the panel (`Content/WebUI`) and the Python workers (`Content/Bridge`) |
| `mcp-bridge/`, `gemini-extension/` | Connects outside command-line agents to the open editor, plus 10 Unreal skills |
| `_reference/`, `01_brief/` to `04_retopo_lod/`, `runs/` | The step-by-step 3D asset pipeline that agents follow |
| `scripts/`, `_tools/`, `tests/` | Build, install, checks and tests |

```powershell
python -m pytest tests
```

```powershell
python -I _tools/links.py --skip Build --skip Plugins
```

## License

[MIT](LICENSE). The ComfyUI workflows come from PixelArtistry; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
