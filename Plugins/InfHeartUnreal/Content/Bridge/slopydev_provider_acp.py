#!/usr/bin/env python3
"""
SLOPYDEV Multi-Subscription ACP v1 Bridge
=========================================
Speaks standard Agent Client Protocol (ACP v1, JSON-RPC 2.0 over stdio) to Unreal Engine's
FInfHeartACPHost, bridging official subscription CLIs with zero API keys required:
  - claude   -> Claude Code CLI (`claude.exe` — Claude Pro / Claude Max OAuth)
  - chatgpt  -> OpenAI Codex CLI (`codex.exe` — ChatGPT Plus / Pro OAuth)
  - grok     -> xAI Grok Build CLI (`grok.exe` — SuperGrok / X Premium+ OAuth)

Features:
  - Live UE 5.9 MCP server (`http://127.0.0.1:8000/mcp`) auto-injection for all 3 CLIs
  - Multi-turn session continuity (`--resume` / `codex exec resume`)
  - Real-time streaming of reasoning, markdown, and tool calls into SLOPYDEV UI
  - Multimodal image attachment pass-through (Viewport PNGs + Ctrl+V reference art)
  - Exact per-turn token usage, context window, rate-limit quota, and USD API-equiv cost telemetry
  - Mid-turn cancellation via ACP `session/cancel`
"""

import argparse
import base64
import glob
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import slopydev_chat_links as chat_links
import slopydev_turn_result as turn_result

try:
    import slopydev_error_log as _errlog
except Exception:
    _errlog = None

# Force UTF-8 on stdio so Windows cp1252 ("charmap") never crashes or corrupts Unicode (→, —, emojis)
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

# Published USD per 1M tokens (input, output, cache_read, cache_write, context_window)
# Used when a CLI reports tokens without an explicit costUSD field (or for API-equiv display on subscriptions).
MODEL_PRICING = {
    # Claude (Anthropic). The first match wins, so exact versions come before their family.
    "claude-fable-5-2":   (8.00, 40.00, 0.20, 10.00, 1_000_000),
    "claude-fable-5-1":   (10.00, 50.00, 0.25, 12.50, 1_000_000),
    "claude-fable-5":     (10.00, 50.00, 1.00, 12.50, 1_000_000),
    "claude-opus-5-6":    (4.00, 20.00, 0.20, 5.00, 1_000_000),
    "claude-opus-5-5":    (4.00, 20.00, 0.20, 5.00, 1_000_000),
    "claude-opus-5":      (5.00, 25.00, 0.50, 6.25, 1_000_000),
    "claude-opus-4":      (5.00, 25.00, 0.50, 6.25, 1_000_000),
    "claude-sonnet-5-6":  (2.00, 10.00, 0.10, 2.50, 1_000_000),
    "claude-sonnet-5-5":  (2.00, 10.00, 0.10, 2.50, 1_000_000),
    "claude-sonnet-5":    (2.00, 10.00, 0.20, 2.50, 1_000_000),
    "claude-sonnet-4":    (3.00, 15.00, 0.30, 3.75, 1_000_000),
    "claude-haiku-5-5":   (0.10, 0.50, 0.01, 0.125, 1_000_000),  # prompts up to 100K tokens; 5x above
    "claude-haiku-4":     (1.00, 5.00, 0.10, 1.25, 200_000),
    # ChatGPT / OpenAI Codex
    "gpt-6.3":            (2.50, 15.00, 0.25, 2.50, 400_000),
    "gpt-6.2":            (2.00, 12.00, 0.20, 2.00, 400_000),
    "gpt-6.1":            (1.75, 10.00, 0.18, 1.75, 400_000),
    "gpt-6":              (1.50, 10.00, 0.15, 1.50, 400_000),
    "gpt-5":              (1.25, 10.00, 0.125, 1.25, 400_000),
    "o3":                 (2.00, 8.00, 0.50, 2.00, 200_000),
    "o4-mini":            (1.10, 4.40, 0.275, 1.10, 200_000),
    # Grok (xAI)
    "grok-4.7":           (3.00, 15.00, 0.75, 3.00, 256_000),
    "grok-4-fast":        (0.20, 0.50, 0.05, 0.20, 2_000_000),
    "grok-4":             (3.00, 15.00, 0.75, 3.00, 256_000),
    "grok-code":          (0.20, 1.50, 0.05, 0.20, 256_000),
    "grok-3":             (3.00, 15.00, 0.75, 3.00, 131_072),
}


def lookup_pricing(provider: str, model_id: str):
    m = (model_id or "").lower()
    for prefix, rates in MODEL_PRICING.items():
        if prefix in m:
            return rates
    if provider == "claude":
        return MODEL_PRICING["claude-opus-5-6"]
    if provider == "chatgpt":
        return (2.00, 12.00, 0.20, 2.00, 400_000)
    if provider == "grok":
        return (3.00, 15.00, 0.75, 3.00, 256_000)
    return (2.00, 10.00, 0.25, 2.00, 256_000)


def estimate_cost_usd(provider: str, model_id: str, inp: int, out: int, cache_r: int, cache_w: int) -> float:
    r_in, r_out, r_cr, r_cw, _ = lookup_pricing(provider, model_id)
    return (inp * r_in + out * r_out + cache_r * r_cr + cache_w * r_cw) / 1_000_000.0


def find_cli_binary(provider: str) -> str:
    home = pathlib.Path.home()
    if provider == "claude":
        for cand in [
            home / ".local" / "bin" / "claude.exe",
            pathlib.Path(os.environ.get("APPDATA", "")) / "npm" / "claude.cmd",
        ]:
            if cand.exists():
                return str(cand)
        return shutil.which("claude") or ""

    if provider == "grok":
        for cand in [
            home / ".grok" / "bin" / "grok.exe",
            home / ".local" / "bin" / "grok.exe",
        ]:
            if cand.exists():
                return str(cand)
        return shutil.which("grok") or ""

    if provider == "chatgpt":
        direct = shutil.which("codex")
        if direct:
            return direct
        # Locate bundled CLI inside Microsoft Store OpenAI.Codex app (resources/codex.exe)
        # Note: WindowsApps blocks directory globbing via ACL, so query Appx InstallLocation directly.
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "(Get-AppxPackage 'OpenAI.Codex' | Select-Object -First 1).InstallLocation"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6
            )
            loc = (r.stdout or "").strip()
            if loc:
                cand = pathlib.Path(loc) / "app" / "resources" / "codex.exe"
                if cand.exists():
                    return str(cand)
        except Exception:
            pass
        candidates = []
        for pattern in [
            str(home / ".codex" / "runtimes" / "**" / "codex.exe"),
            str(pathlib.Path(os.environ.get("APPDATA", "")) / "npm" / "codex.cmd"),
        ]:
            candidates.extend(glob.glob(pattern, recursive=True))
        if candidates:
            candidates.sort(key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0, reverse=True)
            return candidates[0]
        return ""

    return ""


CLAUDE_MODELS = [
    {"value": "claude-opus-5-6", "name": "Claude Opus 5.6"},
    {"value": "claude-fable-5-2", "name": "Claude Fable 5.2 (usage credits)"},
    {"value": "claude-sonnet-5-6", "name": "Claude Sonnet 5.6"},
    {"value": "claude-haiku-5-5", "name": "Claude Haiku 5.5"},
    {"value": "claude-opus-5-5", "name": "Claude Opus 5.5"},
    {"value": "claude-opus-5", "name": "Claude Opus 5"},
]


def load_claude_models() -> list:
    """Models for the picker. "Default" shows what the user's own Claude Code settings would pick."""
    chosen = ""
    try:
        settings = json.loads((pathlib.Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8-sig"))
        chosen = str(settings.get("model") or "") if isinstance(settings, dict) else ""
    except (OSError, ValueError):
        pass
    label = next((m["name"][len("Claude "):] for m in CLAUDE_MODELS if m["value"] == chosen), chosen)
    default = {"value": "default", "name": f"Claude Default ({label})" if label else "Claude Default"}
    return [default, *CLAUDE_MODELS]


def load_codex_models():
    opts = [{"value": "default", "name": "ChatGPT Default (Auto)"}]
    mc = pathlib.Path.home() / ".codex" / "models_cache.json"
    if mc.exists():
        try:
            data = json.loads(mc.read_text(encoding="utf-8", errors="replace"))
            models = data.get("models", data) if isinstance(data, dict) else data
            if isinstance(models, list):
                seen = {"default"}
                for m in models:
                    if not isinstance(m, dict):
                        continue
                    slug = m.get("slug") or m.get("id") or ""
                    if not slug or slug in seen or "auto-review" in slug:
                        continue
                    seen.add(slug)
                    name = m.get("display_name") or slug
                    opts.append({"value": slug, "name": name})
                    if len(opts) >= 12:
                        break
        except Exception:
            pass
    if len(opts) == 1:
        opts.extend([
            {"value": "gpt-6.3-astra", "name": "GPT-6.3-Astra"},
            {"value": "gpt-6.2-sol", "name": "GPT-6.2-Sol"},
            {"value": "gpt-5.6-sol", "name": "GPT-5.6-Sol"},
        ])
    return opts


def detect_provider_meta(provider: str, binary: str):
    """Fast startup auth/version probe (never prints tokens)."""
    info = {
        "provider": provider,
        "binary": binary,
        "version": "",
        "loggedIn": False,
        "planLabel": provider.capitalize(),
    }
    if not binary:
        return info

    try:
        r = subprocess.run([binary, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
        ver_raw = (r.stdout or r.stderr or "").strip().splitlines()
        if ver_raw:
            info["version"] = ver_raw[0].strip()[:48]
    except Exception:
        pass

    if provider == "claude":
        info["planLabel"] = "Claude Sub"
        try:
            r = subprocess.run([binary, "auth", "status"], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6)
            data = json.loads(r.stdout or "{}")
            info["loggedIn"] = bool(data.get("loggedIn"))
            sub = (data.get("subscriptionType") or data.get("planTier") or "").strip()
            if sub:
                info["planLabel"] = f"Claude {sub.capitalize()}"
        except Exception:
            pass
    elif provider == "chatgpt":
        info["planLabel"] = "ChatGPT Sub"
        try:
            r = subprocess.run([binary, "login", "status"], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6)
            txt = (r.stdout + "\n" + r.stderr).lower()
            if "logged in" in txt:
                info["loggedIn"] = True
                if "chatgpt" in txt:
                    info["planLabel"] = "ChatGPT Sub"
                elif "api" in txt:
                    info["planLabel"] = "OpenAI API"
        except Exception:
            if (pathlib.Path.home() / ".codex" / "auth.json").exists():
                info["loggedIn"] = True
    elif provider == "grok":
        info["planLabel"] = "SuperGrok Sub"
        grok_dir = pathlib.Path.home() / ".grok"
        if grok_dir.exists() and any(grok_dir.glob("*auth*")) or (grok_dir / "credentials.json").exists() or (grok_dir / "config.toml").exists():
            info["loggedIn"] = True
        elif os.environ.get("XAI_API_KEY"):
            info["loggedIn"] = True
            info["planLabel"] = "xAI API"

    return info


class SlopyDevAcpAdapter:
    def __init__(self, provider: str):
        self.provider = provider
        self.binary = find_cli_binary(provider)
        self.meta = detect_provider_meta(provider, self.binary)
        self.write_lock = threading.Lock()
        self.proc_lock = threading.Lock()
        self.active_proc = None
        self.cancelled = False

        self.session_id = ""
        self.cli_session_id = ""
        self.cwd = os.getcwd()
        self.mcp_url = ""
        self.temp_dir = pathlib.Path(tempfile.mkdtemp(prefix=f"slopydev_{provider}_"))
        self.grok_mcp_registered = False

        # Configurable options exposed cleanly to SLOPYDEV UI
        if provider == "claude":
            self.model_options = load_claude_models()
            self.effort_options = [
                {"value": "low", "name": "Low"},
                {"value": "medium", "name": "Medium"},
                {"value": "high", "name": "High"},
                {"value": "xhigh", "name": "Extra"},
                {"value": "max", "name": "Max"},
            ]
            self.mode_options = [
                {"value": "auto", "name": "Auto"},
                {"value": "acceptEdits", "name": "Accept Edits"},
                {"value": "bypassPermissions", "name": "Full Auto"},
                {"value": "default", "name": "Ask"},
                {"value": "plan", "name": "Plan"},
            ]
            self.current_model = "default"
            self.current_effort = "high"
            self.current_mode = "auto"  # Full Auto skips every safety check, so the user has to pick it
        elif provider == "chatgpt":
            self.model_options = load_codex_models()
            self.effort_options = [
                {"value": "low", "name": "Low"},
                {"value": "medium", "name": "Medium"},
                {"value": "high", "name": "High"},
                {"value": "xhigh", "name": "Extra"},
            ]
            self.mode_options = [
                {"value": "auto", "name": "Auto (Workspace)"},
                {"value": "full", "name": "Full Auto"},
                {"value": "read-only", "name": "Read Only"},
            ]
            self.current_model = "default"
            self.current_effort = "high"
            self.current_mode = "auto"
        else:  # grok
            self.model_options = [
                {"value": "default", "name": "Grok Default (4.7)"},
                {"value": "grok-4.7", "name": "Grok 4.7"},
                {"value": "grok-4", "name": "Grok 4"},
                {"value": "grok-4-fast", "name": "Grok 4 Fast"},
                {"value": "grok-code-fast", "name": "Grok Code Fast"},
            ]
            self.effort_options = [
                {"value": "low", "name": "Low"},
                {"value": "medium", "name": "Medium"},
                {"value": "high", "name": "High"},
            ]
            self.mode_options = [
                {"value": "auto", "name": "Auto"},
                {"value": "acceptEdits", "name": "Accept Edits"},
                {"value": "bypassPermissions", "name": "Full Auto"},
                {"value": "default", "name": "Ask"},
                {"value": "plan", "name": "Plan"},
            ]
            self.current_model = "default"
            self.current_effort = "high"
            self.current_mode = "auto"

    def send(self, obj: dict):
        # ensure_ascii=True emits pure ASCII \uXXXX JSON escapes across Windows pipes;
        # UE's FJsonSerializer decodes them back to exact Unicode (→, —, –) with zero cp1252 issues.
        line = json.dumps(obj, ensure_ascii=True)
        with self.write_lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def send_result(self, req_id, result: dict):
        self.send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def send_error(self, req_id, code: int, message: str):
        self.send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

    def emit_update(self, update: dict):
        self.send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": self.session_id, "update": update},
        })

    def config_options(self):
        return [
            {"id": "model", "category": "model", "name": "Model", "currentValue": self.current_model, "options": self.model_options},
            {"id": "thought_level", "category": "thought_level", "name": "Thinking", "currentValue": self.current_effort, "options": self.effort_options},
            {"id": "mode", "category": "mode", "name": "Mode", "currentValue": self.current_mode, "options": self.mode_options},
        ]

    def ensure_grok_mcp(self):
        if self.grok_mcp_registered or not self.mcp_url or not self.binary:
            return
        try:
            subprocess.run(
                [self.binary, "mcp", "add", "--scope", "project", "--transport", "http", "unreal-mcp", self.mcp_url],
                cwd=self.cwd if os.path.isdir(self.cwd) else None,
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=8,
            )
            self.grok_mcp_registered = True
        except Exception:
            pass

    def write_claude_mcp_config(self) -> str:
        if not self.mcp_url:
            return ""
        cfg_path = self.temp_dir / "unreal_mcp.json"
        # The relay puts right small mistakes in tool calls before they cost a step.
        relay = pathlib.Path(__file__).resolve().parent / "slopydev_mcp_relay.py"
        server = (
            {"command": sys.executable, "args": ["-u", str(relay), "--url", self.mcp_url]}
            if relay.is_file()
            else {"type": "http", "url": self.mcp_url}
        )
        cfg = {"mcpServers": {"unreal-mcp": server}}
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        return str(cfg_path)

    def extract_prompt_and_images(self, prompt_blocks):
        text_parts = []
        image_paths = []
        img_idx = 0
        for blk in prompt_blocks or []:
            if not isinstance(blk, dict):
                continue
            btype = blk.get("type")
            if btype == "text":
                t = blk.get("text") or ""
                if t:
                    text_parts.append(t)
            elif btype == "image" and blk.get("data"):
                mime = blk.get("mimeType") or "image/png"
                ext = "jpg" if "jpeg" in mime or "jpg" in mime else ("webp" if "webp" in mime else "png")
                img_idx += 1
                p = self.temp_dir / f"attach_{int(time.time())}_{img_idx}.{ext}"
                try:
                    raw = base64.b64decode(blk["data"])
                    p.write_bytes(raw)
                    image_paths.append(str(p))
                except Exception:
                    pass
        return "\n\n".join(text_parts), image_paths

    def handle_initialize(self, req_id, params):
        names = {
            "claude": "SLOPYDEV Claude Code Bridge",
            "chatgpt": "SLOPYDEV ChatGPT Codex Bridge",
            "grok": "SLOPYDEV Grok Build Bridge",
        }
        self.send_result(req_id, {
            "protocolVersion": 1,
            "agentInfo": {
                "name": names.get(self.provider, f"SLOPYDEV {self.provider}"),
                "version": self.meta.get("version") or "1.0",
            },
            "agentCapabilities": {
                "loadSession": True,
                "mcpCapabilities": {"http": True},
                "promptCapabilities": {"image": True},
            },
        })

    def note_cli_session(self, cli_session_id: str) -> None:
        """Keeps the agent's own chat id, and links it to this chat for a later Resume."""
        if cli_session_id == self.cli_session_id:
            return
        self.cli_session_id = cli_session_id
        try:
            chat_links.remember(self.session_id, cli_session_id)
        except OSError as exc:
            print(f"Could not save the chat link: {exc}", file=sys.stderr)

    def own_cost(self, chat_total, is_resumed: bool):
        """What this turn cost by itself, or None when only an estimate is possible."""
        if chat_total is None:
            return None
        try:
            return turn_result.own_cost(self.cli_session_id, float(chat_total), is_resumed)
        except OSError as exc:
            print(f"Could not keep the cost of the chat: {exc}", file=sys.stderr)
            return None if is_resumed else float(chat_total)

    def handle_session_open(self, req_id, params, is_load: bool):
        if not self.binary:
            self.send_error(req_id, -32001, f"{self.provider} CLI executable was not found on this machine.")
            return

        self.cwd = params.get("cwd") or os.getcwd()
        self.mcp_url = ""
        for srv in params.get("mcpServers") or []:
            if isinstance(srv, dict) and srv.get("url"):
                self.mcp_url = srv["url"]
                break

        if is_load and params.get("sessionId"):
            self.session_id = params["sessionId"]
            # Without a link, only reuse the id itself if it looks like a UUID
            own_id = self.session_id if len(self.session_id) >= 32 else ""
            self.cli_session_id = chat_links.find(self.session_id) or own_id
        else:
            self.session_id = str(uuid.uuid4())
            self.cli_session_id = ""

        if self.provider == "grok" and self.mcp_url:
            threading.Thread(target=self.ensure_grok_mcp, daemon=True).start()

        self.send_result(req_id, {
            "sessionId": self.session_id,
            "configOptions": self.config_options(),
            "_meta": {
                "antigravity": {
                    "tier": {"name": self.meta.get("planLabel") or self.provider.capitalize()}
                },
                "slopydev": {
                    "provider": self.provider,
                    "planLabel": self.meta.get("planLabel"),
                    "loggedIn": self.meta.get("loggedIn"),
                },
            },
        })

    def handle_set_config(self, req_id, params):
        cid = params.get("configId") or ""
        val = params.get("value") or ""
        if cid == "model" and val:
            self.current_model = val
        elif cid == "thought_level" and val:
            self.current_effort = val
        elif cid == "mode" and val:
            self.current_mode = val
        self.send_result(req_id, {"configOptions": self.config_options()})

    def handle_cancel(self):
        self.cancelled = True
        with self.proc_lock:
            if self.active_proc and self.active_proc.poll() is None:
                try:
                    self.active_proc.terminate()
                except Exception:
                    pass

    def run_turn_claude_or_grok(self, prompt_text: str, image_paths: list):
        is_claude = (self.provider == "claude")
        full_prompt = prompt_text
        if image_paths:
            note = "\n".join([f"- Attached image file: {p}" for p in image_paths])
            full_prompt += f"\n\n[ATTACHED VISUAL FILES — inspect these images with your Read/image tool]\n{note}"

        prompt_file = None
        if is_claude:
            cmd = [self.binary, "-p", "--output-format", "stream-json", "--include-partial-messages", "--verbose"]
            mcp_cfg = self.write_claude_mcp_config()
            if mcp_cfg:
                cmd.extend(["--mcp-config", mcp_cfg])
            if image_paths:
                cmd.extend(["--add-dir", str(self.temp_dir)])
            if self.current_model and self.current_model != "default":
                cmd.extend(["--model", self.current_model])
            if self.current_effort:
                cmd.extend(["--effort", self.current_effort])
            if self.current_mode:
                cmd.extend(["--permission-mode", self.current_mode])
            if self.cli_session_id:
                cmd.extend(["--resume", self.cli_session_id])
        else:
            # Grok Build CLI — use --prompt-file to bypass Windows 32KB command-line limit
            self.ensure_grok_mcp()
            prompt_file = self.temp_dir / f"prompt_{int(time.time()*1000)}.txt"
            prompt_file.write_text(full_prompt, encoding="utf-8")
            cmd = [self.binary, "--prompt-file", str(prompt_file), "--output-format", "stream-json", "--include-partial-messages"]
            if image_paths:
                cmd.extend(["--add-dir", str(self.temp_dir)])
            if self.current_model and self.current_model != "default":
                cmd.extend(["--model", self.current_model])
            if self.current_effort:
                cmd.extend(["--reasoning-effort", self.current_effort])
            if self.current_mode == "bypassPermissions":  # Auto keeps Grok's own check, which refuses what cannot be undone
                cmd.append("--always-approve")
            elif self.current_mode:
                cmd.extend(["--permission-mode", self.current_mode])
            if self.cli_session_id:
                cmd.extend(["--resume", self.cli_session_id])

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        proc = subprocess.Popen(
            cmd,
            cwd=self.cwd if os.path.isdir(self.cwd) else None,
            stdin=subprocess.PIPE if is_claude else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
        )
        if is_claude and proc.stdin:
            try:
                proc.stdin.write(full_prompt)
                proc.stdin.close()
            except Exception:
                pass
        with self.proc_lock:
            self.active_proc = proc

        stderr_lines = []
        def drain_err():
            for ln in proc.stderr:
                stderr_lines.append(ln.rstrip())
        err_t = threading.Thread(target=drain_err, daemon=True)
        err_t.start()

        streamed_text = False
        emitted_assistant_text = ""
        emitted_thought_text = ""
        actual_model = self.current_model
        usage_summary = {
            "provider": self.provider,
            "model": actual_model,
            "billing": "subscription",
            "plan_label": self.meta.get("planLabel"),
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "reasoning_tokens": 0,
            "cost_usd": None,
            "cost_source": "estimated",
            "context_window": lookup_pricing(self.provider, actual_model)[4],
            "rate_limit": None,
        }
        seen_tools = {}
        is_resumed = bool(self.cli_session_id)
        refused_until = None
        is_cli_speaking = False

        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue

            etype = ev.get("type")
            if ev.get("session_id"):
                self.note_cli_session(ev["session_id"])

            if etype == "system" and ev.get("subtype") == "init":
                if ev.get("model"):
                    actual_model = ev["model"]
                    usage_summary["model"] = actual_model
                    usage_summary["context_window"] = lookup_pricing(self.provider, actual_model)[4]

            elif etype == "stream_event":
                inner = ev.get("event") or {}
                itype = inner.get("type")
                if itype == "message_start":
                    streamed_text = False
                    emitted_assistant_text = ""
                    emitted_thought_text = ""
                elif itype == "content_block_delta":
                    delta = inner.get("delta") or {}
                    dtype = delta.get("type")
                    if dtype == "text_delta" and delta.get("text"):
                        streamed_text = True
                        emitted_assistant_text += delta["text"]
                        self.emit_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": delta["text"]}})
                    elif dtype == "thinking_delta" and delta.get("thinking"):
                        emitted_thought_text += delta["thinking"]
                        self.emit_update({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": delta["thinking"]}})

            elif etype == "assistant":
                msg = ev.get("message") or {}
                is_cli_speaking = msg.get("model") == turn_result.CLI_ITSELF
                if msg.get("model") and not is_cli_speaking:
                    actual_model = msg["model"]
                    usage_summary["model"] = actual_model
                for blk in msg.get("content") or []:
                    if not isinstance(blk, dict):
                        continue
                    btype = blk.get("type")
                    if btype == "thinking" and blk.get("thinking"):
                        full_th = blk["thinking"]
                        if full_th.startswith(emitted_thought_text):
                            diff = full_th[len(emitted_thought_text):]
                            if diff:
                                emitted_thought_text = full_th
                                self.emit_update({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": diff}})
                    elif btype == "text" and blk.get("text"):
                        full_tx = blk["text"]
                        if full_tx.startswith(emitted_assistant_text):
                            diff = full_tx[len(emitted_assistant_text):]
                            if diff:
                                streamed_text = True
                                emitted_assistant_text = full_tx
                                self.emit_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": diff}})
                    elif btype == "tool_use":
                        tid = blk.get("id") or str(uuid.uuid4())
                        tname = blk.get("name") or "tool"
                        tinp = blk.get("input") or {}
                        if tid not in seen_tools:
                            seen_tools[tid] = tname
                            self.emit_update({
                                "sessionUpdate": "tool_call",
                                "toolCallId": tid,
                                "title": tname,
                                "status": "in_progress",
                                "rawInput": tinp,
                            })

            elif etype == "user":
                streamed_text = False
                emitted_assistant_text = ""
                emitted_thought_text = ""
                msg = ev.get("message") or {}
                for blk in msg.get("content") or []:
                    if isinstance(blk, dict) and blk.get("type") == "tool_result":
                        tid = blk.get("tool_use_id") or ""
                        is_err = bool(blk.get("is_error"))
                        out_c = blk.get("content")
                        self.emit_update({
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": tid,
                            "title": seen_tools.get(tid, "Tool"),
                            "status": "failed" if is_err else "completed",
                            "rawOutput": out_c,
                        })

            elif etype == "rate_limit_event":
                rl = ev.get("rate_limit_info") or {}
                until = turn_result.refused_until(rl)
                refused_until = refused_until if until is None else until
                uw = rl.get("unifiedWindows") or {}
                five = uw.get("five_hour") or {}
                seven = uw.get("seven_day") or {}
                usage_summary["rate_limit"] = {
                    "five_hour_pct": round(float(five.get("utilization") or 0) * 100, 1),
                    "seven_day_pct": round(float(seven.get("utilization") or 0) * 100, 1),
                }

            elif etype == "result":
                u = ev.get("usage") or {}
                inp = int(u.get("input_tokens") or u.get("inputTokens") or 0)
                out = int(u.get("output_tokens") or u.get("outputTokens") or 0)
                cr = int(u.get("cache_read_input_tokens") or u.get("cacheReadTokens") or 0)
                cw = int(u.get("cache_creation_input_tokens") or u.get("cacheWriteTokens") or 0)
                reas = int(u.get("reasoningTokens") or (u.get("output_tokens_details") or {}).get("thinking_tokens") or 0)

                usage_summary["input_tokens"] = inp
                usage_summary["output_tokens"] = out
                usage_summary["cache_read_tokens"] = cr
                usage_summary["cache_write_tokens"] = cw
                usage_summary["reasoning_tokens"] = reas
                usage_summary["total_tokens"] = inp + out + cr + cw

                cost = self.own_cost(ev.get("total_cost_usd"), is_resumed)
                usage_summary["problem"] = turn_result.problem(ev, refused_until, is_cli_speaking)
                if cost is not None:
                    usage_summary["cost_usd"] = round(cost, 6)
                    usage_summary["cost_source"] = "reported"
                else:
                    usage_summary["cost_usd"] = round(estimate_cost_usd(self.provider, actual_model, inp, out, cr, cw), 6)
                    usage_summary["cost_source"] = "estimated"

                mu = ev.get("modelUsage") or {}
                if isinstance(mu, dict) and mu:
                    first_m = next(iter(mu.values()))
                    if isinstance(first_m, dict) and first_m.get("contextWindow"):
                        usage_summary["context_window"] = int(first_m["contextWindow"])

                if ev.get("is_error") and ev.get("result") and not streamed_text:
                    self.emit_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"Error: {ev.get('result')}"}})

        proc.wait()
        err_t.join(timeout=2)
        with self.proc_lock:
            self.active_proc = None

        if proc.returncode != 0 and not self.cancelled and usage_summary["output_tokens"] == 0 and not streamed_text:
            err_msg = "\n".join(stderr_lines[-8:]).strip() or f"{self.provider} CLI exited with code {proc.returncode}"
            raise RuntimeError(err_msg)

        return usage_summary

    def run_turn_chatgpt(self, prompt_text: str, image_paths: list):
        cmd = [self.binary, "exec"]
        if self.cli_session_id:
            cmd.extend(["resume", self.cli_session_id])

        cmd.extend(["--json", "--skip-git-repo-check"])
        if not self.cli_session_id and os.path.isdir(self.cwd):
            cmd.extend(["-C", self.cwd])

        if self.current_model and self.current_model != "default":
            cmd.extend(["-m", self.current_model])
        if self.current_effort:
            cmd.extend(["-c", f'model_reasoning_effort="{self.current_effort}"'])

        # Wire live UE 5.9 MCP HTTP server directly into Codex!
        if self.mcp_url:
            cmd.extend(["-c", f'mcp_servers.unreal_mcp.url="{self.mcp_url}"'])

        if self.current_mode == "full":
            cmd.append("--dangerously-bypass-approvals-and-sandbox")
        elif self.current_mode == "read-only":
            cmd.extend(["-s", "read-only", "-c", 'approval_policy="never"'])
        else:
            cmd.extend(["-s", "workspace-write", "-c", 'approval_policy="never"'])

        for img_p in image_paths:
            cmd.extend(["-i", img_p])

        cmd.append("-")

        proc = subprocess.Popen(
            cmd,
            cwd=self.cwd if os.path.isdir(self.cwd) else None,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        if proc.stdin:
            try:
                proc.stdin.write(prompt_text)
                proc.stdin.close()
            except Exception:
                pass
        with self.proc_lock:
            self.active_proc = proc

        stderr_lines = []
        def drain_err():
            for ln in proc.stderr:
                stderr_lines.append(ln.rstrip())
        err_t = threading.Thread(target=drain_err, daemon=True)
        err_t.start()

        actual_model = self.current_model if self.current_model != "default" else "gpt-6.2-sol"
        usage_summary = {
            "provider": "chatgpt",
            "model": actual_model,
            "billing": "subscription",
            "plan_label": self.meta.get("planLabel") or "ChatGPT Sub",
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
            "cost_usd": 0.0,
            "cost_source": "estimated",
            "context_window": lookup_pricing("chatgpt", actual_model)[4],
            "rate_limit": None,
        }
        got_message = False

        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue

            etype = ev.get("type")
            if etype == "thread.started" and ev.get("thread_id"):
                self.note_cli_session(ev["thread_id"])

            elif etype in ("item.started", "item.updated", "item.completed"):
                item = ev.get("item") or {}
                itype = item.get("type")
                iid = item.get("id") or str(uuid.uuid4())
                if itype == "reasoning" and item.get("text"):
                    self.emit_update({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": item["text"] + "\n"}})
                elif itype == "agent_message" and item.get("text") and etype == "item.completed":
                    gap = "\n\n" if got_message else ""
                    got_message = True
                    self.emit_update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": gap + item["text"]}})
                elif itype in ("command_execution", "mcp_tool_call", "file_change", "web_search"):
                    title = item.get("command") or item.get("tool") or item.get("server") or itype
                    if itype == "mcp_tool_call":
                        title = f"MCP Tool {item.get('tool') or item.get('name') or 'call_tool'}"
                    elif itype == "file_change":
                        changes = item.get("changes") or []
                        if changes and isinstance(changes[0], dict):
                            title = f"File {changes[0].get('path') or 'edit'}"
                    st = "in_progress" if etype == "item.started" else ("failed" if item.get("status") == "failed" else "completed")
                    self.emit_update({
                        "sessionUpdate": "tool_call" if etype == "item.started" else "tool_call_update",
                        "toolCallId": iid,
                        "title": str(title),
                        "status": st,
                        "rawInput": item.get("arguments") or item.get("input") or {},
                        "rawOutput": item.get("aggregated_output") or item.get("result") or "",
                    })

            elif etype == "turn.completed":
                u = ev.get("usage") or {}
                inp = int(u.get("input_tokens") or 0)
                cr = int(u.get("cached_input_tokens") or 0)
                cw = int(u.get("cache_write_input_tokens") or 0)
                out = int(u.get("output_tokens") or 0)
                reas = int(u.get("reasoning_output_tokens") or 0)
                # Note: OpenAI input_tokens often includes cached tokens; price non-cached at input rate
                non_cached_in = max(0, inp - cr)
                usage_summary["input_tokens"] = inp
                usage_summary["output_tokens"] = out
                usage_summary["cache_read_tokens"] = cr
                usage_summary["cache_write_tokens"] = cw
                usage_summary["reasoning_tokens"] = reas
                usage_summary["total_tokens"] = inp + out
                usage_summary["cost_usd"] = round(estimate_cost_usd("chatgpt", actual_model, non_cached_in, out, cr, cw), 6)

            elif etype == "turn.failed" or etype == "error":
                err_txt = ev.get("message") or (ev.get("error") or {}).get("message") or "Codex turn failed"
                raise RuntimeError(err_txt)

        proc.wait()
        err_t.join(timeout=2)
        with self.proc_lock:
            self.active_proc = None

        if proc.returncode != 0 and not self.cancelled and not got_message:
            err_msg = "\n".join(stderr_lines[-8:]).strip() or f"Codex exited with code {proc.returncode}"
            raise RuntimeError(err_msg)

        return usage_summary

    def handle_prompt(self, req_id, params):
        self.cancelled = False
        prompt_text, image_paths = self.extract_prompt_and_images(params.get("prompt"))

        def worker():
            try:
                if self.provider == "chatgpt":
                    usage = self.run_turn_chatgpt(prompt_text, image_paths)
                else:
                    usage = self.run_turn_claude_or_grok(prompt_text, image_paths)

                self.send_result(req_id, {
                    "stopReason": "cancelled" if self.cancelled else "end_turn",
                    "_meta": {
                        "slopydev_usage": usage,
                        "quota": {
                            "token_count": {
                                "input_tokens": usage.get("input_tokens", 0),
                                "output_tokens": usage.get("output_tokens", 0),
                                "cache_read_tokens": usage.get("cache_read_tokens", 0),
                                "cache_write_tokens": usage.get("cache_write_tokens", 0),
                                "reasoning_tokens": usage.get("reasoning_tokens", 0),
                            }
                        },
                    },
                })
            except Exception as exc:
                if _errlog is not None:
                    _errlog.log_bridge_error(
                        source="acp_adapter",
                        message=str(exc),
                        provider=self.provider,
                        model=self.current_model,
                    )
                self.send_error(req_id, -32000, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def serve_forever(self):
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue

            req_id = msg.get("id")
            method = msg.get("method") or ""
            params = msg.get("params") or {}

            if method == "initialize":
                self.handle_initialize(req_id, params)
            elif method == "session/new":
                self.handle_session_open(req_id, params, False)
            elif method == "session/load":
                self.handle_session_open(req_id, params, True)
            elif method == "session/set_config_option":
                self.handle_set_config(req_id, params)
            elif method == "session/set_model":
                self.current_model = params.get("modelId") or self.current_model
                self.send_result(req_id, {"configOptions": self.config_options()})
            elif method == "session/set_mode":
                self.current_mode = params.get("modeId") or self.current_mode
                self.send_result(req_id, {"configOptions": self.config_options()})
            elif method == "session/prompt":
                self.handle_prompt(req_id, params)
            elif method == "session/cancel":
                self.handle_cancel()
            elif req_id is not None:
                self.send_result(req_id, {})


def main():
    parser = argparse.ArgumentParser(description="SLOPYDEV Multi-Subscription ACP v1 Adapter")
    parser.add_argument("--provider", required=True, choices=["claude", "chatgpt", "grok"])
    args = parser.parse_args()
    adapter = SlopyDevAcpAdapter(args.provider)
    adapter.serve_forever()


if __name__ == "__main__":
    main()
