"""Where an open Unreal listens. With two projects open, each has its own address, and mixing them up would change the wrong game."""

from __future__ import annotations

import json
import os
import pathlib
from typing import Optional

DEFAULT_URL = "http://127.0.0.1:8000/mcp"


def notes_folder() -> pathlib.Path:
    """Each Unreal with SLOPYDEV writes a small file here with its process id and its address."""
    return pathlib.Path(os.environ.get("LOCALAPPDATA") or ".") / "InfHeartUnreal" / "instances"


def own_url(pid: int = 0, folder: Optional[pathlib.Path] = None) -> str:
    """The address of the Unreal that this runs in."""
    note = (folder or notes_folder()) / f"ue59_{pid or os.getpid()}.json"
    try:
        return str(json.loads(note.read_text(encoding="utf-8-sig"))["mcp_url"]) or DEFAULT_URL
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT_URL  # not written yet: the first Unreal gets this address
