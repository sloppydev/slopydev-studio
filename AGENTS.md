# SLOPYDEV Studio for Unreal Engine 5.9 (ICM Workspace)

Multi-agent ICM workspace driving Unreal Engine 5.9 (folder: `INFHEART_UE_ENGINE_DIR`, or found by `scripts/engine_path.ps1`), Tripo 3D V3 generation, direct PBR import, Geometry Script mesh cleanup, and StaticMesh auto-LODs.

## Where Things Live

| Path | Role | Purpose |
|---|---|---|
| [CONTEXT.md](CONTEXT.md) | L1 Catalog | Pipeline overview, run lifecycle, and held UE runtime boundaries |
| [_reference/CONTEXT.md](_reference/CONTEXT.md) | L3 Factory | Stable UE 5.9, Tripo V3, retopo/LOD, MCP, and handoff specs |
| `01_brief/` → `04_retopo_lod/` | L2 Contracts | Numbered stage `CONTEXT.md` files (`Inputs -> Process -> Outputs -> Check`) |
| `runs/` ([_index.md](runs/_index.md)) | L4 Product | Isolated per-asset/task swarm folders (`STATUS.md`, `LOCK.json`, stage outputs) |
| `_templates/run-template/` | Template | Copy this folder to start any new run (`runs/<task_id>/`) |
| `_tools/` | ICM Tooling | `swarm_lock.py` (lock/handoff/gate CLI), `links.py`, `index.py`, `viz.py` |
| `Plugins/InfHeartUnreal/` | UE Runtime | Held in place (required by UAT `BuildPlugin` & C++ `Plugin->GetContentDir()`) |
| `mcp-bridge/`, `gemini-extension/`, `scripts/` | External/Build | Held in place (referenced by `~/.gemini/config/mcp_config.json` & extension link) |

## Route By What Just Happened

| If | Go to | Stop at |
|---|---|---|
| starting a new 3D asset run | Copy `_templates/run-template/` → `runs/<task_id>/`, open [01_brief](01_brief/CONTEXT.md) | `01_brief/check.md` (`pass`) |
| `01_brief/check.md` is `pass` | [02_tripo_generate](02_tripo_generate/CONTEXT.md) | `02_tripo_generate/check.md` (`pass`) |
| `02_tripo_generate/check.md` is `pass` | [03_unreal_import](03_unreal_import/CONTEXT.md) | `03_unreal_import/check.md` (`pass`) |
| `03_unreal_import/check.md` is `pass` | [04_retopo_lod](04_retopo_lod/CONTEXT.md) | `04_retopo_lod/check.md` (`pass`) |
| picking up mid-pipeline / status check | Read [runs/_index.md](runs/_index.md) and target `runs/<task_id>/STATUS.md` | Next incomplete stage's check |
| editing general UE level/BP/C++ (non-Tripo) | Read [_reference/ue59-conventions.md](_reference/ue59-conventions.md) + [_reference/mcp-tool-schemas.md](_reference/mcp-tool-schemas.md) | Vera QA contract check |
| validating workspace links or indexes | Run `python -I _tools/index.py runs _reference` and `python -I _tools/links.py --skip Build --skip Plugins` | `0 broken` |

## Multi-Agent Handoff & Swarming Protocol

Applies equally to **Antigravity, Gemini CLI, Codex, Claude Code, Grok, and Hermes** (full schema: [_reference/handoff-protocol.md](_reference/handoff-protocol.md)):

1. **Strict Layered Context Loading (≤ 8,000 tokens/step):** Load **ONLY** this `AGENTS.md` + the active stage's `CONTEXT.md` + its listed `_reference/*.md` inputs + the active run's `STATUS.md` and prior stage output/`check.md`. Never slurp `Plugins/`, `Build/`, unrelated `runs/*/`, or all of `_reference/`.
2. **Parallel Swarm Isolation (`LOCK.json`):** Claim/release runs via `python -I _tools/swarm_lock.py init|claim|complete|status` (15-min `LOCK.json` TTL). `claim` prints a `lock_token`; pass it as `--token` to renew, `complete`, `handoff`, or `release`. Never edit a run whose `LOCK.json` is unexpired. Stages `01`–`02` run in parallel; stages `03`–`04` pass `--editor-lock` to serialize UE 5.9 writes via `runs/.ue-editor.lock` (5-min TTL).
3. **Rate-Limit Failover & Cold Pickup:** On rate limit/quota hit, run `python -I _tools/swarm_lock.py handoff <task_id> --token <lock_token> --reason rate_limit --tripo-task-id <id>` (saves `tripo_task_id` for **0 duplicate credits**, sets `handoff_needed`, releases locks). Any successor runs `claim` to pick up cleanly with `failover_count++`.
4. **Hard Check Gate:** `swarm_lock.py complete` refuses to advance until `<NN_stage>/check.md` starts with `pass` on line 1.
