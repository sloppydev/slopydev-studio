"""What stands on the running game's screen: its texts and buttons, read from Unreal's widget tree."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, NamedTuple, Optional

TOOLSET = "SlateInspectorToolset.SlateInspectorToolset"
TREE_DEPTH = 80
SMALL = {"width": 32, "height": 24}  # a window of the editor while the mouse clicks past it
COVERED_BY = re.compile(r"in window '(?P<title>.*?)', not to ")
LINE = re.compile(r'^(?P<indent> *)(?P<kind>[a-z]+)(?: "(?P<text>.*)")?(?: \[[a-z ]+\])* \[pos=-?\d+,-?\d+ size=(?P<width>\d+),(?P<height>\d+)\](?: \[[a-z]+=[^\]]*\])*? \[ref=(?P<ref>\w+)\]')


class Widget(NamedTuple):
    kind: str
    text: str
    ref: str
    depth: int
    area: int


def _widgets(tree: str) -> List[Widget]:
    found = []
    for line in tree.splitlines():
        match = LINE.match(line)
        if match:
            words = (match["text"] or "").replace("\\n", "\n").replace("\\r", "").replace('\\"', '"').strip()
            found.append(Widget(match["kind"], words, match["ref"], len(match["indent"]), int(match["width"]) * int(match["height"])))
    return found


def game_screen(tree: str) -> List[Widget]:
    """The widgets inside the game's own view. The editor around it and its preview pictures have nothing in theirs."""
    rows, best = _widgets(tree), []  # type: List[Widget], List[Widget]
    best_area = 0
    for at, view in enumerate(rows):
        if view.kind != "viewport" or view.area <= best_area:
            continue
        end = next((n for n in range(at + 1, len(rows)) if rows[n].depth <= view.depth), len(rows))
        inside = [w for w in rows[at + 1:end] if w.area and w.text]
        if inside:
            best, best_area = inside, view.area
    return best


def find(screen: List[Widget], wanted: str) -> Optional[Widget]:
    """The button with this text, or else any text that fits."""
    needle = " ".join(wanted.lower().split())
    order = sorted(screen, key=lambda w: w.kind == "text")
    exact = next((w for w in order if " ".join(w.text.lower().split()) == needle), None)
    return exact or next((w for w in order if needle and needle in w.text.lower()), None)


def refusal_reason(refusal: Any) -> str:
    """Why Unreal did not click, in its own words."""
    try:
        told = json.loads(refusal) if isinstance(refusal, str) else refusal
    except ValueError:
        return str(refusal)[:500]
    return str(told.get("reason", "") if isinstance(told, dict) else told)[:500]


def window_in_the_way(reason: str, windows: Any) -> Optional[Dict[str, Any]]:
    """The window of the editor that lies over the button. The first one is the main window, which holds the game itself."""
    match = COVERED_BY.search(reason)
    others = (json.loads(windows) if isinstance(windows, str) else windows)[1:] if match else []
    return next((w for w in others if match and w["title"] == match["title"]), None)
