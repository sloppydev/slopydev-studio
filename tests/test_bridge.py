"""The bridge must never apply an edit twice or drift to a different open project."""
import http.server
import json
import pathlib
import socket
import sys
import threading
import time

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "mcp-bridge"))
import infheart_ue_bridge as bridge  # noqa: E402

SPAWN = {"name": "call_tool", "arguments": {"tool_name": "spawn_actor"}}


class FakeUnreal:
    """Minimal MCP server that records tool calls and can misbehave once."""

    def __init__(self, project="A", fail_once=None):
        self.calls = []
        self.fail_once = fail_once
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_DELETE(self):
                self.send_response(200)
                self.end_headers()

            def do_POST(self):
                msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if msg["method"] not in ("initialize", "notifications/initialized"):
                    failure, outer.fail_once = outer.fail_once, None
                    if failure == "expired_session":
                        self.send_error(404)
                        return
                    outer.calls.append(msg["method"])
                    if failure == "timeout":
                        time.sleep(1.5)
                    elif failure == "drop":
                        self.connection.shutdown(socket.SHUT_RDWR)
                        return
                    elif failure == "server_error":
                        self.send_error(500)
                        return
                body = json.dumps({"jsonrpc": "2.0", "id": msg.get("id"), "result": {"tools": []}}).encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Mcp-Session-Id", "s1")
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.instance = {
            "mcp_url": f"http://127.0.0.1:{self.server.server_port}/mcp",
            "project_dir": f"C:/Projects/{project}/",
            "project_name": project,
        }

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def editors(monkeypatch):
    running = []
    monkeypatch.setattr(bridge, "discover_instances", lambda preferred="": [e.instance for e in running])
    monkeypatch.setattr(bridge, "_ERR_LOG_MOD", None)
    yield running
    for editor in running:
        editor.stop()


@pytest.mark.parametrize("failure", ["timeout", "drop", "server_error"])
def test_edit_is_not_repeated_when_reply_is_lost(editors, failure):
    editors.append(FakeUnreal(fail_once=failure))
    client = bridge.UpstreamMcpClient()
    assert client.connect()

    with pytest.raises(bridge.UncertainOutcomeError):
        client.forward("tools/call", SPAWN, timeout=0.5)

    assert editors[0].calls == ["tools/call"]


def test_edit_is_resent_when_session_expired_before_it_ran(editors):
    editors.append(FakeUnreal(fail_once="expired_session"))
    client = bridge.UpstreamMcpClient()
    client.connect()

    assert "result" in client.forward("tools/call", SPAWN)
    assert editors[0].calls == ["tools/call"]


def test_read_only_request_is_retried(editors):
    editors.append(FakeUnreal(fail_once="server_error"))
    client = bridge.UpstreamMcpClient()
    client.connect()

    assert "result" in client.forward("tools/list", {})
    assert len(editors[0].calls) == 2


def test_edit_follows_same_project_to_a_new_port(editors):
    first = FakeUnreal("A")
    editors.append(first)
    client = bridge.UpstreamMcpClient()
    client.connect()
    first.stop()
    restarted, other = FakeUnreal("A"), FakeUnreal("B")
    editors[:] = [other, restarted]

    client.forward("tools/call", SPAWN)

    assert restarted.calls == ["tools/call"]
    assert other.calls == []


def test_never_switches_project_without_an_explicit_reconnect(editors):
    first, other = FakeUnreal("A"), FakeUnreal("B")
    editors.append(first)
    client = bridge.UpstreamMcpClient()
    client.connect()
    first.stop()
    editors[:] = [other]

    for _ in range(2):  # the second call starts from a disconnected client
        with pytest.raises(Exception):
            client.forward("tools/call", SPAWN)
    assert other.calls == []

    assert client.connect(rebind=True)
    client.forward("tools/call", SPAWN)
    assert other.calls == ["tools/call"]


def test_agent_is_told_not_to_blindly_retry(editors, monkeypatch):
    editors.append(FakeUnreal(fail_once="drop"))
    server = bridge.StdioBridgeServer()
    sent = []
    monkeypatch.setattr(server, "_emit", sent.append)

    server.handle_message({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": SPAWN})

    result = sent[0]["result"]
    assert result["isError"] is True
    assert "NOT repeated" in result["content"][0]["text"]


def test_outside_agents_get_the_same_repairs(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    server = bridge.StdioBridgeServer()
    refused = (
        'Function "GetActorsInFolder" was called with unrecognized parameter(s) [folder]. '
        "Valid parameters: [folderPath]. Retry with corrected parameter names."
    )
    replies = [
        {"result": {"isError": True, "content": [{"type": "text", "text": refused}]}},
        {"result": {"content": [{"type": "text", "text": "ok"}]}},
    ]
    seen, sent = [], []
    monkeypatch.setattr(server.upstream, "forward", lambda method, params, timeout: seen.append(params) or replies.pop(0))
    monkeypatch.setattr(server, "_emit", sent.append)
    call = {"tool_name": "GetActorsInFolder", "toolset_name": "A.B", "arguments": {"folder": "X"}}

    server.handle_message(
        {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "call_tool", "arguments": call}}
    )

    assert seen[1]["arguments"]["arguments"] == {"folderPath": "X"}
    assert sent[0]["result"]["content"][0]["text"] == "ok"
