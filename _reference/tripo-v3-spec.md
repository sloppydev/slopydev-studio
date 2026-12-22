---
title: Tripo 3D V3 API Specification
type: reference
description: Authentication precedence, Tripo V3 OpenAPI endpoints, supported models, async polling rules, and 0-credit task resume policy.
---

# Tripo 3D V3 API Specification

SLOPYDEV integrates Tripo 3D via [slopydev_tripo_worker.py](../Plugins/InfHeartUnreal/Content/Bridge/slopydev_tripo_worker.py) and C++ toolset `InfHeartUnrealEditor.InfHeartTripoToolset`.

## 1. Authentication & Security Precedence
Credentials resolve in strict order (raw `tsk_...` keys are **never** logged, printed, or stored in `.uproject` or plaintext plugin files):
1. **Windows DPAPI override:** `%LOCALAPPDATA%\SlopyDev\tripo_auth.dat` (`CryptProtectData`, per-user encrypted).
2. **`tripo-cli` active profile:** `%USERPROFILE%\.tripo\config.json` (managed via `tripo login` browser OAuth and `tripo use <profile>`).
3. **Environment fallback:** `TRIPO_API_KEY` (+ optional `TRIPO_REGION=ov|cn`).

**Mandatory pre-flight rule:** Always call `InfHeartTripoToolset.TripoGetAuthStatus` (or `python Plugins/InfHeartUnreal/Content/Bridge/slopydev_tripo_worker.py status`) before submitting a paid job. Stop immediately if `authenticated != true` or `balance <= 0`.

## 2. Tripo V3 Endpoints & Regions
- **Global (`ov`):** `https://openapi.tripo3d.ai`
- **China (`cn`):** `https://openapi.tripo3d.com`

| Action | Method & Path | Key Fields |
|---|---|---|
| Verify auth & credits | `GET /v3/account/balance` | Returns `{ balance, frozen }` |
| Upload source image | `POST /v3/files` | Multipart `file` (PNG/JPG/WEBP ≤ 20 MB) → `file_token` |
| Text to 3D | `POST /v3/generation/text-to-model` | `prompt`, `model`, `pbr`, `texture`, `texture_quality`, `geometry_quality`, `face_limit`, `quad`, `style`, `negative_prompt` |
| Image to 3D | `POST /v3/generation/image-to-model` | `input: file_token`, `model`, `pbr`, `texture`, `texture_quality`, `geometry_quality`, `face_limit`, `quad`, `style` |
| Poll task status | `GET /v3/tasks/{task_id}` | `status` (`queued`/`running`/`success`/`failed`/`cancelled`/`banned`/`expired`), `progress` (0–100), `output` |
| Convert to FBX | `POST /v3/models/convert` | `{ input: task_id, format: "FBX" }` |

## 3. Current Official Model Versions
| Model ID | Alias | Use when |
|---|---|---|
| `P2-20260801` | `P2.0` *(default)* | Balanced production assets, fastest default quality |
| `v3.5-20261108` | `H3.5` | Highest-detail hero props and characters |
| `v3.1-20260211` | `H3.1` | Reliable high-detail alternative |
| `v3.0-20250812` | `H3.0` | Stable v3 baseline |
| `P1-20260311` | `P1.0` | Rapid low-latency blockout drafts |

## 4. Async Polling, Failure & 0-Credit Failover Rule
- Poll every `2.5s` (timeout `600s`). Record `task_id` into `runs/<task_id>/02_tripo_generate/manifest.json` **immediately** after submission.
- Inside Unreal, `TripoTextTo3D`, `TripoImageTo3D`, and `TripoDownloadAndImportTask` return a `jobId` immediately. Poll `TripoCheckJobStatus(jobId)` until `finished` is `true`; its `task_id` is what failover needs. Submitting an identical request while one is running returns the running job.
- Output URLs expire in ~5 minutes — download GLB/FBX + preview PNG + any separate PBR maps immediately on `success`.
- **Rate-limit / crash recovery:** If an agent stops after submission, the pickup agent MUST call `TripoDownloadAndImportTask(TaskId)` (or `slopydev_tripo_worker.py download-task --task-id <id>`) to avoid spending duplicate credits.
- Prefer `format="glb"` for direct UE 5.9 Interchange PBR import; use `format="fbx"` only when explicitly required.
