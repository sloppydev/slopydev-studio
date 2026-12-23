"""Remembers which agent chat belongs to which SLOPYDEV chat, so Resume brings the agent's memory back.

Claude, Codex and Grok each give a chat an id of their own. SLOPYDEV saves chats under a different id.
Stored in %LOCALAPPDATA%/SlopyDev/chat_links.json as {"<SLOPYDEV id>": "<agent id>"}, oldest first.
"""

from __future__ import annotations

import json
import os
import pathlib

MAX_LINKS = 200


def links_path() -> pathlib.Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return pathlib.Path(base) / "SlopyDev" / "chat_links.json"


def _read() -> dict[str, str]:
    try:
        data = json.loads(links_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def find(session_id: str) -> str:
    """The agent's own id for a saved chat, or "" when none was written down."""
    return str(_read().get(session_id) or "")


def remember(session_id: str, cli_session_id: str) -> None:
    """Links the two ids. Raises OSError when the file cannot be written."""
    others = {key: value for key, value in _read().items() if key != session_id}
    newest = dict(list({**others, session_id: cli_session_id}.items())[-MAX_LINKS:])
    path = links_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_suffix(f".{os.getpid()}.tmp")
    draft.write_text(json.dumps(newest, indent=1), encoding="utf-8")
    os.replace(draft, path)
