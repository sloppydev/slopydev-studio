"""A message sent while the agent is still starting waits for it, and no message is ever lost."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

PLUGIN = pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal"
APP = (PLUGIN / "Content/WebUI/app.js").read_text(encoding="utf-8")
HOST = (PLUGIN / "Source/InfHeartUnrealEditor/Private/InfHeartACPHost.cpp").read_text(encoding="utf-8")
FUNCTIONS = ("enqueueFollowUp", "waitForAgent", "sendWaitingMessage", "keepUnsentMessage")


def run_js(steps: str) -> object:
    """Runs the queue functions from app.js in Node with a stand-in page, and returns what `steps` returns."""
    if not shutil.which("node"):
        pytest.skip("Node.js is not installed")
    found = [re.search(rf"^  function {fn}\(.*?^  }}$", APP, re.M | re.S) for fn in FUNCTIONS]
    assert all(found), "app.js is missing one of the queue functions"
    code = "\n".join(m.group(0) for m in found if m)
    script = f"""const sent = []; const input = {{ value: '' }};
const state = {{ queuedMessages: [], isAgentStarting: false, sendWhenReady: false, turnActive: false }};
const $ = () => input; const renderQueueBar = () => {{}}; const autoGrowPrompt = () => {{}};
const sendPrompt = (text) => sent.push(text); const setTimeout = (fn) => fn();
{code}
process.stdout.write(JSON.stringify((() => {{ {steps} }})()));"""
    done = subprocess.run(["node", "-"], input=script.encode(), capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr.decode()
    return json.loads(done.stdout)


def test_an_early_message_goes_out_once_when_the_agent_is_ready() -> None:
    assert run_js("waitForAgent('hi'); sendWaitingMessage(); sendWaitingMessage(); return [sent, state.queuedMessages];") == [["hi"], []]


def test_several_early_messages_keep_their_order() -> None:
    result = run_js("waitForAgent('one'); waitForAgent('two'); sendWaitingMessage(); return [sent, state.queuedMessages];")
    assert result == [["one"], ["two"]]


def test_an_ordinary_follow_up_is_not_sent_by_a_reconnect() -> None:
    assert run_js("enqueueFollowUp('later'); sendWaitingMessage(); return [sent, state.queuedMessages];") == [[], ["later"]]


def test_nothing_is_sent_into_a_running_turn() -> None:
    assert run_js("waitForAgent('hi'); state.turnActive = true; sendWaitingMessage(); return sent;") == []


def test_an_unsent_message_returns_to_the_box_without_replacing_new_text() -> None:
    assert run_js("keepUnsentMessage('lost?'); return input.value;") == "lost?"
    assert run_js("input.value = 'new'; keepUnsentMessage('lost?'); return input.value;") == "lost?\nnew"


def test_an_unsent_message_waits_if_the_agent_is_starting() -> None:
    assert run_js("state.isAgentStarting = true; keepUnsentMessage('hi'); return [input.value, state.queuedMessages];") == ["", ["hi"]]


def test_attachments_are_only_cleared_after_a_successful_send() -> None:
    send = APP[APP.index("async function sendPrompt("):APP.index("// --- Wire UI ---")]
    assert send.index("sendpromptjson(") < send.index("state.referenceImages = ")


def test_the_plugin_does_not_call_a_starting_agent_an_error() -> None:
    body = HOST[HOST.index("bool FInfHeartACPHost::SendPrompt("):HOST.index("void FInfHeartACPHost::CancelTurn()")]
    assert body.index("IsStarting()") < body.index('TEXT("error")')
    assert "Gemini CLI ACP session is not ready" not in HOST
