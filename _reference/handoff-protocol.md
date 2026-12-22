---
title: Multi-Agent Handoff, Failover & Swarming Protocol
type: reference
description: File-based claiming, LOCK.json lease TTLs, rate-limit failover pickup, UE editor write serialization, and strict layered context rules.
---

# Multi-Agent Handoff, Failover & Swarming Protocol

Applies to every agent operating in this workspace: **Antigravity, Gemini CLI, Codex, Claude Code, Grok, and Hermes**. State lives strictly on disk so any model can stop at any boundary and another model can resume cold.

## 1. Layered Context Loading (Hard Budget ≤ 8,000 Tokens/Step)
Before acting, load **only**:
1. Root [AGENTS.md](../AGENTS.md)
2. Active stage's `NN_<stage>/CONTEXT.md`
3. The exact `_reference/*.md` file(s) listed under that stage's `## Inputs`
4. Active run's `runs/<task_id>/STATUS.md` + the prior stage's output artifact and `check.md`

**Forbidden:** reading unrelated `runs/*/` folders, reading `Plugins/` source files during asset pipeline runs, scanning `Build/`, or loading all of `_reference/`.

## 2. Run Lifecycle & `STATUS.md` Schema
Every task starts by copying `_templates/run-template/` to `runs/<task_id>/` (kebab-case slug, e.g. `runs/walnut-lounge-chair/`).

`STATUS.md` YAML frontmatter values:
- `status`: `briefed` | `in_progress` | `handoff_needed` | `blocked` | `complete`
- `current_stage`: `01_brief` | `02_tripo_generate` | `03_unreal_import` | `04_retopo_lod` | `done`
- `claimed_by`: agent identifier (e.g. `antigravity`, `gemini-cli`, `codex`, `claude-code`, `hermes`)
- `model`: exact model string
- `lease_expires_utc`: ISO-8601 UTC timestamp (`now + 15 minutes`)
- `tripo_task_id`: populated immediately on Tripo submit so failover never double-bills
- `failover_count`: integer incremented on every cross-agent pickup
- `last_error`: empty or concise reason (`rate_limit`, `quota_exhausted`, `ue_disconnected`, etc.)

After any state change, `runs/_index.md` is rebuilt automatically by `_tools/swarm_lock.py` (which reads live `status`, `current_stage`, and `claimed_by` straight from `STATUS.md` as the single source of truth). Manual rebuild: `python -I _tools/index.py runs`.

## 3. Parallel Swarming & Deterministic Lock CLI (`_tools/swarm_lock.py`)
Parallel agents work on **separate** `runs/<task_id>/` folders simultaneously without stepping on each other:
1. **Initialize a run:** `python -I _tools/swarm_lock.py init <task_id> --title "<Title>" --desc "<Summary>"`
2. **Claim a stage (one winner per run, 15m TTL):**
   - Stages `01`–`02` (parallel): `python -I _tools/swarm_lock.py claim <task_id> --agent <agent> --model <model> --stage <NN_stage>`
   - Stages `03`–`04` (serializes live UE 5.9 writes via `runs/.ue-editor.lock`, 5m TTL): add `--editor-lock`
   - Prints a `lock_token` that identifies your session. Keep it: `claim --token` renews the lease, and `complete`, `handoff`, and `release` reject any other session (exit code `2`, `not_lock_holder`). Lost it? Wait for the lease to expire and claim again, or a human can run `release <task_id> --force`.
   - Rejects with exit code `2` (`run_locked`) if held by any other session with an unexpired lease, even one using the same agent name; automatically recovers expired leases and increments `failover_count`.
3. **Inspect active swarm state:** `python -I _tools/swarm_lock.py status`

## 4. Rate-Limit Failover & Mid-Pipeline Pickup
- **Graceful stop (hitting 429 / quota / turn limit):**
  Run `python -I _tools/swarm_lock.py handoff <task_id> --token <lock_token> --reason rate_limit --tripo-task-id <id> --note "<progress>"`
  (atomically saves `tripo_task_id`, sets `status: handoff_needed`, clears locks, appends Handoff Log, and updates `runs/_index.md`).
- **Cold pickup by the next agent:**
  1. Read `AGENTS.md` → run `python -I _tools/swarm_lock.py status` (or read `runs/_index.md`).
  2. Verify the previous stage's `check.md` starts with `pass`.
  3. Run `swarm_lock.py claim ...` (auto-increments `failover_count`), load ONLY the active stage's `CONTEXT.md` + its listed inputs, and resume (if `tripo_task_id` is set in Stage 02, run `download-task` to spend **0 duplicate credits**).

## 5. Stage Check Gate (`check.md`)
Every stage writes `runs/<task_id>/<NN_stage>/check.md` beside its output (line 1 MUST be `pass` or `fail: <reason>`), then finalizes via:
`python -I _tools/swarm_lock.py complete <task_id> --token <lock_token> --stage <NN_stage> --next <next_stage|done>`
- **Hard stop:** `swarm_lock.py complete` exits with code `2` if `check.md` is missing or line 1 is not `pass`.
