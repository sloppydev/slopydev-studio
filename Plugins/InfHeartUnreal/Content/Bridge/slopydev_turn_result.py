"""How one turn of an agent CLI ended: what it cost by itself, and whether it was cut off before the work was done."""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional

import slopydev_chat_links as chat_links

Json = Dict[str, Any]
MAX_CHATS = 200
CLI_ITSELF = "<synthetic>"  # the model name on words that come from the Claude CLI and not from a model
LIMIT_WORDS = ("limit", "quota", "overloaded", "429", "529", "resets")


def is_limit(text: str) -> bool:
    return any(word in text.lower() for word in LIMIT_WORDS)


def own_cost(chat_id: str, total: float, is_resumed: bool) -> Optional[float]:
    """The CLI reports the cost of the whole chat so far. This is the part of the last turn.

    Returns None for a resumed chat whose earlier cost is unknown. Raises OSError when the total cannot be kept.
    """
    path = chat_links.links_path().with_name("chat_costs.json")
    try:
        totals = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        totals = {}
    totals = totals if isinstance(totals, dict) else {}
    before = totals.get(chat_id)
    newest = dict(list({**{k: v for k, v in totals.items() if k != chat_id}, chat_id: total}.items())[-MAX_CHATS:])
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_suffix(f".{os.getpid()}.tmp")
    draft.write_text(json.dumps(newest, indent=1), encoding="utf-8")
    os.replace(draft, path)
    if before is None:
        return None if is_resumed else total
    return total - before if total >= before else total


def problem(result: Json, refused_until: Optional[float], is_cli_speaking: bool = False) -> Optional[Json]:
    """Why the turn ended before the work was done, or None. `refused_until` is when the plan's limit ends, if it was hit.

    `is_cli_speaking` tells that the last words came from the CLI: it breaks off with a message of its own.
    """
    if not result.get("is_error") and not is_cli_speaking:
        return None
    text = str(result.get("result") or result.get("subtype") or "The turn ended with an error.")
    return {"text": text[:500], "is_limit": refused_until is not None or is_limit(text), "resets_at": refused_until or 0}


def refused_until(info: Json) -> Optional[float]:
    """From a rate limit event: when the plan works again, or None while it still does."""
    if info.get("status") != "rejected" or info.get("isUsingOverage"):
        return None
    try:
        return float(info.get("resetsAt") or 0)
    except (TypeError, ValueError):
        return 0.0
