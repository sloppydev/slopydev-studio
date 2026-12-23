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
- **The Critic:** a game tester of its own, run by a Google model. It plays your game with real key presses, measures the animations frame by frame, tries to break and spam everything, and goes down a checklist of what the game should do. It also recommends what is missing, such as a sprint that feels fast, a parry, camera moves, a better interface or story moments. Agents call it by themselves and must fix what it finds. Type `/critic` to call it yourself. Reports, screenshots and logs are in `Saved/InfHeartUnreal/Playtests`. Put your own wishes for it in `.infheart/playtester.md`. It needs the Google sign-in.
- **The Producer:** say what you want, answer a few questions and walk away. It writes a plan, runs its own builder, has the Critic play every step, and only accepts what the Critic confirmed. It saves a version after each success, turns the Critic's best ideas into new tasks, goes back when the game gets worse, and restarts Unreal after a crash. Type `/produce` to start it and `/producer` to see how it goes. Runs, versions and reports are in `Saved/InfHeartUnreal`. It uses your builder's and Google's plan limits for as many hours as you allow.
- **The design playbook:** starting values for 15 genres and 12 feelings, from response times and hit pauses to colour, sound and pacing, marked by how well they are proved. The Producer plans with it and the Critic measures against it.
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

Everyone needs these:

| What | Details |
|---|---|
| Windows | 10 or 11, 64-bit |
| Unreal Engine | 5.9, from the [Epic Games Launcher](https://www.unrealengine.com/download) |
| Visual Studio 2022 | [Version 17.14](https://visualstudio.microsoft.com/vs/older-downloads/), fully updated, to build the plugin. In its installer, tick **Desktop development with C++** and **Game development with C++**. Under *Individual components*, also tick **Windows 11 SDK (10.0.26100)** and **.NET Framework 4.8 targeting pack**. |
| Python | [3.9 or newer](https://www.python.org/downloads/windows/). Tick **Add python.exe to PATH** in its installer. |
| An AI account | A paid plan for at least one: Google AI Ultra, Claude, ChatGPT or Grok |

The 3D model makers are optional. See [Optional: 3D models](#optional-3d-models).

## Install

**1. Get the files.** On this page, choose **Code > Download ZIP** and unzip it, or use Git:

```powershell
git clone https://github.com/sloppydev/slopydev-studio.git
```

**2. Open PowerShell in that folder.** In File Explorer, open the folder that contains `README.md`, click the address bar, type `powershell` and press Enter.

**3. Add the Python packages:**

```powershell
python -m pip install pillow websocket-client
```

**4. Close Unreal, then build the plugin.** This takes a few minutes and ends with `SUCCESS!`:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build_plugin.ps1
```

**5. Install it** for every Unreal 5.9 project:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_to_engine.ps1
```

Or in one project only:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_to_project.ps1 -ProjectFile "D:\MyGame\MyGame.uproject"
```

`-ExecutionPolicy Bypass` lets Windows run that one script. It doesn't change your PC's settings.

**6. Open Unreal** and click **SLOPYDEV** in the toolbar, or choose **Window > SLOPYDEV Studio**. Then [connect your AI](#connect-your-ai).

To update later, get the new files, close Unreal and repeat steps 4 and 5.

## Connect your AI

Click the status button at the top of the panel. Next to your AI, click **Install** or **Login**. A window opens that installs the official app if it's missing and starts the sign-in. When you're done, go back to the panel and click **Use**, or **Reconnect** if that AI is already active.

| Your plan | App it uses | Installed for you? |
|---|---|---|
| Google AI Ultra | Antigravity CLI (`agy`) | Yes |
| Claude Pro or Max | Claude Code | Yes |
| ChatGPT Plus or Pro | Codex | Yes, but install [Node.js](https://nodejs.org/) first if you don't have Codex yet |
| Grok | Grok Build | Yes |

To test it, open an empty level and ask: *"Place a cube at the centre of the level."*

## Optional: 3D models

You can skip this. Without it, the agent can still build with simple shapes and the assets you already have.

- **Direct3D on your own PC (free):** runs on your graphics card (only tested on NVIDIA). Needs [ComfyUI](https://github.com/Comfy-Org/ComfyUI) 0.49.0 or newer, and the [PixelArtistry Direct3D pack](https://github.com/pixelartistry/PixelArtistry-Direct3D-V3-1.1#install-windows), installed with its own installer. Start ComfyUI before you make a model. The workflow files are already included here. A low-memory mode aims at 8 GB cards; most testing was on an RTX 4090.
- **Direct3D on Google Colab:** uses your Colab compute units. Needs Ubuntu in WSL with Google's Colab tool: see [Running on Google Colab](_reference/direct3d-comfyui-spec.md#7-running-on-google-colab-blackwell).
- **Tripo (paid):** sign in with your Tripo account, or add your key, from the same menu at the top of the panel.

In the 3D Studio, **Health Check** tells you what is still missing. More detail: [Direct3D setup notes](_reference/direct3d-comfyui-spec.md).

## If something goes wrong

| What you see | What to do |
|---|---|
| "running scripts is disabled on this system" | Use the full command with `powershell -ExecutionPolicy Bypass -File`, as shown above. |
| "Unreal Engine 5.9 was not found" | Add `-EngineDir "D:\Path\To\UE_5.9"` to the command. It's the folder that contains `Engine`. |
| The build can't find a compiler or Windows SDK | Update Visual Studio 2022 and check the four items under [What you need](#what-you-need). Unreal 5.9 refuses some older compiler versions. |
| "Access to the path is denied" while installing | Close Unreal. If it still happens, open PowerShell as administrator, or install into one project instead. |
| "Compiled plugin not found" | Build first (step 4) and check that it ended with `SUCCESS!`. |
| No SLOPYDEV button in Unreal | Open **Edit > Plugins**, search for SLOPYDEV, tick it and restart Unreal. |
| The AI menu says "Install CLI" after you installed it | Restart Unreal, so that it sees the new app. |
| `npm` is not recognized (ChatGPT) | Install [Node.js](https://nodejs.org/), restart the Epic Games Launcher and Unreal, then click **Install** again. |
| Direct3D is offline | Start ComfyUI. SLOPYDEV looks for it at `http://127.0.0.1:8188`. |

Still stuck? [Open an issue](https://github.com/sloppydev/slopydev-studio/issues) with the last lines of the error. Remove any keys or private paths first.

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
