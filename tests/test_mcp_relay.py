"""The relay corrects refused calls, waits while Unreal is busy, and never repeats a call that may have run."""

from __future__ import annotations

import io
import json
import pathlib
import sys
from typing import Any, Dict, List, Optional

import pytest

BRIDGE = pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/Bridge"
sys.path.insert(0, str(BRIDGE))

import slopydev_mcp_relay as relay  # noqa: E402

REFUSED = (
    'Function "GetActorsInFolder" was called with unrecognized parameter(s) [folder]. '
    "Valid parameters: [bRecursive, folderPath, levelInstance]. Retry with corrected parameter names."
)
BUSY = "Not run: the Unreal Editor is running a slow task, which blocks editor tools. This call made no changes."


@pytest.fixture(autouse=True)
def log_folder(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    return tmp_path / "SlopyDev" / "logs" / "tool_repairs.jsonl"


def tool_reply(text: str, is_error: bool = False) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": text}], "isError": is_error}}


class FakeUnreal:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.sent: List[Dict[str, Any]] = []

    def post(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        self.sent.append(message)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def request(**arguments: Any) -> Dict[str, Any]:
    outer = {"toolset_name": "EditorToolset.LevelToolset", "tool_name": "GetActorsInFolder", "arguments": arguments}
    return {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "call_tool", "arguments": outer}}


def test_a_refused_call_is_corrected_and_the_agent_is_told(log_folder: pathlib.Path) -> None:
    unreal = FakeUnreal(tool_reply(REFUSED, True), tool_reply("ok"))
    reply = relay.answer(request(folder="SecretPlace"), unreal.post)
    assert unreal.sent[1]["params"]["arguments"]["arguments"] == {"folderPath": "SecretPlace"}
    assert reply is not None and reply["id"] == 7
    assert [c["text"] for c in reply["result"]["content"]][0] == "ok"
    assert "'folder' is called 'folderPath'" in reply["result"]["content"][1]["text"]
    assert "folderPath" in log_folder.read_text() and "SecretPlace" not in log_folder.read_text()


def test_a_working_call_passes_through_unchanged(log_folder: pathlib.Path) -> None:
    unreal = FakeUnreal(tool_reply("ok"))
    reply = relay.answer(request(folderPath="X"), unreal.post)
    assert reply == {**tool_reply("ok"), "id": 7}
    assert unreal.sent == [request(folderPath="X")]
    assert not log_folder.exists()


def test_a_second_refusal_goes_to_the_agent() -> None:
    unreal = FakeUnreal(tool_reply(REFUSED, True), tool_reply(REFUSED, True))
    reply = relay.answer(request(folder="X"), unreal.post)
    assert len(unreal.sent) == 2
    assert reply is not None and reply["result"]["isError"]


def test_other_failures_are_not_repeated() -> None:
    unreal = FakeUnreal(tool_reply("Could not save the asset", True))
    relay.answer(request(folderPath="X"), unreal.post)
    assert len(unreal.sent) == 1


def test_a_lost_connection_is_reported_and_never_sent_again() -> None:
    unreal = FakeUnreal(ConnectionResetError("reset"))
    reply = relay.answer(request(folderPath="X"), unreal.post)
    assert len(unreal.sent) == 1
    assert reply is not None and "Check the result before you send it again" in reply["error"]["message"]


def test_a_busy_editor_is_waited_out() -> None:
    waits: List[float] = []
    unreal = FakeUnreal(tool_reply(BUSY, True), tool_reply(BUSY, True), tool_reply("ok"))
    reply = relay.call_tool(request(folderPath="X"), unreal.post, waits.append)
    assert len(waits) == 2 and reply == tool_reply("ok")


def test_waiting_for_a_busy_editor_ends() -> None:
    unreal = FakeUnreal(*[tool_reply(BUSY, True)] * (relay.BUSY_TRIES + 1))
    reply = relay.call_tool(request(folderPath="X"), unreal.post, lambda _: None)
    assert reply is not None and reply["result"]["isError"]


def test_notifications_get_no_reply_and_bad_lines_are_skipped() -> None:
    unreal = FakeUnreal(None, {"jsonrpc": "2.0", "id": 2, "result": {}})
    lines = ['{"jsonrpc":"2.0","method":"notifications/initialized"}', "not json", '{"jsonrpc":"2.0","id":2,"method":"ping"}']
    target = io.StringIO()
    relay.serve(unreal.post, io.StringIO("\n".join(lines) + "\n"), target)
    assert [json.loads(line) for line in target.getvalue().splitlines()] == [{"jsonrpc": "2.0", "id": 2, "result": {}}]


def test_event_stream_replies_are_read() -> None:
    raw = 'event: message\ndata: {"jsonrpc":"2.0","method":"note"}\n\ndata: {"jsonrpc":"2.0","id":3,"result":{"a":1}}\n'
    assert relay.read_reply(raw, 3) == {"jsonrpc": "2.0", "id": 3, "result": {"a": 1}}


@pytest.mark.parametrize("url", ["http://example.com/mcp", "file:///c:/x", "https://127.0.0.1/mcp"])
def test_only_this_computer_is_accepted(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["relay", "--url", url])
    with pytest.raises(SystemExit):
        relay.main()


def test_a_wrong_name_and_a_broken_default_are_both_put_right() -> None:
    guid = "Parameter error: 'x' is not a valid 8-4-4-4-12 hyphenated GUID for property 'Guid'"
    unreal = FakeUnreal(tool_reply(REFUSED, True), tool_reply(guid, True), tool_reply("ok"))
    reply = relay.answer(request(folder="X"), unreal.post)
    assert unreal.sent[-1]["params"]["arguments"]["arguments"] == {"folderPath": "X", "levelInstance": {}}
    assert reply is not None and reply["result"]["content"][0]["text"] == "ok"


def test_claude_reaches_unreal_through_the_relay(tmp_path: pathlib.Path) -> None:
    import slopydev_provider_acp as acp

    class Agent:
        mcp_url = "http://127.0.0.1:8000/mcp"
        temp_dir = tmp_path

    config = json.loads(pathlib.Path(next(
        getattr(value, "write_claude_mcp_config") for value in vars(acp).values() if hasattr(value, "write_claude_mcp_config")
    )(Agent())).read_text(encoding="utf-8"))
    server = config["mcpServers"]["unreal-mcp"]
    assert pathlib.Path(server["args"][1]).is_file()
    assert server["args"][2:] == ["--url", Agent.mcp_url]


def garbled(arguments: Any) -> Dict[str, Any]:
    message = request()
    outer = {**message["params"]["arguments"], "arguments": arguments}
    return {**message, "params": {**message["params"], "arguments": outer}}


def test_arguments_that_lost_their_values_are_not_run_and_the_agent_is_told() -> None:
    unreal = FakeUnreal()
    reply = relay.answer(garbled([None]), unreal.post)
    assert unreal.sent == []
    assert reply is not None and reply["id"] == 7 and reply["result"]["isError"]
    text = reply["result"]["content"][0]["text"]
    assert "Not run" in text and "JSON object" in text


def test_an_object_wrapped_in_a_list_is_unwrapped() -> None:
    unreal = FakeUnreal(tool_reply("ok"))
    relay.answer(garbled([{"folderPath": "A"}]), unreal.post)
    assert unreal.sent[0]["params"]["arguments"]["arguments"] == {"folderPath": "A"}


def test_an_empty_list_means_no_arguments() -> None:
    unreal = FakeUnreal(tool_reply("ok"))
    relay.answer(garbled([]), unreal.post)
    assert unreal.sent[0]["params"]["arguments"]["arguments"] == {}


def test_a_restarted_unreal_gets_a_new_session_and_the_call_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unreal answers 404 to a session from before its restart."""
    known, seen = ["one"], []

    class Reply:
        def __init__(self, session: str) -> None:
            self.headers = {"Mcp-Session-Id": session}

        def __enter__(self) -> "Reply":
            return self

        def __exit__(self, *_: Any) -> None: ...

        def read(self) -> bytes:
            return b'{"jsonrpc": "2.0", "id": 7, "result": {}}'

    def urlopen(sent: Any, timeout: float) -> Reply:
        method, session = json.loads(sent.data)["method"], sent.headers.get("Mcp-session-id", "")
        seen.append((method, session))
        if method != "initialize" and session != known[0]:
            raise relay.urllib.error.HTTPError(sent.full_url, 404, "", {}, io.BytesIO(b""))
        return Reply(known[0])

    monkeypatch.setattr(relay.urllib.request, "urlopen", urlopen)
    unreal = relay.UnrealHttp("http://127.0.0.1:1/mcp")
    unreal.post({"id": 0, "method": "initialize"})
    known[0] = "two"
    assert unreal.post(request(folderPath="X")) == {"jsonrpc": "2.0", "id": 7, "result": {}}
    assert seen[1:] == [("tools/call", "one"), ("initialize", ""), ("notifications/initialized", "two"), ("tools/call", "two")]
