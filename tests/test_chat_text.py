"""How the cockpit joins and draws the agent's chat text."""

from __future__ import annotations

import io
import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

CONTENT = pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content"
APP_JS = CONTENT / "WebUI/app.js"
CHAT_FUNCTIONS = ("escapeHtml", "splitTableRow", "readTable", "renderMarkdown", "joinAgentText")

sys.path.insert(0, str(CONTENT / "Bridge"))
import slopydev_provider_acp as acp  # noqa: E402


def call_js(name: str, *args: object) -> str:
    """Runs one of app.js's own functions in Node and returns its result."""
    if not shutil.which("node"):
        pytest.skip("Node.js is not installed")
    source = APP_JS.read_text(encoding="utf-8")
    found = [re.search(rf"^  function {fn}\(.*?^  }}$", source, re.M | re.S) for fn in CHAT_FUNCTIONS]
    code = "\n".join(m.group(0) for m in found if m)
    script = f"const window = {{}};\n{code}\nprocess.stdout.write(JSON.stringify({name}(...{json.dumps(args)})));"
    done = subprocess.run(["node", "-"], input=script.encode(), capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr.decode()
    return json.loads(done.stdout)


def test_text_after_a_tool_call_starts_a_new_paragraph() -> None:
    assert call_js("joinAgentText", "Tools I have.", "Tools ready.", True) == "Tools I have.\n\nTools ready."


@pytest.mark.parametrize("buffer, text, after_tool, expected", [
    ("Buil", "ding", False, "Building"),
    ("", "First words", True, "First words"),
    ("Done.\n\n", "\nNext", True, "Done.\n\nNext"),
    ("List:", "\n  - indented", True, "List:\n\n  - indented"),
])
def test_text_is_otherwise_joined_as_sent(buffer: str, text: str, after_tool: bool, expected: str) -> None:
    assert call_js("joinAgentText", buffer, text, after_tool) == expected


def test_table_is_drawn_as_a_table() -> None:
    html = call_js("renderMarkdown", "Assets:\n| Asset | Tris |\n|---|--:|\n| `SM_Tent` | **144** |\n| Rock |\nDone.")
    assert html == (
        '<p>Assets:</p><div class="md-table"><table><thead><tr><th>Asset</th><th class="is-right">Tris</th></tr></thead>'
        '<tbody><tr><td><code>SM_Tent</code></td><td class="is-right"><strong>144</strong></td></tr>'
        '<tr><td>Rock</td><td class="is-right"></td></tr></tbody></table></div><p>Done.</p>'
    )


def test_escaped_pipe_stays_in_its_cell() -> None:
    html = call_js("renderMarkdown", "| Key | Use |\n| --- | :-: |\n| `a \\| b` | either |")
    assert '<td><code>a | b</code></td><td class="is-center">either</td>' in html


def test_table_text_cannot_add_html() -> None:
    html = call_js("renderMarkdown", "| A |\n|---|\n| <img src=x onerror=alert(1)> |")
    assert "<img" not in html and "&lt;img" in html


@pytest.mark.parametrize("text", ["either | or", "a | b\nc | d", "| a | b |\n|---|", "| still streaming |"])
def test_lines_that_only_look_like_a_table_stay_text(text: str) -> None:
    assert "<table" not in call_js("renderMarkdown", text)


def test_two_chatgpt_messages_do_not_run_together(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    events = [{"type": "item.completed", "item": {"id": str(i), "type": "agent_message", "text": t}}
              for i, t in enumerate(("Looking now.", "All done."))]

    class FakeProcess:
        returncode = 0
        stdin = io.StringIO()
        stderr: tuple[str, ...] = ()
        stdout = [json.dumps(e) + "\n" for e in events]

        def wait(self, timeout: float | None = None) -> int:
            return 0

    sent: list[str] = []
    monkeypatch.setattr(acp, "find_cli_binary", lambda provider: "codex")
    monkeypatch.setattr(acp, "detect_provider_meta", lambda provider, binary: {})
    monkeypatch.setattr(acp.tempfile, "mkdtemp", lambda prefix: str(tmp_path))
    agent = acp.SlopyDevAcpAdapter("chatgpt")
    monkeypatch.setattr(agent, "emit_update", lambda update: sent.append(update["content"]["text"]))
    monkeypatch.setattr(acp.subprocess, "Popen", lambda *a, **k: FakeProcess())
    agent.run_turn_chatgpt("hi", [])
    assert "".join(sent) == "Looking now.\n\nAll done."
