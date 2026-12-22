#!/usr/bin/env python3
"""
SLOPYDEV Global Agent Error Log, Nature-Aware Resolution Tracker & Digest Compiler
==================================================================================

Append-only global ledger:
  %LOCALAPPDATA%\\SlopyDev\\logs\\agent_errors.jsonl
Manual / code-fix resolution registry:
  %LOCALAPPDATA%\\SlopyDev\\logs\\error_resolutions.json
Compiled human/AI-ready Markdown digest:
  %LOCALAPPDATA%\\SlopyDev\\logs\\error_digest.md

Nature-Aware Resolution Intelligence:
  - engine_noise         -> ignored_noise (benign UE boot noise like LogFab EOS)
  - env_or_auth          -> solved_env once health/auth succeeds after last error, else open_env
  - mcp_tool_error /
    ue_compile_error     -> self_healed if agent recovered in-turn/session; promoted to
                            friction_recurring when self-healed repeatedly (>=3x) so wasted
                            retries still get fixed in prompts/schemas; open if unrecovered
  - bridge_crash /
    agent_loop_or_abort  -> NEVER auto-closed by retrying; only solved_in_code when a fix
                            record covers the plugin version/timestamp; automatically flagged
                            as regression if it recurs after a fix!
  - asset_3d_error       -> env_or_auth if offline/credits/missing workflows, else open/self_healed

CLI subcommands:
  log           Append a single error or resolution event (JSON via stdin or flags)
  harvest       Retroactively mine UE Saved/InfHeartUnreal/Sessions, Saved/Logs, and CLI transcripts
  digest        Compile deduplicated nature-aware digest (--json or --markdown, optional --out)
  mark-solved   Record a code fix or ignore rule for a signature (watches automatically for regressions)
  reopen        Remove a solved/ignored override for a signature
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import sys
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

# Force UTF-8 on stdio so Windows cp1252 ("charmap") never crashes
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

CURRENT_PLUGIN_VERSION = "2.5.0"
CHAT_PROVIDERS = frozenset({"google", "claude", "chatgpt", "grok"})
MAX_LEDGER_BYTES = 20 * 1024 * 1024  # Rotate cleanly at 20 MB

# Built-in registry of SLOPYDEV bugs already fixed in code (used to distinguish historical
# solved bugs from open bugs AND automatically detect regressions on newer versions).
BUILTIN_KNOWN_FIXES: List[Dict[str, Any]] = [
    {
        "match_regex": r"cannot\s+send\s+prompt:\s*gemini\s+cli\s+acp\s+session\s+is\s+not\s+ready",
        "fixed_in_version": "2.5.0",
        "fixed_at": "2026-12-22T15:00:00Z",
        "fix_commit": "pending",
        "fix_note": "The cockpit now holds an early message and sends it when the agent is ready.",
        "nature": "bridge_crash",
    },
    {
        "match_regex": r"cli\s+provider\s+exited\s+\(1073807364\)",
        "fixed_in_version": "2.5.0",
        "fixed_at": "2026-12-22T15:00:00Z",
        "fix_commit": "pending",
        "fix_note": "Not a crash: Windows closed the agent, such as at shutdown. The plugin no longer logs it.",
        "nature": "engine_noise",
    },
    {
        "match_regex": r"the\s+following\s+properties\s+could\s+not\s+be",
        "fixed_in_version": "2.5.0",
        "fixed_at": "2026-12-22T15:00:00Z",
        "fix_commit": "pending",
        "fix_note": "slopydev_mcp_relay.py asks again for the properties that can be read.",
        "nature": "mcp_tool_error",
    },
    {
        "match_regex": r"charmap['\"]?\s+codec\s+can'?t\s+encode",
        "fixed_in_version": "2.1.1",
        "fixed_at": "2026-12-20T06:30:00Z",
        "fix_commit": "3241eb5",
        "fix_note": "Forced UTF-8 stdio reconfigure + json.dumps(..., ensure_ascii=True) across all Python ACP/3D/MCP bridges.",
        "nature": "bridge_crash",
    },
    {
        "match_regex": r"unexpected\s+token.*settings\.json.*not\s+valid\s+json",
        "fixed_in_version": "1.2.0",
        "fixed_at": "2026-12-19T02:30:00Z",
        "fix_commit": "726e22b",
        "fix_note": "Stopped writing UTF-8 BOM to ~/.gemini/settings.json and switched to clean UTF-8 without BOM.",
        "nature": "bridge_crash",
    },
    {
        "match_regex": r"expected\s+object\s+parameter:\s*arguments",
        "fixed_in_version": "2.5.0",
        "fixed_at": "2026-12-22T14:00:00Z",
        "fix_commit": "pending",
        "fix_note": "slopydev_mcp_relay.py puts the call into the right shape before Unreal sees it. The 2.0.0 fix only asked the agent.",
        "nature": "mcp_tool_error",
    },
    {
        "match_regex": r"logfab.*eos_(invalidauth|auth_exchangecodenotfound)",
        "fixed_in_version": "1.3.0",
        "fixed_at": "2026-12-19T23:55:00Z",
        "fix_commit": "726e22b",
        "fix_note": "Filtered Epic/Fab boot EOS auth noise out of diagnostics & Auto-Fix trigger.",
        "nature": "engine_noise",
    },
    {
        "match_regex": r"recursionguard\s*==\s*1.*taskgraph",
        "fixed_in_version": "2.3.1",
        "fixed_at": "2026-12-22T02:55:00Z",
        "fix_commit": "pending",
        "fix_note": "Switched Direct3D & Tripo post-generation Interchange imports from AsyncTask(GameThread) to ExecuteOnGameThread (FTSTicker) so UE 5.9 Interchange never recurses TaskGraph.",
        "nature": "bridge_crash",
    },
]


# ---------------------------------------------------------------------------
# Paths & Persistence
# ---------------------------------------------------------------------------

def log_dir() -> pathlib.Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = pathlib.Path(base) / "SlopyDev" / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def ledger_path() -> pathlib.Path:
    return log_dir() / "agent_errors.jsonl"


def resolutions_path() -> pathlib.Path:
    return log_dir() / "error_resolutions.json"


def digest_md_path() -> pathlib.Path:
    return log_dir() / "error_digest.md"


def harvest_state_path() -> pathlib.Path:
    return log_dir() / "harvest_state.json"


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(ts: str) -> Optional[dt.datetime]:
    raw = (ts or "").strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        return dt.datetime.fromisoformat(raw).astimezone(dt.timezone.utc)
    except Exception:
        return None


def parse_semver(ver: str) -> Tuple[int, int, int]:
    m = re.match(r"^\s*v?(\d+)\.(\d+)(?:\.(\d+))?", str(ver or ""))
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def emit_json(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=True) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# Normalization, Fingerprinting & Error Nature Classification
# ---------------------------------------------------------------------------

def normalize_signature(message: str, tool_name: str = "", source: str = "") -> Tuple[str, str]:
    """Produces (sig_id, normalized_signature) by stripping volatile paths, UUIDs, numbers & timestamps."""
    raw = (message or "").strip()
    # Keep first meaningful line (or 220 chars) so stack traces collapse into one root cause
    first_line = ""
    for ln in raw.splitlines():
        s = ln.strip()
        if s:
            first_line = s
            break
    text = first_line[:240] if first_line else raw[:240]

    # Strip ANSI escape codes
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)
    # Scrub timestamps, UUIDs, hex pointers, absolute Windows/POSIX paths, line numbers
    text = re.sub(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?", "<TS>", text)
    text = re.sub(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "<UUID>", text)
    text = re.sub(r"\b0x[0-9a-fA-F]+\b", "<HEX>", text)
    text = re.sub(r"[A-Za-z]:\\[^\s'\"`<>|]+", "<PATH>", text)
    text = re.sub(r"[A-Za-z]:/[^\s'\"`<>|]+", "<PATH>", text)
    text = re.sub(r"position\s+\d+", "position <N>", text, flags=re.I)
    text = re.sub(r"\bline\s+\d+(?:\s*,\s*col(?:umn)?\s+\d+)?", "line <N>", text, flags=re.I)
    text = re.sub(r":\d+:\d+", ":<L>:<C>", text)
    text = re.sub(r"\(\d+,\d+\)", "(<L>,<C>)", text)
    text = re.sub(r"\b\d{4,}\b", "<NUM>", text)
    text = re.sub(r"\s+", " ", text).strip()

    prefix = f"{tool_name.strip()}: " if tool_name.strip() else (f"{source.strip()}: " if source.strip() else "")
    sig = (prefix + text)[:220]
    sig_id = hashlib.sha1(sig.lower().encode("utf-8", errors="replace")).hexdigest()[:12]
    return sig_id, sig


def classify_nature(message: str, source: str = "", tool_name: str = "", explicit: str = "") -> str:
    """Classifies error into one of 7 operational natures controlling resolution rules."""
    valid = {
        "bridge_crash",
        "mcp_tool_error",
        "ue_compile_error",
        "asset_3d_error",
        "agent_loop_or_abort",
        "env_or_auth",
        "engine_noise",
    }
    if explicit in valid:
        return explicit

    m = f"{source} {tool_name} {message}".lower()

    # 1. Benign UE engine startup noise (not caused by agent)
    if any(k in m for k in (
        "logfab", "eos_invalidauth", "eos_auth_exchangecodenotfound",
        "does not list plugin 'toolsetregistry'", "loghttp: warning: 0000",
        "unable to find visual studio sdk", "failed to load '/script/fab",
    )):
        return "engine_noise"

    # 2. Environment, auth, quota, offline service, missing binary/workflow
    if any(k in m for k in (
        "api key is missing", "not authenticated", "not signed in", "oauth",
        "rate limit", "quota", "429", "insufficient credits", "balance <= 0",
        "comfyui not reachable", "connection refused", "127.0.0.1:8188",
        "no exported comfyui api workflow", "requires missing comfyui nodes",
        "not found in path", "cli not found", "install antigravity cli",
        "blueprint-only project", "no c++ modules", "no live coding",
        "no unreal editor", "ue 5.9 mcp", "unreachable",
    )):
        return "env_or_auth"

    # 3. Repeated loop or user abort while failing
    if source in ("user_abort", "auto_fix_loop") or any(k in m for k in (
        "cancelled mid-error", "aborted by user", "auto-fix loop", "stuck loop",
    )):
        return "agent_loop_or_abort"

    # 3b. Agent-written UE Python script mistakes (PythonScriptingTools) -> mcp_tool_error (self-healable)
    if 'file "<script>"' in m or "traceback (script frames only)" in m or "pythonizeproperty" in m or "nativizeproperty" in m:
        return "mcp_tool_error"

    # 4. Bridge / ACP / Encoding / Process crashes (systemic code bugs)
    if source in ("acp_exit", "acp_rpc", "ui_js") or any(k in m for k in (
        "charmap", "codec can't encode", "unicodeencodeerror", "unicodedecodeerror",
        "exited with code", "exited (", "traceback (most recent call last)",
        "jsondecodeerror", "unexpected token", "not valid json", "failed to launch",
        "brokenpipeerror", "attributeerror", "typeerror", "keyerror", "syntaxerror",
        "uncaught ", "referenceerror",
    )):
        return "bridge_crash"

    # 5. UE Blueprint / C++ Live Coding / MapCheck errors
    if source in ("ue_live_coding", "ue_blueprint", "ue_mapcheck") or any(k in m for k in (
        "live coding", "compile error", "blueprint compile", "error c2", "error c3",
        "error lnk", "uht ", "ubt ", "unresolved external symbol", "failed to compile",
        "map check", "invalid asset",
    )):
        return "ue_compile_error"

    # 6. 3D Asset Generation / Import / LOD errors
    if source in ("tripo", "direct3d") or any(k in m for k in (
        "tripo", "direct3d", "comfyui", "saveglb", "interchange import",
        "geometry script", "staticmesh lod",
    )):
        return "asset_3d_error"

    # 7. MCP tool call & schema errors
    if source in ("mcp_tool", "harvest_cli") or tool_name or any(k in m for k in (
        "unknown tool", "tools/call", "expected object parameter", "invalid arguments",
        "rejected by transport", "bad request", "tool call failed", "mcp tool",
    )):
        return "mcp_tool_error"

    return "bridge_crash"


# ---------------------------------------------------------------------------
# Ledger Append & Load
# ---------------------------------------------------------------------------

def append_event(event: Dict[str, Any]) -> Dict[str, Any]:
    """Safely appends a single JSONL record to %LOCALAPPDATA%/SlopyDev/logs/agent_errors.jsonl."""
    p = ledger_path()
    # Rotate if oversized
    try:
        if p.is_file() and p.stat().st_size > MAX_LEDGER_BYTES:
            rot = p.with_name(f"agent_errors_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}.jsonl")
            p.rename(rot)
    except Exception:
        pass

    ev = dict(event)
    ev.setdefault("id", f"ev_{uuid.uuid4().hex[:12]}")
    ev.setdefault("ts", utc_now_iso())
    if "plugin_version" not in ev:
        ev["plugin_version"] = CURRENT_PLUGIN_VERSION

    if ev.get("kind", "error") == "error":
        ev["kind"] = "error"
        msg = str(ev.get("message") or "").strip()[:1500]
        tool = str(ev.get("tool_name") or "").strip()[:160]
        src = str(ev.get("source") or "unknown").strip()[:64]
        ev["message"] = msg
        ev["tool_name"] = tool
        ev["source"] = src
        if ev.get("detail"):
            ev["detail"] = str(ev["detail"])[:1500]
        sig_id, sig = normalize_signature(msg, tool, src)
        ev["sig_id"] = ev.get("sig_id") or sig_id
        ev["signature"] = ev.get("signature") or sig
        ev["nature"] = classify_nature(msg, src, tool, str(ev.get("nature") or ""))
        ev["resolved_in_turn"] = bool(ev.get("resolved_in_turn", False))

    line = json.dumps(ev, ensure_ascii=True) + "\n"
    for _ in range(5):
        try:
            with p.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(line)
            return ev
        except PermissionError:
            time.sleep(0.03)
    return ev


def is_replayed_failure(event: Dict[str, Any]) -> bool:
    """Up to 2.4.0, opening an old chat logged its failed calls again, without a turn or a session."""
    return (
        event.get("kind") == "error"
        and event.get("source") == "mcp_tool"
        and event.get("provider") in CHAT_PROVIDERS
        and not event.get("turn_id")
        and not event.get("session_id")
    )


def load_events() -> List[Dict[str, Any]]:
    p = ledger_path()
    if not p.is_file():
        return []
    out: List[Dict[str, Any]] = []
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        s = raw.strip()
        if not s or not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict) and not is_replayed_failure(obj):
                out.append(obj)
        except Exception:
            continue
    return out


def load_resolutions() -> Dict[str, Dict[str, Any]]:
    p = resolutions_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_resolutions(data: Dict[str, Dict[str, Any]]) -> None:
    p = resolutions_path()
    with p.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(data, indent=2, ensure_ascii=True) + "\n")


def match_known_fix(sig_id: str, signature: str, sample_msg: str, user_resolutions: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if sig_id in user_resolutions:
        return user_resolutions[sig_id]
    hay = f"{signature}\n{sample_msg}"
    for fix in BUILTIN_KNOWN_FIXES:
        try:
            if re.search(fix["match_regex"], hay, flags=re.I):
                return fix
        except Exception:
            continue
    return None


# ---------------------------------------------------------------------------
# Retroactive Harvester (Mines Existing UE Sessions, UE Logs & CLI Transcripts)
# ---------------------------------------------------------------------------

def _recent_project_parents() -> List[pathlib.Path]:
    """Folders that hold the projects Unreal lists as recently opened."""
    parents: List[pathlib.Path] = []
    settings_root = pathlib.Path(os.environ.get("LOCALAPPDATA") or pathlib.Path.home()) / "UnrealEngine"
    for ini in sorted(settings_root.glob("*/Saved/Config/WindowsEditor/EditorSettings.ini")):
        try:
            raw = ini.read_bytes()
        except OSError:
            continue  # Unreal is writing it; the other versions' files may still help
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8", errors="ignore")
        for project_file in re.findall(r'ProjectName="([^"]+\.uproject)"', text):
            parent = pathlib.Path(project_file).parent.parent
            if parent not in parents:
                parents.append(parent)
    return parents


def discover_ue_projects() -> List[pathlib.Path]:
    found: List[pathlib.Path] = []
    seen = set()
    roots = [
        *_recent_project_parents(),
        pathlib.Path.home() / "Documents" / "Unreal Projects",
    ]
    for root in roots:
        if not root.is_dir():
            continue
        try:
            for up in root.glob("*.uproject"):
                d = up.parent.resolve()
                if str(d).lower() not in seen:
                    seen.add(str(d).lower())
                    found.append(d)
            for sub in root.iterdir():
                if not sub.is_dir():
                    continue
                try:
                    for up in sub.glob("*.uproject"):
                        d = up.parent.resolve()
                        if str(d).lower() not in seen:
                            seen.add(str(d).lower())
                            found.append(d)
                except PermissionError:
                    continue
        except PermissionError:
            continue
    return sorted(found)


def harvest_historical_logs(extra_project_dirs: Optional[List[str]] = None) -> Dict[str, Any]:
    """Idempotently mines existing UE sessions, UE logs, and Antigravity CLI transcripts into the ledger."""
    existing_events = load_events()
    seen_harvest_keys = {str(ev.get("harvest_key") or "") for ev in existing_events if ev.get("harvest_key")}
    added_errors = 0
    added_resolutions = 0
    scanned_files = 0

    projects = discover_ue_projects()
    for ep in (extra_project_dirs or []):
        p = pathlib.Path(ep)
        if p.is_dir() and p not in projects:
            projects.append(p)

    # 1. Mine <Project>/Saved/InfHeartUnreal/Sessions/*.json
    for proj in projects:
        proj_name = proj.name
        sess_dir = proj / "Saved" / "InfHeartUnreal" / "Sessions"
        if sess_dir.is_dir():
            for sf in sorted(sess_dir.glob("*.json")):
                scanned_files += 1
                try:
                    doc = json.loads(sf.read_text(encoding="utf-8-sig"))
                    raw_t = doc.get("transcriptJson") or "[]"
                    items = json.loads(raw_t) if isinstance(raw_t, str) and raw_t.strip() else []
                    sess_id = str(doc.get("sessionId") or sf.stem)
                    sess_ts = str(doc.get("updatedAt") or "")
                    if not parse_iso(sess_ts):
                        sess_ts = dt.datetime.fromtimestamp(sf.stat().st_mtime, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                except Exception:
                    continue

                for idx, item in enumerate(items):
                    if not isinstance(item, dict):
                        continue
                    role = str(item.get("role") or "").lower()
                    text = str(item.get("text") or "").strip()
                    meta = str(item.get("meta") or "")
                    if not text:
                        continue

                    # Explicit error banner items or Auto-Fix Live Coding failure prompts
                    is_err = False
                    src = "harvest_session"
                    msg = ""
                    if role == "error":
                        is_err = True
                        msg = text
                    elif role == "user" and text.startswith("C++ Live Coding compilation just failed."):
                        is_err = True
                        src = "ue_live_coding"
                        # Extract first error message from embedded JSON if present
                        m_msg = re.search(r'"message"\s*:\s*"([^"]+)"', text)
                        msg = m_msg.group(1) if m_msg else "C++ Live Coding compilation failed"
                    elif role == "assistant" and ("'charmap' codec can't encode" in text.lower() or "acp error" in text.lower()):
                        is_err = True
                        src = "acp_rpc"
                        msg = text[:300]

                    if not is_err:
                        continue

                    hkey = f"sess:{proj_name}:{sess_id}:{idx}"
                    if hkey in seen_harvest_keys:
                        continue
                    seen_harvest_keys.add(hkey)

                    # Did a later assistant message in the same session resolve/continue cleanly?
                    resolved_later = False
                    rec_note = ""
                    for nxt in items[idx + 1: idx + 4]:
                        if isinstance(nxt, dict) and str(nxt.get("role") or "").lower() == "assistant":
                            nt = str(nxt.get("text") or "").lower()
                            if any(w in nt for w in ("root cause identified", "0 errors", "compiled cleanly", "fixed", "succeeded")):
                                resolved_later = True
                                rec_note = "Addressed by assistant in subsequent turn of same session"
                                break

                    # Detect provider/model from meta string
                    prov = "google"
                    if "claude" in meta.lower():
                        prov = "claude"
                    elif "gpt" in meta.lower() or "codex" in meta.lower():
                        prov = "chatgpt"
                    elif "grok" in meta.lower():
                        prov = "grok"

                    append_event({
                        "kind": "error",
                        "ts": sess_ts,
                        "source": src,
                        "provider": prov,
                        "model": meta[:80],
                        "project": proj_name,
                        "plugin_version": "",
                        "session_id": sess_id,
                        "message": msg[:1200],
                        "resolved_in_turn": resolved_later,
                        "recovery_note": rec_note,
                        "harvest_key": hkey,
                    })
                    added_errors += 1

        # 2. Mine <Project>/Saved/Logs/*.log for SLOPYDEV / LogInfHeartUnreal errors (most recent 3 logs/project)
        log_d = proj / "Saved" / "Logs"
        if log_d.is_dir():
            log_files = sorted(log_d.glob("*.log"), key=lambda x: x.stat().st_mtime, reverse=True)[:3]
            for lf in log_files:
                scanned_files += 1
                try:
                    mtime_iso = dt.datetime.fromtimestamp(lf.stat().st_mtime, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    lines = lf.read_text(encoding="utf-8", errors="replace").splitlines()
                except Exception:
                    continue
                seen_in_file = set()
                for ln_no, line in enumerate(lines):
                    low = line.lower()
                    if "loginfheartunreal: error:" in low or "loginfheartunreal: warning:" in low:
                        if "error:" not in low:
                            continue
                        clean = re.sub(r"^\[[^\]]+\]\[\s*\d+\]", "", line).strip()
                        sig_id, _ = normalize_signature(clean, source="harvest_uelog")
                        if sig_id in seen_in_file:
                            continue
                        seen_in_file.add(sig_id)
                        hkey = f"uelog:{proj_name}:{lf.name}:{sig_id}"
                        if hkey in seen_harvest_keys:
                            continue
                        seen_harvest_keys.add(hkey)
                        append_event({
                            "kind": "error",
                            "ts": mtime_iso,
                            "source": "harvest_uelog",
                            "provider": "ue59",
                            "project": proj_name,
                            "plugin_version": "",
                            "message": clean[:1200],
                            "detail": f"{lf.name}:{ln_no + 1}",
                            "harvest_key": hkey,
                        })
                        added_errors += 1

    # 3. Mine Antigravity CLI transcripts (~/.gemini/antigravity-cli/brain/*/transcript.jsonl)
    cli_brain = pathlib.Path.home() / ".gemini" / "antigravity-cli" / "brain"
    if cli_brain.is_dir():
        for tf in sorted(cli_brain.glob("*/.system_generated/logs/transcript.jsonl")):
            scanned_files += 1
            conv_id = tf.parents[2].name
            try:
                raw_lines = tf.read_text(encoding="utf-8", errors="replace").splitlines()
            except Exception:
                continue
            # Only mine Unreal / SLOPYDEV conversations (skip legacy Blender InfHeartOS transcripts)
            full_probe = "\n".join(raw_lines[:40]).lower()
            is_ue_conv = any(k in full_probe for k in ("slopydev", "unreal-mcp", "uproject", "ue_5", "infheartunreal"))
            parsed_steps: List[Dict[str, Any]] = []
            for rl in raw_lines:
                if not rl.strip().startswith("{"):
                    continue
                try:
                    parsed_steps.append(json.loads(rl))
                except Exception:
                    continue
            if not is_ue_conv:
                is_ue_conv = any(
                    any(k in str(st.get("error") or st.get("content") or "").lower() for k in ("unreal-mcp", "infheartunreal", "slopydev", "uproject", "ue_5"))
                    for st in parsed_steps
                )
            if not is_ue_conv:
                continue

            for idx, st in enumerate(parsed_steps):
                status = str(st.get("status") or "").upper()
                err_txt = str(st.get("error") or "").strip()
                if status != "ERROR" and not err_txt:
                    continue
                if not err_txt:
                    err_txt = str(st.get("content") or "Unknown CLI step error")[:400]
                # Skip any stray Blender worker tracebacks even inside mixed sessions
                if "background_blender_worker" in err_txt.lower() or "blender foundation" in err_txt.lower():
                    continue

                step_idx = st.get("step_index", idx)
                hkey = f"cli:{conv_id}:{step_idx}"
                if hkey in seen_harvest_keys:
                    continue
                seen_harvest_keys.add(hkey)

                # Extract tool name if present
                tool_name = ""
                m_tool = re.search(r"Unknown tool:\s*([A-Za-z0-9_.-]+)", err_txt)
                if m_tool:
                    tool_name = m_tool.group(1)
                elif "tools/call" in err_txt:
                    tool_name = "mcp:tools/call"

                # Crucial self-heal check: did the agent succeed in the next 1..3 steps?
                resolved_in_turn = False
                rec_note = ""
                for nxt in parsed_steps[idx + 1: idx + 4]:
                    if str(nxt.get("status") or "").upper() == "DONE":
                        resolved_in_turn = True
                        rec_note = f"Agent recovered on step {nxt.get('step_index', idx + 1)}"
                        break

                ts_val = str(st.get("created_at") or utc_now_iso())
                append_event({
                    "kind": "error",
                    "ts": ts_val,
                    "source": "harvest_cli",
                    "provider": "google",
                    "project": "UE5.9-CLI",
                    "plugin_version": "",
                    "session_id": conv_id,
                    "tool_name": tool_name,
                    "message": err_txt[:1200],
                    "resolved_in_turn": resolved_in_turn,
                    "recovery_note": rec_note,
                    "harvest_key": hkey,
                })
                added_errors += 1

    # Save harvest metadata
    try:
        harvest_state_path().write_text(
            json.dumps({"last_harvest_utc": utc_now_iso(), "scanned_files": scanned_files, "added_errors": added_errors}, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass

    return {
        "ok": True,
        "scannedFiles": scanned_files,
        "addedErrors": added_errors,
        "addedResolutions": added_resolutions,
        "projectsScanned": [p.name for p in projects],
    }


# ---------------------------------------------------------------------------
# Nature-Aware Digest Compiler
# ---------------------------------------------------------------------------

def compile_digest(write_markdown: bool = True, out_md_override: str = "") -> Dict[str, Any]:
    events = load_events()
    user_resolutions = load_resolutions()

    # Collect global resolution signals by sig_id, scope_key, and session/turn
    env_recoveries: Dict[str, dt.datetime] = {}
    turn_recoveries: Dict[str, dt.datetime] = {}
    tool_recoveries: Dict[str, List[dt.datetime]] = {}
    sig_resolutions: Dict[str, List[Dict[str, Any]]] = {}

    errors: List[Dict[str, Any]] = []
    for ev in events:
        if ev.get("kind") == "resolution":
            rtype = str(ev.get("resolution_type") or "")
            ts = parse_iso(str(ev.get("ts") or "")) or dt.datetime.now(dt.timezone.utc)
            scope = str(ev.get("scope_key") or "").lower()
            sid = str(ev.get("sig_id") or "")
            if sid:
                sig_resolutions.setdefault(sid, []).append(ev)
            if rtype == "env_recovered" and scope:
                if scope not in env_recoveries or ts > env_recoveries[scope]:
                    env_recoveries[scope] = ts
            elif rtype in ("self_healed_turn", "self_healed_compile") and scope:
                if scope not in turn_recoveries or ts > turn_recoveries[scope]:
                    turn_recoveries[scope] = ts
            elif rtype == "self_healed_tool" and scope:
                tool_recoveries.setdefault(scope, []).append(ts)
        else:
            errors.append(ev)

    # Group errors by sig_id
    groups: Dict[str, Dict[str, Any]] = {}
    for err in errors:
        msg = str(err.get("message") or "")
        tool = str(err.get("tool_name") or "")
        src = str(err.get("source") or "")
        sig_id = str(err.get("sig_id") or "")
        sig = str(err.get("signature") or "")
        if not sig_id or not sig:
            sig_id, sig = normalize_signature(msg, tool, src)
        nature = classify_nature(msg, src, tool, str(err.get("nature") or ""))
        ts_str = str(err.get("ts") or utc_now_iso())
        ts_dt = parse_iso(ts_str) or dt.datetime.now(dt.timezone.utc)
        ver = str(err.get("plugin_version") or "")
        sess_id = str(err.get("session_id") or "")
        turn_id = str(err.get("turn_id") or "")
        prov = str(err.get("provider") or "unknown")
        proj = str(err.get("project") or "unknown")

        # Determine if THIS specific occurrence self-healed in-turn/session
        occ_healed = bool(err.get("resolved_in_turn", False))
        if not occ_healed and nature in ("mcp_tool_error", "ue_compile_error"):
            if turn_id and f"turn:{turn_id}".lower() in turn_recoveries:
                occ_healed = True
            elif sess_id and f"session:{sess_id}".lower() in turn_recoveries:
                if turn_recoveries[f"session:{sess_id}".lower()] >= ts_dt:
                    occ_healed = True
            elif tool:
                tkey = f"tool:{tool}".lower()
                for rts in tool_recoveries.get(tkey, []):
                    if 0 <= (rts - ts_dt).total_seconds() <= 180:
                        occ_healed = True
                        break

        g = groups.get(sig_id)
        if g is None:
            g = {
                "sig_id": sig_id,
                "signature": sig,
                "nature": nature,
                "count": 0,
                "healed_count": 0,
                "unhealed_count": 0,
                "first_seen": ts_str,
                "last_seen": ts_str,
                "first_dt": ts_dt,
                "last_dt": ts_dt,
                "max_version": ver,
                "providers": set(),
                "projects": set(),
                "sources": set(),
                "tools": set(),
                "sample_message": msg[:420],
                "sample_detail": str(err.get("detail") or "")[:300],
                "recovery_notes": [],
            }
            groups[sig_id] = g

        g["count"] += 1
        if occ_healed:
            g["healed_count"] += 1
            if err.get("recovery_note") and len(g["recovery_notes"]) < 3:
                g["recovery_notes"].append(str(err["recovery_note"]))
        else:
            g["unhealed_count"] += 1

        if ts_dt < g["first_dt"]:
            g["first_dt"] = ts_dt
            g["first_seen"] = ts_str
        if ts_dt >= g["last_dt"]:
            g["last_dt"] = ts_dt
            g["last_seen"] = ts_str
            g["sample_message"] = msg[:420]
            if err.get("detail"):
                g["sample_detail"] = str(err["detail"])[:300]
        if parse_semver(ver) > parse_semver(g["max_version"]):
            g["max_version"] = ver

        if prov:
            g["providers"].add(prov)
        if proj:
            g["projects"].add(proj)
        if src:
            g["sources"].add(src)
        if tool:
            g["tools"].add(tool)

    # Evaluate final status & priority for each group based on NATURE + resolutions + known fixes
    entries: List[Dict[str, Any]] = []
    counts = {
        "open": 0,
        "regression": 0,
        "friction_recurring": 0,
        "self_healed": 0,
        "open_env": 0,
        "solved_env": 0,
        "solved_in_code": 0,
        "ignored_noise": 0,
    }

    for g in groups.values():
        nature = g["nature"]
        fix = match_known_fix(g["sig_id"], g["signature"], g["sample_message"], user_resolutions)

        status = "open"
        status_reason = ""
        priority = 2  # 0=P0 regression/critical, 1=P1 open bug, 2=P2 recurring friction, 3=env, 4=self-healed, 5=solved/noise

        # Explicit user ignore / noise nature
        if (fix and fix.get("status") == "ignored_noise") or nature == "engine_noise":
            status = "ignored_noise"
            status_reason = (fix or {}).get("fix_note") or "Benign UE engine startup/telemetry noise (not caused by agent)."
            priority = 6
        elif fix and fix.get("status", "solved_in_code") in ("solved_in_code", "code_fix", "solved"):
            fix_ver = str(fix.get("fixed_in_version") or "")
            fix_dt = parse_iso(str(fix.get("fixed_at") or ""))
            # Regression detection: occurred on a known strictly newer plugin version OR > 5 min after fixed_at!
            ver_regressed = bool(fix_ver) and bool(g["max_version"]) and parse_semver(g["max_version"]) > parse_semver(fix_ver)
            time_regressed = bool(fix_dt) and g["last_dt"] > (fix_dt + dt.timedelta(minutes=5))
            if ver_regressed or time_regressed:
                status = "regression"
                status_reason = (
                    f"REGRESSION: Previously marked fixed ({fix.get('fix_note', '')}, v{fix_ver or '?'}), "
                    f"but reoccurred on v{g['max_version']} at {g['last_seen']}!"
                )
                priority = 0
            else:
                status = "solved_in_code"
                status_reason = fix.get("fix_note") or f"Fixed in v{fix_ver or CURRENT_PLUGIN_VERSION}"
                priority = 5
        elif nature == "env_or_auth":
            # Check if provider environment recovered after the last occurrence
            recovered = False
            for prov in g["providers"]:
                r_dt = env_recoveries.get(f"env:{prov}".lower())
                if r_dt and r_dt >= g["last_dt"]:
                    recovered = True
                    break
            if recovered:
                status = "solved_env"
                status_reason = "Environment/auth check succeeded after last failure."
                priority = 5
            else:
                status = "open_env"
                status_reason = "Environment, auth, or local service prerequisite issue (not a code crash)."
                priority = 3
        elif nature in ("mcp_tool_error", "ue_compile_error"):
            heal_ratio = g["healed_count"] / max(1, g["count"])
            if g["unhealed_count"] == 0 and g["healed_count"] > 0:
                if g["count"] >= 3:
                    status = "friction_recurring"
                    status_reason = (
                        f"Self-healed anyway ({g['healed_count']}/{g['count']}x), but repeats often enough "
                        "to waste tokens & turns — tighten tool schema or system prompt."
                    )
                    priority = 2
                else:
                    status = "self_healed"
                    status_reason = f"Transient mistake — agent recovered on retry ({g['healed_count']}/{g['count']}x)."
                    priority = 4
            elif g["healed_count"] > 0 and heal_ratio >= 0.5:
                status = "friction_recurring"
                status_reason = (
                    f"Partially self-healed ({g['healed_count']}/{g['count']}x recovered, "
                    f"{g['unhealed_count']}x unresolved) — worth fixing root schema/prompt."
                )
                priority = 2
            else:
                status = "open"
                status_reason = f"Unresolved ({g['unhealed_count']}/{g['count']}x did not self-heal in-turn)."
                priority = 1
        elif nature == "agent_loop_or_abort":
            status = "open"
            status_reason = "Blocking loop or user abort — retrying did not solve root cause."
            priority = 0
        else:
            # bridge_crash or asset_3d_error without code fix: NEVER auto-closed by retrying!
            status = "open"
            status_reason = (
                "Systemic crash/error — requires a code or pipeline fix (retrying does not mark this solved)."
                if nature == "bridge_crash"
                else "3D pipeline error without verified recovery or code fix."
            )
            priority = 1

        counts[status] = counts.get(status, 0) + 1
        entries.append({
            "sig_id": g["sig_id"],
            "signature": g["signature"],
            "nature": nature,
            "status": status,
            "priority": priority,
            "status_reason": status_reason,
            "count": g["count"],
            "healed_count": g["healed_count"],
            "unhealed_count": g["unhealed_count"],
            "first_seen": g["first_seen"],
            "last_seen": g["last_seen"],
            "max_version": g["max_version"],
            "providers": sorted(g["providers"]),
            "projects": sorted(g["projects"]),
            "sources": sorted(g["sources"]),
            "tools": sorted(g["tools"]),
            "sample_message": g["sample_message"],
            "sample_detail": g["sample_detail"],
            "recovery_notes": g["recovery_notes"],
            "fix_info": {
                "fixed_in_version": fix.get("fixed_in_version", ""),
                "fix_commit": fix.get("fix_commit", ""),
                "fix_note": fix.get("fix_note", ""),
            } if fix else None,
        })

    entries.sort(key=lambda e: (e["priority"], -e["count"], e["last_seen"]))

    md_lines = [
        "# SLOPYDEV Agent Error & Resolution Digest",
        "",
        f"- **Generated (UTC):** `{utc_now_iso()}`",
        f"- **Ledger:** `{ledger_path()}`",
        f"- **Total Raw Error Events:** `{len(errors)}` across `{len(entries)}` unique signatures",
        f"- **Actionable Open / Regressions:** `{counts['regression'] + counts['open']}` "
        f"(`{counts['regression']}` regressions, `{counts['open']}` open)",
        f"- **Self-Healed Anyway (Recurring Friction):** `{counts['friction_recurring']}` "
        f"| **Transient Self-Healed:** `{counts['self_healed']}`",
        f"- **Environment / Setup:** `{counts['open_env']}` open, `{counts['solved_env']}` recovered "
        f"| **Solved in Code:** `{counts['solved_in_code']}` | **Filtered Engine Noise:** `{counts['ignored_noise']}`",
        "",
    ]

    sections = [
        ("1. Regressions & Open Bugs (Fix First)", ("regression", "open")),
        ("2. Self-Healed Anyway — Recurring Friction (Optimize Prompts / Tool Schemas)", ("friction_recurring",)),
        ("3. Transient Self-Healed Mistakes (Low Priority — Recovered Automatically)", ("self_healed",)),
        ("4. Environment, Auth & Setup Issues", ("open_env", "solved_env")),
        ("5. Solved in Code (Verified Fixed — Watching for Regressions)", ("solved_in_code",)),
        ("6. Filtered Benign Engine Noise", ("ignored_noise",)),
    ]

    for title, statuses in sections:
        bucket = [e for e in entries if e["status"] in statuses]
        md_lines.append(f"## {title} ({len(bucket)})")
        md_lines.append("")
        if not bucket:
            md_lines.append("_None._")
            md_lines.append("")
            continue
        for e in bucket:
            badge = f"[{e['status'].upper()} | {e['nature']}]"
            provs = ", ".join(e["providers"]) or "-"
            projs = ", ".join(e["projects"]) or "-"
            md_lines.append(
                f"- **{badge}** `{e['sig_id']}` (**{e['count']}x**, healed `{e['healed_count']}/{e['count']}`) — `{e['signature']}`"
            )
            md_lines.append(f"  - **Why:** {e['status_reason']}")
            md_lines.append(f"  - **Where:** providers=`{provs}` | projects=`{projs}` | last=`{e['last_seen']}` (v`{e['max_version']}`)")
            if e["sample_message"] and e["sample_message"] != e["signature"]:
                md_lines.append(f"  - **Sample:** `{e['sample_message'][:240]}`")
        md_lines.append("")

    markdown_text = "\n".join(md_lines)
    out_path = pathlib.Path(out_md_override) if out_md_override else digest_md_path()
    if write_markdown:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(markdown_text)

    return {
        "ok": True,
        "generatedUtc": utc_now_iso(),
        "ledgerPath": str(ledger_path()),
        "digestPath": str(out_path),
        "totalEvents": len(errors),
        "uniqueSignatures": len(entries),
        "counts": counts,
        "actionableCount": counts["regression"] + counts["open"],
        "frictionCount": counts["friction_recurring"],
        "selfHealedCount": counts["self_healed"],
        "solvedCount": counts["solved_in_code"] + counts["solved_env"],
        "entries": entries,
        "markdown": markdown_text,
    }


# ---------------------------------------------------------------------------
# Manual Resolution / Regression Watch Overrides
# ---------------------------------------------------------------------------

def mark_solved(sig_id: str, fix_note: str, fixed_in_version: str = "", status: str = "solved_in_code", fix_commit: str = "") -> Dict[str, Any]:
    sid = (sig_id or "").strip()
    if not sid:
        return {"ok": False, "error": "Missing sig_id"}
    res = load_resolutions()
    res[sid] = {
        "sig_id": sid,
        "status": status if status in ("solved_in_code", "ignored_noise") else "solved_in_code",
        "fix_note": fix_note or "Marked solved by user/developer",
        "fixed_in_version": fixed_in_version or CURRENT_PLUGIN_VERSION,
        "fix_commit": fix_commit,
        "fixed_at": utc_now_iso(),
    }
    save_resolutions(res)
    append_event({
        "kind": "resolution",
        "resolution_type": "marked_ignored" if status == "ignored_noise" else "marked_solved",
        "sig_id": sid,
        "note": fix_note,
        "plugin_version": fixed_in_version or CURRENT_PLUGIN_VERSION,
    })
    return {"ok": True, "sig_id": sid, "record": res[sid]}


def reopen_signature(sig_id: str) -> Dict[str, Any]:
    sid = (sig_id or "").strip()
    res = load_resolutions()
    removed = res.pop(sid, None)
    save_resolutions(res)
    append_event({
        "kind": "resolution",
        "resolution_type": "reopened",
        "sig_id": sid,
        "note": "Reopened manually",
    })
    return {"ok": True, "sig_id": sid, "removed": removed is not None}


# ---------------------------------------------------------------------------
# Fast Safe Importable Helper for Other Python Bridges
# ---------------------------------------------------------------------------

def log_bridge_error(
    source: str,
    message: str,
    provider: str = "",
    model: str = "",
    project: str = "",
    tool_name: str = "",
    detail: str = "",
    nature: str = "",
) -> None:
    """Zero-exception helper callable from ACP / Tripo / Direct3D / MCP Python bridges."""
    try:
        append_event({
            "kind": "error",
            "source": source,
            "message": message,
            "provider": provider,
            "model": model,
            "project": project,
            "tool_name": tool_name,
            "detail": detail,
            "nature": nature,
        })
    except Exception:
        pass


def log_resolution_signal(resolution_type: str, scope_key: str, note: str = "", provider: str = "", sig_id: str = "") -> None:
    try:
        append_event({
            "kind": "resolution",
            "resolution_type": resolution_type,
            "scope_key": scope_key,
            "note": note,
            "provider": provider,
            "sig_id": sig_id,
        })
    except Exception:
        pass


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="slopydev_error_log")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_log = sub.add_parser("log")
    sp_log.add_argument("--kind", default="error", choices=["error", "resolution"])
    sp_log.add_argument("--source", default="cli")
    sp_log.add_argument("--nature", default="")
    sp_log.add_argument("--provider", default="")
    sp_log.add_argument("--model", default="")
    sp_log.add_argument("--project", default="")
    sp_log.add_argument("--tool", default="")
    sp_log.add_argument("--message", default="")
    sp_log.add_argument("--detail", default="")
    sp_log.add_argument("--resolution-type", default="")
    sp_log.add_argument("--scope-key", default="")
    sp_log.add_argument("--sig-id", default="")
    sp_log.add_argument("--resolved-in-turn", action="store_true")
    sp_log.add_argument("--stdin-json", action="store_true")

    sp_harv = sub.add_parser("harvest")
    sp_harv.add_argument("--project-dir", action="append", default=[])
    sp_harv.add_argument("--compile", action="store_true")
    sp_harv.add_argument("--out-md", default="")

    sp_dig = sub.add_parser("digest")
    sp_dig.add_argument("--markdown", action="store_true")
    sp_dig.add_argument("--no-write", action="store_true")
    sp_dig.add_argument("--out-md", default="")
    sp_dig.add_argument("--include-markdown", action="store_true")

    sp_mark = sub.add_parser("mark-solved")
    sp_mark.add_argument("--sig", required=True)
    sp_mark.add_argument("--note", default="Fixed")
    sp_mark.add_argument("--fixed-in", default=CURRENT_PLUGIN_VERSION)
    sp_mark.add_argument("--commit", default="")
    sp_mark.add_argument("--status", default="solved_in_code", choices=["solved_in_code", "ignored_noise"])

    sp_re = sub.add_parser("reopen")
    sp_re.add_argument("--sig", required=True)

    return p


def main() -> int:
    args = build_parser().parse_args()
    if args.cmd == "log":
        if args.stdin_json:
            raw = sys.stdin.read().strip()
            payload = json.loads(raw) if raw.startswith("{") else {}
        else:
            payload = {
                "kind": args.kind,
                "source": args.source,
                "nature": args.nature,
                "provider": args.provider,
                "model": args.model,
                "project": args.project,
                "tool_name": args.tool,
                "message": args.message,
                "detail": args.detail,
                "resolution_type": args.resolution_type,
                "scope_key": args.scope_key,
                "sig_id": args.sig_id,
                "resolved_in_turn": args.resolved_in_turn,
            }
        ev = append_event(payload)
        emit_json({"ok": True, "event": ev})
        return 0

    if args.cmd == "harvest":
        h = harvest_historical_logs(args.project_dir)
        if args.compile:
            d = compile_digest(write_markdown=True, out_md_override=args.out_md)
            d["harvest"] = h
            emit_json(d)
        else:
            emit_json(h)
        return 0

    if args.cmd == "digest":
        d = compile_digest(write_markdown=not args.no_write, out_md_override=args.out_md)
        if args.markdown:
            sys.stdout.write(d["markdown"] + "\n")
            sys.stdout.flush()
        else:
            if not args.include_markdown:
                d = {k: v for k, v in d.items() if k != "markdown"}
            emit_json(d)
        return 0

    if args.cmd == "mark-solved":
        emit_json(mark_solved(args.sig, args.note, args.fixed_in, args.status, args.commit))
        return 0

    if args.cmd == "reopen":
        emit_json(reopen_signature(args.sig))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
