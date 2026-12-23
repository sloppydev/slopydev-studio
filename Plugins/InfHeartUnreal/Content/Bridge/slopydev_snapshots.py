"""Saved versions of a game project, and the way back to one.

Only files that changed are stored again. Going back never deletes: what is replaced is stored first, and files
that are new since then are moved aside.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import time
from typing import Any, Dict, Iterator, List, NamedTuple

LEFT_OUT = frozenset({"Saved", "Intermediate", "DerivedDataCache", ".git", ".vs", "node_modules", "__pycache__"})
CODE = frozenset({".cpp", ".h", ".inl", ".cs"})
CHUNK = 4 * 1024 * 1024
SPARE_BYTES = 20 * 1024 ** 3
Json = Dict[str, Any]


class SnapshotError(RuntimeError):
    """The version could not be saved or brought back. The message is for the user."""


class Change(NamedTuple):
    restored: List[str]
    set_aside: List[str]


class Snapshots:
    def __init__(self, project_dir: pathlib.Path) -> None:
        self.project = project_dir
        self.root = project_dir / "Saved" / "InfHeartUnreal" / "Snapshots"
        self.objects = self.root / "objects"

    def _files(self) -> Iterator[pathlib.Path]:
        for folder, folders, names in os.walk(self.project):
            folders[:] = sorted(f for f in folders if f not in LEFT_OUT)
            yield from (pathlib.Path(folder) / name for name in sorted(names))

    def _manifest(self, name: str) -> pathlib.Path:
        return self.root / f"{name}.json"

    def names(self) -> List[str]:
        return sorted(p.stem for p in self.root.glob("*.json")) if self.root.is_dir() else []

    def load(self, name: str) -> Json:
        try:
            return json.loads(self._manifest(name).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SnapshotError(f"The saved version {name!r} cannot be read.") from exc

    def _store(self, path: pathlib.Path) -> str:
        """Copies while hashing, so the stored bytes are the ones that were hashed."""
        spare = self.objects / f"copy-{os.getpid()}.tmp"
        digest = hashlib.sha256()
        with path.open("rb") as source, spare.open("wb") as target:
            while chunk := source.read(CHUNK):
                digest.update(chunk)
                target.write(chunk)
        name = digest.hexdigest()
        kept = self.objects / name[:2] / name
        if kept.exists():
            spare.unlink()
        else:
            kept.parent.mkdir(exist_ok=True)
            os.replace(spare, kept)
        return name

    def take(self, label: str) -> str:
        """Saves the project as it is on disk now. Returns the version's name."""
        self.objects.mkdir(parents=True, exist_ok=True)
        before = self.load(self.names()[-1])["files"] if self.names() else {}
        found = [(p, p.stat()) for p in self._files()]
        needed = sum(s.st_size for p, s in found if not self._is_known(p, s, before))
        if shutil.disk_usage(self.root).free < needed + SPARE_BYTES:
            raise SnapshotError(f"The disk is too full to save a version: {needed / 1024 ** 3:.1f} GB are needed, and 20 GB must stay free.")
        files = {}
        for path, stat in found:
            key = path.relative_to(self.project).as_posix()
            sha = before[key]["sha"] if self._is_known(path, stat, before) else self._store(path)
            files[key] = {"size": stat.st_size, "mtime": stat.st_mtime_ns, "sha": sha}
        name = time.strftime("%Y%m%d-%H%M%S")
        while self._manifest(name).exists():
            name += "b"
        spare = self.root / f"{name}.tmp"
        spare.write_text(json.dumps({"label": label, "files": files}), encoding="utf-8")
        os.replace(spare, self._manifest(name))
        return name

    def _is_known(self, path: pathlib.Path, stat: os.stat_result, before: Json) -> bool:
        old = before.get(path.relative_to(self.project).as_posix())
        return bool(old and old["size"] == stat.st_size and old["mtime"] == stat.st_mtime_ns)

    def restore(self, name: str) -> Change:
        """Brings a version back. Unreal must be closed. The present state is saved first."""
        wanted = self.load(name)["files"]
        missing = [k for k, f in wanted.items() if not (self.objects / f["sha"][:2] / f["sha"]).exists()]
        if missing:
            raise SnapshotError(f"The saved version {name} is not complete ({len(missing)} files are missing). Nothing was changed.")
        present = self.load(self.take(f"before going back to {name}"))["files"]
        aside = self.root / "set_aside" / time.strftime("%Y%m%d-%H%M%S")
        extra = [k for k in present if k not in wanted]
        for key in extra:
            (aside / key).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(self.project / key), str(aside / key))
        changed = [k for k, f in wanted.items() if k not in present or present[k]["sha"] != f["sha"]]
        for key in changed:
            self._bring_back(key, wanted[key])
        return Change(changed, extra)

    def _bring_back(self, key: str, file: Json) -> None:
        target = self.project / key
        target.parent.mkdir(parents=True, exist_ok=True)
        spare = target.with_name(target.name + ".restoring")
        shutil.copyfile(self.objects / file["sha"][:2] / file["sha"], spare)
        if target.suffix not in CODE:  # code keeps the present time, or the compiler takes it for already built
            os.utime(spare, ns=(file["mtime"], file["mtime"]))
        os.replace(spare, target)
