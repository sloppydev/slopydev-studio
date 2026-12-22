#!/usr/bin/env python3
"""
InfHeartOS Resilient Auto-Discovery Stdio <-> Streamable-HTTP MCP Bridge for Unreal Engine 5.9.

Ported & evolved from InfHeartOS `scene_stdio.py`:
- Auto-discovers running UE 5.9 editor instances via `%LOCALAPPDATA%/InfHeartUnreal/instances/*.json`
  (with fallback port scan on 127.0.0.1:8000..8010).
- Stays alive gracefully even when Unreal Editor is not open yet, exposing `infheart_bridge_status`,
  `infheart_bridge_reconnect`, and `infheart_launch_unreal_editor`.
- Hot-connects to UE 5.9's native Streamable HTTP ModelContextProtocol server (handling both JSON
  and SSE responses, `Mcp-Session-Id`, `MCP-Protocol-Version`, and inline base64 images).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any

_ERR_LOG_MOD = None
try:
    _bridge_dir = pathlib.Path(__file__).resolve().parent.parent / "Plugins" / "InfHeartUnreal" / "Content" / "Bridge"
    if _bridge_dir.is_dir():
        sys.path.insert(0, str(_bridge_dir))
        import slopydev_error_log as _ERR_LOG_MOD  # type: ignore
except Exception:
    _ERR_LOG_MOD = None

# Puts right small mistakes in tool calls, the same way as inside the SLOPYDEV window.
_RELAY_MOD = None
try:
    import slopydev_mcp_relay as _RELAY_MOD  # type: ignore
except ImportError:
    _RELAY_MOD = None

for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

PROTOCOL_VERSION = "2025-06-18"
UE_VERSION = "5.9"


def find_engine_dir() -> str:
    """The Unreal Engine folder: INFHEART_UE_ENGINE_DIR, or what Windows has on record. Empty if unknown."""
    configured = os.environ.get("INFHEART_UE_ENGINE_DIR", "").strip()
    if configured or sys.platform != "win32":
        return configured
    import winreg

    places = (
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\EpicGames\Unreal Engine\{UE_VERSION}", "InstalledDirectory"),
        (winreg.HKEY_CURRENT_USER, r"Software\Epic Games\Unreal Engine\Builds", UE_VERSION),
    )
    for hive, key_path, value_name in places:
        try:
            with winreg.OpenKey(hive, key_path) as key:
                return str(winreg.QueryValueEx(key, value_name)[0])
        except OSError:
            continue
    return ""


DEFAULT_UE_ENGINE_DIR = find_engine_dir()
INSTANCES_DIR = pathlib.Path(
    os.environ.get("LOCALAPPDATA", str(pathlib.Path.home()))
) / "InfHeartUnreal" / "instances"

BRIDGE_TOOLS = [
    {
        "name": "infheart_bridge_status",
        "description": (
            "Inspect live Unreal Engine 5.9 MCP bridge connection status, discovered UE 5.9 editor "
            "instances, active MCP URL/port, and project/map info."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "infheart_bridge_reconnect",
        "description": (
            "Re-scan for running Unreal Engine 5.9 editors, reconnect to the active UE 5.9 MCP server, "
            "and broadcast tools/list_changed so all 400+ Unreal toolset tools refresh immediately."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "Optional explicit MCP URL (e.g. http://127.0.0.1:8000/mcp).",
                }
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "infheart_launch_unreal_editor",
        "description": (
            "Launch Unreal Engine 5.9 Editor (optionally opening a specific .uproject file). "
            "After the editor finishes loading, call infheart_bridge_reconnect to attach."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "uproject_path": {
                    "type": "string",
                    "description": "Optional full path to a .uproject file to open.",
                }
            },
            "additionalProperties": False,
        },
    },
]

BRIDGE_TOOL_NAMES = {t["name"] for t in BRIDGE_TOOLS}

# UE 5.9 discovery tools that never change the project, so a repeated call is harmless.
READ_ONLY_UPSTREAM_TOOLS = {"list_toolsets", "describe_tools"}
# Statuses the MCP server returns when it rejects a request (or an expired session) before running it.
REJECTED_HTTP_STATUSES = {400, 404}


class UncertainOutcomeError(RuntimeError):
    """Unreal may already have run the call, so sending it again could apply it twice."""


def _never_reached_unreal(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in REJECTED_HTTP_STATUSES
    if isinstance(exc, urllib.error.URLError):
        return isinstance(exc.reason, ConnectionRefusedError)
    return isinstance(exc, ConnectionRefusedError)


def _is_repeatable(method: str, params: dict[str, Any] | None) -> bool:
    return method != "tools/call" or (params or {}).get("name") in READ_ONLY_UPSTREAM_TOOLS


def _project_key(instance: dict[str, Any]) -> str:
    return str(instance.get("project_dir", "")).replace("\\", "/").rstrip("/").lower()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _tcp_open(host: str, port: int, timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def discover_instances(preferred_project: str = "") -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    env_url = os.environ.get("INFHEART_UE_MCP_URL", "").strip()
    if env_url:
        found.append({"mcp_url": env_url, "source": "env", "pid": 0, "project_name": "env_override"})
        seen_urls.add(env_url)

    if INSTANCES_DIR.is_dir():
        manifests = sorted(
            INSTANCES_DIR.glob("ue59_*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for path in manifests:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            pid = int(data.get("pid", 0))
            url = str(data.get("mcp_url", "")).strip()
            port = int(data.get("port", 0))
            if pid > 0 and not _pid_alive(pid):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                continue
            if not url or url in seen_urls:
                continue
            if port > 0 and not _tcp_open("127.0.0.1", port):
                continue
            data["source"] = "manifest"
            found.append(data)
            seen_urls.add(url)

    # Fallback probe on 8000..8010 for editors without a manifest
    if not found:
        for port in range(8000, 8011):
            if _tcp_open("127.0.0.1", port, timeout=0.08):
                url = f"http://127.0.0.1:{port}/mcp"
                if url not in seen_urls:
                    found.append({"mcp_url": url, "port": port, "source": "port_scan", "pid": 0})
                    seen_urls.add(url)

    if preferred_project:
        pref_low = preferred_project.lower()
        found.sort(
            key=lambda d: (
                0
                if (
                    pref_low in str(d.get("project_dir", "")).lower()
                    or pref_low in str(d.get("project_name", "")).lower()
                )
                else 1
            )
        )

    return found


class UpstreamMcpClient:
    def __init__(self) -> None:
        self.url: str = ""
        self.session_id: str = ""
        self.protocol_version: str = PROTOCOL_VERSION
        self.server_info: dict[str, Any] = {}
        self.server_instructions: str = ""
        self.instance_meta: dict[str, Any] = {}
        # The editor this client is tied to. It outlives reset() so a dropped connection
        # can only come back to the same project, never to another open editor.
        self.bound_instance: dict[str, Any] = {}
        self._next_id: int = 1000

    @property
    def connected(self) -> bool:
        return bool(self.url and self.session_id)

    def reset(self) -> None:
        if self.url and self.session_id:
            try:
                req = urllib.request.Request(
                    self.url,
                    method="DELETE",
                    headers={
                        "Mcp-Session-Id": self.session_id,
                        "MCP-Protocol-Version": self.protocol_version,
                    },
                )
                urllib.request.urlopen(req, timeout=2.0).close()
            except Exception:
                pass
        self.url = ""
        self.session_id = ""
        self.server_info = {}
        self.server_instructions = ""
        self.instance_meta = {}

    def _post_raw(self, url: str, payload: dict[str, Any], timeout: float = 120.0) -> tuple[dict[str, Any] | None, dict[str, str]]:
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.protocol_version,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id

        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw = resp.read().decode("utf-8", errors="replace").strip()
            if not raw:
                return None, resp_headers
            ctype = resp_headers.get("content-type", "")
            if "text/event-stream" in ctype or raw.startswith("event:") or raw.startswith("data:"):
                last_obj = None
                for line in raw.splitlines():
                    if line.startswith("data:"):
                        chunk = line[5:].strip()
                        if chunk:
                            try:
                                last_obj = json.loads(chunk)
                            except json.JSONDecodeError:
                                pass
                return last_obj, resp_headers
            return json.loads(raw), resp_headers

    def _bound_candidates(self) -> list[dict[str, Any]]:
        project = _project_key(self.bound_instance)
        if not project:
            # Project unknown (explicit URL, env override or port scan): only the same address is safe.
            return [self.bound_instance]
        return [inst for inst in discover_instances() if _project_key(inst) == project]

    def connect(self, explicit_url: str = "", preferred_project: str = "", rebind: bool = False) -> bool:
        """Attach to an editor. Once attached, only rebind=True may switch to a different one."""
        self.reset()
        if explicit_url:
            candidates = [{"mcp_url": explicit_url, "source": "explicit"}]
        elif self.bound_instance and not rebind:
            candidates = self._bound_candidates()
        else:
            candidates = discover_instances(preferred_project)
        for cand in candidates:
            url = cand["mcp_url"]
            try:
                init_payload = {
                    "jsonrpc": "2.0",
                    "id": self._next_id,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "infheart-ue-bridge", "version": "1.0.0"},
                    },
                }
                self._next_id += 1
                resp, hdrs = self._post_raw(url, init_payload, timeout=5.0)
                if not resp or "result" not in resp:
                    continue
                self.url = url
                self.session_id = hdrs.get("mcp-session-id", "stateless")
                res = resp["result"]
                self.protocol_version = str(res.get("protocolVersion", PROTOCOL_VERSION))
                self.server_info = res.get("serverInfo", {})
                self.server_instructions = str(res.get("instructions", ""))
                self.instance_meta = cand
                self.bound_instance = cand
                # Send initialized notification
                try:
                    self._post_raw(
                        url,
                        {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                        timeout=3.0,
                    )
                except Exception:
                    pass
                return True
            except Exception:
                continue
        return False

    def forward(self, method: str, params: dict[str, Any] | None = None, timeout: float = 120.0) -> dict[str, Any]:
        if not self.connected and not self.connect():
            raise ConnectionError(self._not_found_message())
        req_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params

        try:
            resp, _ = self._post_raw(self.url, payload, timeout=timeout)
        except Exception as exc:
            if not _never_reached_unreal(exc) and not _is_repeatable(method, params):
                raise UncertainOutcomeError(str(exc) or type(exc).__name__) from exc
            # Safe to send again: Unreal may have restarted on another port.
            if not self.connect():
                raise
            try:
                resp, _ = self._post_raw(self.url, payload, timeout=timeout)
            except Exception as retry_exc:
                if not _never_reached_unreal(retry_exc) and not _is_repeatable(method, params):
                    raise UncertainOutcomeError(str(retry_exc) or type(retry_exc).__name__) from retry_exc
                raise
        return {"result": {}} if resp is None else resp

    def _not_found_message(self) -> str:
        name = self.bound_instance.get("project_name") or self.bound_instance.get("mcp_url")
        if not name:
            return "No running Unreal Engine 5.9 MCP server found."
        return f"Lost the connection to '{name}'. Call infheart_bridge_reconnect to attach to a different editor"


class StdioBridgeServer:
    def __init__(self, preferred_project: str = "") -> None:
        self.preferred_project = preferred_project
        self.upstream = UpstreamMcpClient()

    def _emit(self, obj: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(obj, ensure_ascii=True) + "\n")
        sys.stdout.flush()

    def _reply(self, req_id: Any, result: dict[str, Any]) -> None:
        self._emit({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _error(self, req_id: Any, code: int, message: str) -> None:
        self._emit({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

    def _handle_bridge_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "infheart_bridge_status":
            instances = discover_instances(self.preferred_project)
            if not self.upstream.connected and instances:
                self.upstream.connect(preferred_project=self.preferred_project)
            payload = {
                "connected": self.upstream.connected,
                "active_url": self.upstream.url,
                "server_info": self.upstream.server_info,
                "active_instance": self.upstream.instance_meta,
                "bound_instance": self.upstream.bound_instance,
                "discovered_instances": instances,
                "ue_engine_dir": DEFAULT_UE_ENGINE_DIR,
            }
            return {"content": [{"type": "text", "text": json.dumps(payload, indent=2)}]}

        if name == "infheart_bridge_reconnect":
            explicit_url = str(args.get("url", "")).strip()
            ok = self.upstream.connect(
                explicit_url=explicit_url, preferred_project=self.preferred_project, rebind=True
            )
            if ok:
                self._emit({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
            payload = {
                "connected": ok,
                "active_url": self.upstream.url,
                "server_info": self.upstream.server_info,
                "active_instance": self.upstream.instance_meta,
                "hint": (
                    "Connected to Unreal Engine 5.9 MCP server! All Unreal toolsets are now live."
                    if ok
                    else "No running UE 5.9 Editor detected. Open Unreal Engine 5.9 with InfHeartUnreal enabled or call infheart_launch_unreal_editor."
                ),
            }
            return {"content": [{"type": "text", "text": json.dumps(payload, indent=2)}]}

        if name == "infheart_launch_unreal_editor":
            editor_exe = pathlib.Path(DEFAULT_UE_ENGINE_DIR) / "Engine" / "Binaries" / "Win64" / "UnrealEditor.exe"
            if not editor_exe.is_file():
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": (
                        f"UnrealEditor.exe not found (looked for {editor_exe}). "
                        "Set INFHEART_UE_ENGINE_DIR to your Unreal Engine 5.9 folder."
                    )}],
                }
            cmd = [str(editor_exe)]
            uproject = str(args.get("uproject_path", "")).strip()
            if uproject:
                cmd.append(uproject)
            creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(cmd, creationflags=creationflags)
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "launched": True,
                                "command": cmd,
                                "next_step": "Wait for UE 5.9 to finish loading, then call infheart_bridge_reconnect.",
                            },
                            indent=2,
                        ),
                    }
                ]
            }

        return {"isError": True, "content": [{"type": "text", "text": f"Unknown bridge tool: {name}"}]}

    def _forward_tool_call(self, params: dict[str, Any]) -> dict[str, Any]:
        def post(message: dict[str, Any]) -> dict[str, Any]:
            return self.upstream.forward("tools/call", message["params"], timeout=180.0)

        if _RELAY_MOD is None:
            return post({"params": params})
        return _RELAY_MOD.call_tool({"params": params}, post) or {"result": {}}

    def handle_message(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "initialize":
            # Best-effort immediate attach to running UE 5.9
            self.upstream.connect(preferred_project=self.preferred_project)
            instructions = self.upstream.server_instructions or (
                "InfHeartOS Unreal Engine 5.9 MCP Bridge is active. "
                "If Unreal Engine 5.9 is not yet open, call infheart_launch_unreal_editor or open UE 5.9 "
                "and then call infheart_bridge_reconnect to unlock all 400+ UE 5.9 + InfHeartOS tools."
            )
            self._reply(
                req_id,
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": True}, "resources": {}},
                    "serverInfo": {"name": "infheart-unreal-bridge", "version": "1.0.0"},
                    "instructions": instructions,
                },
            )
            return

        if method in ("notifications/initialized", "notifications/cancelled"):
            return

        if method == "ping":
            self._reply(req_id, {})
            return

        if method == "tools/list":
            tools = list(BRIDGE_TOOLS)
            if not self.upstream.connected:
                self.upstream.connect(preferred_project=self.preferred_project)
            if self.upstream.connected:
                try:
                    up = self.upstream.forward("tools/list", params)
                    up_tools = (up.get("result") or {}).get("tools") or []
                    tools.extend(up_tools)
                except Exception:
                    pass
            self._reply(req_id, {"tools": tools})
            return

        if method == "tools/call":
            tool_name = str(params.get("name", ""))
            tool_args = params.get("arguments") or {}
            if tool_name in BRIDGE_TOOL_NAMES:
                self._reply(req_id, self._handle_bridge_tool(tool_name, tool_args))
                return
            failed_set = getattr(self, "_failed_tools", None)
            if failed_set is None:
                failed_set = set()
                self._failed_tools = failed_set
            target_label = str(tool_args.get("tool_name") or tool_name) if isinstance(tool_args, dict) else tool_name
            try:
                up = self._forward_tool_call(params)
                if "error" in up:
                    err = up["error"]
                    err_msg = str(err.get("message", "Upstream MCP error"))
                    failed_set.add(target_label)
                    if _ERR_LOG_MOD is not None:
                        _ERR_LOG_MOD.log_bridge_error(
                            source="mcp_tool",
                            message=err_msg,
                            provider="mcp_bridge",
                            tool_name=target_label,
                            detail=json.dumps(tool_args, ensure_ascii=True)[:500],
                        )
                    self._error(req_id, int(err.get("code", -32000)), err_msg)
                else:
                    res_obj = up.get("result") or {}
                    if isinstance(res_obj, dict) and res_obj.get("isError"):
                        failed_set.add(target_label)
                        if _ERR_LOG_MOD is not None:
                            _ERR_LOG_MOD.log_bridge_error(
                                source="mcp_tool",
                                message=json.dumps(res_obj.get("content") or res_obj, ensure_ascii=True)[:600],
                                provider="mcp_bridge",
                                tool_name=target_label,
                                detail=json.dumps(tool_args, ensure_ascii=True)[:500],
                            )
                    elif target_label in failed_set:
                        failed_set.discard(target_label)
                        if _ERR_LOG_MOD is not None:
                            _ERR_LOG_MOD.log_resolution_signal(
                                resolution_type="self_healed_tool",
                                scope_key=f"tool:{target_label}",
                                note=f"MCP tool {target_label} succeeded on retry",
                                provider="mcp_bridge",
                            )
                    self._reply(req_id, res_obj)
            except Exception as exc:
                if isinstance(exc, UncertainOutcomeError):
                    summary = f"No reply from Unreal Engine 5.9 for '{target_label}' ({exc})"
                    advice = (
                        "The call was NOT repeated because Unreal may have already run it, or may still be running it. "
                        "Check the scene, asset or job status before calling it again."
                    )
                else:
                    summary = f"Unreal Engine 5.9 MCP unreachable ({exc})"
                    advice = "Call infheart_bridge_status or infheart_bridge_reconnect."
                if _ERR_LOG_MOD is not None:
                    _ERR_LOG_MOD.log_bridge_error(
                        source="mcp_tool",
                        message=summary,
                        provider="mcp_bridge",
                        tool_name=target_label,
                    )
                self._reply(
                    req_id,
                    {
                        "isError": True,
                        "content": [
                            {
                                "type": "text",
                                "text": f"{summary}. {advice}",
                            }
                        ],
                    },
                )
            return

        if method in ("resources/list", "resources/read"):
            if not self.upstream.connected:
                self.upstream.connect(preferred_project=self.preferred_project)
            if not self.upstream.connected:
                self._reply(req_id, {"resources": []} if method == "resources/list" else {"contents": []})
                return
            try:
                up = self.upstream.forward(method, params)
                self._reply(req_id, up.get("result") or {})
            except Exception as exc:
                self._error(req_id, -32000, str(exc))
            return

        if req_id is not None:
            self._error(req_id, -32601, f"Unsupported method: {method}")

    def run_forever(self) -> int:
        try:
            for raw_line in sys.stdin:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self.handle_message(msg)
        finally:
            self.upstream.reset()
        return 0


def run_doctor(preferred_project: str = "") -> int:
    instances = discover_instances(preferred_project)
    client = UpstreamMcpClient()
    ok = client.connect(preferred_project=preferred_project)
    tools_count = 0
    toolsets_preview: list[str] = []
    if ok:
        try:
            tl = client.forward("tools/list", {})
            tools_count = len((tl.get("result") or {}).get("tools") or [])
            # If UE tool search mode is active, query list_toolsets too
            ts_call = client.forward("tools/call", {"name": "list_toolsets", "arguments": {}})
            content = (ts_call.get("result") or {}).get("content") or []
            if content and isinstance(content[0], dict):
                txt = content[0].get("text", "")
                for line in txt.splitlines():
                    if "InfHeart" in line:
                        toolsets_preview.append(line.strip())
        except Exception:
            pass
    report = {
        "bridge": "infheart-unreal-bridge",
        "ue_engine_dir": DEFAULT_UE_ENGINE_DIR,
        "ue_editor_exists": (pathlib.Path(DEFAULT_UE_ENGINE_DIR) / "Engine" / "Binaries" / "Win64" / "UnrealEditor.exe").is_file(),
        "discovered_instances": instances,
        "connected": ok,
        "active_url": client.url,
        "server_info": client.server_info,
        "top_level_mcp_tools": tools_count,
        "infheart_toolsets_detected": toolsets_preview,
    }
    print(json.dumps(report, indent=2))
    client.reset()
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="InfHeartOS Unreal Engine 5.9 MCP Auto-Discovery Bridge")
    parser.add_argument("--project", default="", help="Preferred UE project name or path substring")
    parser.add_argument("--doctor", action="store_true", help="Print diagnostic JSON and exit")
    args = parser.parse_args()

    if args.doctor:
        return run_doctor(args.project)
    return StdioBridgeServer(args.project).run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
