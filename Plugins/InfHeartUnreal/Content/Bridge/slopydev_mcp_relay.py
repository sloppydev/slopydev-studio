"""Relay between an agent CLI (stdio MCP) and Unreal's MCP server (HTTP).

The CLI starts it and it ends with the CLI. It passes everything through unchanged,
except that slopydev_mcp_repair puts right harmless mistakes in tool calls. A call is
sent again only when Unreal said that it did not run it.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, TextIO
from urllib.parse import urlparse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import slopydev_mcp_repair as repair  # noqa: E402

Message = Dict[str, Any]
Post = Callable[[Message], Optional[Message]]

TOOL_TIMEOUT_S = 1800.0
BUSY_WAIT_S = 3.0
BUSY_TRIES = 15
PARALLEL_CALLS = 8
MAX_LOG_BYTES = 1_000_000
CONNECTION_ERROR = -32000
UNKNOWN_SESSION = 404
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class UnrealHttp:
    """One MCP session with Unreal."""

    def __init__(self, url: str, timeout: float = TOOL_TIMEOUT_S) -> None:
        self.url, self.timeout = url, timeout
        self.session_id = ""
        self.protocol_version = ""
        self._hello: Message = {}
        self._renewing = threading.Lock()

    def post(self, message: Message) -> Optional[Message]:
        """Sends one message. After a restart Unreal does not know the session, and has not run the call: then it is sent again in a new one."""
        if message.get("method") == "initialize":
            self._hello = message
        used = self.session_id
        try:
            return self._send(message)
        except urllib.error.HTTPError as exc:
            if exc.code != UNKNOWN_SESSION or not used or not self._hello or message is self._hello:
                raise
        with self._renewing:
            if self.session_id == used:  # another call may have renewed it meanwhile
                self.session_id = self.protocol_version = ""
                self._send(self._hello)
                self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self._send(message)

    def _send(self, message: Message) -> Optional[Message]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        request = urllib.request.Request(self.url, json.dumps(message).encode("utf-8"), headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                self.session_id = response.headers.get("Mcp-Session-Id") or self.session_id
                reply = read_reply(response.read().decode("utf-8", errors="replace"), message.get("id"))
        except urllib.error.HTTPError as exc:
            reply = read_reply(exc.read().decode("utf-8", errors="replace"), message.get("id"))
            if reply is None:
                raise
        if message.get("method") == "initialize" and reply:
            self.protocol_version = str((reply.get("result") or {}).get("protocolVersion", ""))
        return reply

    def close(self) -> None:
        if not self.session_id:
            return
        request = urllib.request.Request(self.url, headers={"Mcp-Session-Id": self.session_id}, method="DELETE")
        try:
            urllib.request.urlopen(request, timeout=2.0).close()
        except (OSError, ValueError):
            pass  # Unreal may be gone already; it drops the session by itself.


def read_reply(raw: str, wanted_id: Any) -> Optional[Message]:
    """Read a JSON or an event-stream reply. None means there was no JSON-RPC reply in it."""
    text = raw.strip()
    chunks = [text] if text.startswith("{") else [
        line[5:].strip() for line in text.splitlines() if line.startswith("data:")
    ]
    replies: List[Message] = []
    for chunk in chunks:
        try:
            parsed = json.loads(chunk)
        except ValueError:
            continue
        if isinstance(parsed, dict) and ("result" in parsed or "error" in parsed):
            replies.append(parsed)
    matching = [r for r in replies if r.get("id") == wanted_id]
    return (matching or replies or [None])[-1]


def reply_text(reply: Optional[Message]) -> str:
    """The text of a failed tool call, or an empty string if it did not fail."""
    result = (reply or {}).get("result")
    if not isinstance(result, dict) or not result.get("isError"):
        return ""
    content = result.get("content")
    first = content[0] if isinstance(content, list) and content else {}
    return str(first.get("text", "")) if isinstance(first, dict) else ""


def with_notes(reply: Optional[Message], notes: List[str]) -> Optional[Message]:
    """Tell the agent what was corrected, so that its next call is right."""
    result = (reply or {}).get("result")
    if not notes or reply is None or not isinstance(result, dict) or not isinstance(result.get("content"), list):
        return reply
    text = "[SLOPYDEV corrected this call: " + "; ".join(notes) + ". Use this form next time.]"
    return {**reply, "result": {**result, "content": [*result["content"], {"type": "text", "text": text}]}}


def log_repair(tool: str, notes: List[str]) -> None:
    """Keep names only, never values, so that the most common mistakes can be counted."""
    folder = pathlib.Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "SlopyDev" / "logs"
    path = folder / "tool_repairs.jsonl"
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "tool": tool, "notes": notes}
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if not path.exists() or path.stat().st_size < MAX_LOG_BYTES:
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
    except OSError as exc:
        print(f"slopydev relay: could not write {path}: {exc}", file=sys.stderr)


def call_tool(message: Message, post: Post, sleep: Callable[[float], None] = time.sleep) -> Optional[Message]:
    params, notes = repair.normalize_call(message.get("params") or {})
    lost = repair.lost_arguments(params)
    if lost:
        return {"jsonrpc": "2.0", "result": {"content": [{"type": "text", "text": lost}], "isError": True}}
    reply = post({**message, "params": params})
    fixed = repair.repair_refused_call(params, reply_text(reply))
    if fixed:
        params, notes = fixed.params, [*notes, *fixed.notes]
        reply = post({**message, "params": params})
    filled = repair.fill_broken_default(params, reply_text(reply))
    if filled:
        params = filled
        reply = post({**message, "params": params})
    reduced = repair.drop_unreadable_properties(params, reply_text(reply))
    if reduced:
        params, notes = reduced.params, [*notes, *reduced.notes]
        reply = post({**message, "params": params})
    for _ in range(BUSY_TRIES):
        if not repair.is_safe_to_wait(reply_text(reply)):
            break
        sleep(BUSY_WAIT_S)
        reply = post({**message, "params": params})
    if notes:
        log_repair(str((params.get("arguments") or {}).get("tool_name", params.get("name", ""))), notes)
    return with_notes(reply, notes)


def answer(message: Message, post: Post) -> Optional[Message]:
    """Pass one message on. Every request gets a reply, also when Unreal is gone."""
    try:
        reply = call_tool(message, post) if message.get("method") == "tools/call" else post(message)
    except (OSError, ValueError) as exc:
        advice = "Unreal may have run this call or not. Check the result before you send it again."
        error = {"code": CONNECTION_ERROR, "message": f"No reply from Unreal: {exc}. {advice}"}
        reply = {"jsonrpc": "2.0", "error": error}
    if "id" not in message:
        return None
    return {"jsonrpc": "2.0", **(reply or {"result": {}}), "id": message["id"]}


def serve(post: Post, source: TextIO, target: TextIO) -> None:
    lock = threading.Lock()

    def handle(message: Message) -> None:
        reply = answer(message, post)
        if reply is not None:
            with lock:
                target.write(json.dumps(reply, ensure_ascii=True) + "\n")
                target.flush()

    with ThreadPoolExecutor(PARALLEL_CALLS) as pool:
        for line in source:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("method") == "tools/call":
                pool.submit(handle, message)
            else:
                handle(message)  # In order: the session has to exist before the first tool call.


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="address of Unreal's MCP server on this computer")
    url = parser.parse_args().url
    if urlparse(url).scheme != "http" or urlparse(url).hostname not in LOCAL_HOSTS:
        parser.error("--url must be an http address on this computer")
    for stream in (sys.stdin, sys.stdout):
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    unreal = UnrealHttp(url)
    try:
        serve(unreal.post, sys.stdin, sys.stdout)
    finally:
        unreal.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
