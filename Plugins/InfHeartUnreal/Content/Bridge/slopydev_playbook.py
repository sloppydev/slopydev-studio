"""The design playbook: which targets fit the genre and the feeling this game is going for."""

from __future__ import annotations

import json
import pathlib
import re
from typing import Any, Dict, List

FOLDER = pathlib.Path(__file__).resolve().parent / "playbook"
MAX_FEELINGS = 3
MAX_GENRES = 2
Json = Dict[str, Any]


def _sections(name: str) -> Dict[str, str]:
    parts = re.split(r"^## (\S+)\s*$", (FOLDER / name).read_text(encoding="utf-8"), flags=re.M)
    return {key: body.strip() for key, body in zip(parts[1::2], parts[2::2])}


def genres() -> List[str]:
    return list(_sections("GENRES.md"))


def feelings() -> List[str]:
    return list(_sections("FEELINGS.md"))


def _known(wanted: List[str], known: List[str], limit: int, kind: str) -> List[str]:
    chosen = [str(w).strip().lower().replace(" ", "-") for w in wanted if str(w).strip()]
    unknown = [c for c in chosen if c not in known]
    if unknown or not chosen or len(chosen) > limit:
        raise ValueError(f"Choose 1 to {limit} {kind} from: {', '.join(known)}.")
    return list(dict.fromkeys(chosen))


def targets(wanted_genres: List[str], wanted_feelings: List[str]) -> str:
    """The parts of the playbook that apply to this game."""
    by_genre, by_feeling = _sections("GENRES.md"), _sections("FEELINGS.md")
    genre = _known(wanted_genres, list(by_genre), MAX_GENRES, "genres")
    feeling = _known(wanted_feelings, list(by_feeling), MAX_FEELINGS, "feelings")
    return "\n\n".join([
        (FOLDER / "CORE.md").read_text(encoding="utf-8").strip(),
        *(f"## Genre: {g}\n{by_genre[g]}" for g in genre),
        *(f"## Feeling: {f}\n{by_feeling[f]}" for f in feeling),
    ])


def _path(project_dir: pathlib.Path) -> pathlib.Path:
    return project_dir / ".infheart" / "direction.json"


def save_direction(project_dir: pathlib.Path, direction: Json) -> Json:
    """What the game is going for. The builder, the Critic and the Producer all read it."""
    kept = {
        "genres": _known(direction.get("genres") or [], genres(), MAX_GENRES, "genres"),
        "feelings": _known(direction.get("feelings") or [], feelings(), MAX_FEELINGS, "feelings"),
        "references": [str(r)[:200] for r in direction.get("references") or []][:8],
    }
    _path(project_dir).parent.mkdir(parents=True, exist_ok=True)
    _path(project_dir).write_text(json.dumps(kept, indent=2), encoding="utf-8")
    return kept


def for_project(project_dir: pathlib.Path) -> str:
    """The targets of this project, or nothing when no direction has been chosen."""
    try:
        direction = json.loads(_path(project_dir).read_text(encoding="utf-8"))
        like = ", ".join(direction.get("references") or [])
        return (f"It should feel like: {like}\n\n" if like else "") + targets(direction["genres"], direction["feelings"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""
