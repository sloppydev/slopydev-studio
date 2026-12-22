#!/usr/bin/env python3
"""
SLOPYDEV Direct3D-V3 1.1: talking to ComfyUI (submit, follow, resume, cancel, download)
========================================================================================
Used by slopydev_comfyui_direct3d_worker.py. Rules this module keeps:

  - A job ComfyUI is still working on is never reported as failed because of a clock.
    Time spent waiting in ComfyUI's queue does not count towards the run limit.
  - Only files written by a save node count as results. Previews (type "temp") never do.
  - Every failure after submission names the prompt_id, so the work can be picked up again.
"""

from __future__ import annotations

import json
import mimetypes
import pathlib
import re
import shutil
import struct
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

import slopydev_direct3d_aim as d3daim
import slopydev_direct3d_graph as d3dgraph

try:
    import websocket as _ws_client  # websocket-client
except Exception:
    _ws_client = None

try:
    from PIL import Image, ImageChops
except Exception:
    Image = None
    ImageChops = None

USER_AGENT = "SLOPYDEV-Direct3D/2.5"
OUTPUT_PREFIX = "slopydev_"

DEFAULT_RUN_LIMIT_SEC = 7200.0
FINISH_RUN_LIMIT_SEC = 900.0
POLL_SEC = 3.0
OFFLINE_GRACE_SEC = 45.0
MISSING_GRACE_SEC = 12.0
MIN_ALIGNMENT = 0.80
FREE_WAIT_SEC = 4.0  # ComfyUI clears its memory between jobs, about once a second

OUT_OF_MEMORY = re.compile(r"out of memory|allocat\w* .*memory|\bOOM\b", re.I)
GPU_STUCK = re.compile(r"\baimdo\b|\bcudnn\b|\bcublas\b|\bcuda err(?:or)?\b|\bCUDA_ERROR", re.I)

MODEL_EXTS = (".glb", ".gltf", ".fbx", ".obj", ".ply", ".stl")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".tga")

# Rough share of the run time per node, so the progress bar moves with the real work.
NODE_WEIGHTS = {
    "KSampler": 12.0, "RemeshMesh": 10.0, "Direct3DV3Decode": 5.0, "DecimateMesh": 4.0,
    "Direct3DV3UpsampleStage": 3.0, "Direct3DV3Conditioning": 3.0, "VaeDecodeShapeTrellis": 3.0,
    "UnwrapMesh": 3.0, "BakeAmbientOcclusion": 3.0, "BakeTextureFromViews": 2.0,
}


class JobError(Exception):
    """A job that did not produce a mesh. `resumable` means ComfyUI may still have or finish it."""

    def __init__(self, message: str, prompt_id: str = "", resumable: bool = False, cancelled: bool = False,
                 is_gpu_trouble: bool = False) -> None:
        super().__init__(message)
        self.is_gpu_trouble = is_gpu_trouble
        self.prompt_id = prompt_id
        self.resumable = resumable
        self.cancelled = cancelled


class ComfyFile(NamedTuple):
    filename: str
    subfolder: str
    type: str
    node: str

    @property
    def annotated(self) -> str:
        path = f"{self.subfolder}/{self.filename}" if self.subfolder else self.filename
        return f"{path} [{self.type}]"


def emit_event(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def sanitize_name(name: str, fallback: str = "Direct3DAsset") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_\-]+", "_", (name or "").strip()).strip("_") or fallback
    if cleaned[0].isdigit():
        cleaned = "SM_" + cleaned
    return cleaned[:48]


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def comfy_http_json(
    base_url: str,
    path: str,
    method: str = "GET",
    body_obj: Optional[Dict[str, Any]] = None,
    timeout: float = 15.0,
) -> Tuple[int, Any, str]:
    """Returns (status, json, error). Status 0 = not reachable, -1 = reachable but too busy to answer."""
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    data = None
    if body_obj is not None:
        data = json.dumps(body_obj).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base_url.rstrip("/") + path, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if raw.strip() else {}), ""
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {"error": raw or str(exc)}
        return exc.code, parsed, f"HTTP {exc.code}: {raw[:300]}"
    except TimeoutError as exc:
        return -1, {}, str(exc)
    except Exception as exc:
        is_timeout = "timed out" in str(exc).lower()
        return (-1 if is_timeout else 0), {}, str(exc)


def comfy_upload_image(base_url: str, image_path: pathlib.Path, subfolder: str = "slopydev") -> Tuple[bool, str, str]:
    """Uploads an image to ComfyUI POST /upload/image and returns (ok, comfy_image_ref, error)."""
    if not image_path.is_file():
        return False, "", f"Image file not found: {image_path}"
    mime_type = mimetypes.guess_type(str(image_path))[0] or "image/png"
    boundary = "----SlopyDevComfyBoundary" + uuid.uuid4().hex
    suffix = image_path.suffix.lower() or ".png"
    # The random part keeps two pictures with the same file name from overwriting each other.
    upload_name = f"{OUTPUT_PREFIX}{uuid.uuid4().hex[:10]}_{sanitize_name(image_path.stem, 'img')}{suffix}"

    def field(name: str, value: str) -> bytes:
        return f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")

    body = b"".join([
        field("type", "input"),
        field("overwrite", "true"),
        field("subfolder", subfolder) if subfolder else b"",
        f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{upload_name}"\r\n'.encode("utf-8"),
        f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8"),
        image_path.read_bytes(),
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ])
    req = urllib.request.Request(
        base_url.rstrip("/") + "/upload/image",
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            parsed = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        return False, "", f"ComfyUI /upload/image HTTP {exc.code}: {err_body[:240]}"
    except Exception as exc:
        return False, "", f"ComfyUI /upload/image failed: {exc}"
    name = parsed.get("name") or upload_name
    sub = parsed.get("subfolder") or ""
    return True, (f"{sub}/{name}" if sub else name), ""


def comfy_download(base_url: str, item: ComfyFile, dest_path: pathlib.Path, local_output_dir: str = "") -> bool:
    """Downloads through /view, or copies from the local output folder if that fails."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    partial = dest_path.with_name(dest_path.name + ".part")
    query = urllib.parse.urlencode({"filename": item.filename, "subfolder": item.subfolder, "type": item.type})
    try:
        req = urllib.request.Request(f"{base_url.rstrip('/')}/view?{query}", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=180.0) as resp, open(partial, "wb") as handle:
            expected = int(resp.headers.get("Content-Length") or 0)
            shutil.copyfileobj(resp, handle)
        size = partial.stat().st_size
        if size > 0 and (not expected or size == expected):
            partial.replace(dest_path)
            return True
    except (OSError, ValueError):
        pass
    if partial.exists():
        partial.unlink()
    if local_output_dir and item.type == "output":
        src = pathlib.Path(local_output_dir) / item.subfolder / item.filename
        if src.is_file() and src.stat().st_size > 0:
            shutil.copy2(src, dest_path)
            return True
    return False


# ---------------------------------------------------------------------------
# Prompt state
# ---------------------------------------------------------------------------

class PromptState(NamedTuple):
    kind: str  # done | error | cancelled | running | queued | missing | busy | offline
    entry: Optional[Dict[str, Any]] = None
    ahead: int = 0
    detail: str = ""
    is_gpu_trouble: bool = False


def _history_error(entry: Dict[str, Any]) -> PromptState:
    status = entry.get("status") or {}
    for message in reversed(status.get("messages") or []):
        if not isinstance(message, list) or len(message) != 2 or not isinstance(message[1], dict):
            continue
        name, data = message
        if name == "execution_interrupted":
            return PromptState("cancelled", entry, detail="The job was cancelled in ComfyUI.")
        if name == "execution_error":
            where = data.get("node_type") or f"node {data.get('node_id')}"
            reason = str(data.get("exception_message") or "")
            return PromptState("error", entry, detail=describe_failure(where, reason), is_gpu_trouble=is_gpu_failure(reason))
    return PromptState("error", entry, detail="ComfyUI reported an error without details.")


def is_gpu_failure(message: str) -> bool:
    return bool(OUT_OF_MEMORY.search(message) or GPU_STUCK.search(message))


def describe_failure(where: str, message: str) -> str:
    text = f"ComfyUI failed in {where}: {message.strip()[:600]}"
    if OUT_OF_MEMORY.search(message):
        text += " (The GPU ran out of memory: close other GPU programs or use VramProfile 'low_8gb'.)"
    elif GPU_STUCK.search(message):
        text += " (The graphics card stopped working for ComfyUI. Restart ComfyUI, then make the model again.)"
    return text


def prompt_state(base_url: str, prompt_id: str) -> PromptState:
    """Asks ComfyUI where a prompt is. History wins over the queue."""
    quoted = urllib.parse.quote(prompt_id)
    code, history, err = comfy_http_json(base_url, f"/history/{quoted}")
    if code in (0, -1):
        return PromptState("offline" if code == 0 else "busy", detail=err)
    entry = history.get(prompt_id) if isinstance(history, dict) else None
    if isinstance(entry, dict):
        status = entry.get("status") or {}
        if str(status.get("status_str") or "").lower() == "error":
            return _history_error(entry)
        return PromptState("done", entry)

    code, queue, err = comfy_http_json(base_url, "/queue")
    if code in (0, -1):
        return PromptState("offline" if code == 0 else "busy", detail=err)
    queue = queue if isinstance(queue, dict) else {}

    def ids(key: str) -> List[Tuple[float, str]]:
        items = [i for i in queue.get(key) or [] if isinstance(i, list) and len(i) > 1]
        return [(float(i[0]), str(i[1])) for i in items]

    running, pending = ids("queue_running"), sorted(ids("queue_pending"))
    if any(pid == prompt_id for _n, pid in running):
        return PromptState("running")
    for index, (_number, pid) in enumerate(pending):
        if pid == prompt_id:
            return PromptState("queued", ahead=index + len(running))
    return PromptState("missing")


# ---------------------------------------------------------------------------
# Following a prompt
# ---------------------------------------------------------------------------

class Progress:
    """Maps node events to a percentage inside [start, end], and never moves backwards."""

    def __init__(self, graph: Dict[str, Any], prompt_id: str, start: int, end: int, label: str, job_id: str = "") -> None:
        self._classes = {nid: str(node.get("class_type")) for nid, node in graph.items() if isinstance(node, dict)}
        self._total = sum(self._weight(nid) for nid in self._classes) or 1.0
        self._done: set = set()
        self._current = ""
        self._job_id = job_id or prompt_id  # the sculpt, which is what a job is resumed by
        self._prompt_id, self._start, self._end, self._label = prompt_id, start, end, label
        self._last = start

    def _weight(self, nid: str) -> float:
        return NODE_WEIGHTS.get(self._classes.get(nid, ""), 1.0)

    def _emit(self, fraction: float, stage: str, status: str = "running") -> None:
        value = int(self._start + max(0.0, min(1.0, fraction)) * (self._end - self._start))
        self._last = max(self._last, value)
        emit_event({"event": "progress", "prompt_id": self._job_id, "active_prompt_id": self._prompt_id, "status": status,
                    "progress": self._last, "node": self._current, "stage": stage})

    def queued(self, ahead: int) -> None:
        self._emit(0.0, f"Waiting in ComfyUI's queue ({ahead} job(s) ahead)...", "queued")

    def cached(self, nodes: List[str]) -> None:
        self._done.update(n for n in nodes if n in self._classes)

    def node(self, nid: str) -> None:
        if self._current:
            self._done.add(self._current)
        self._current = nid
        self._report(0.0, "")

    def step(self, value: int, maximum: int) -> None:
        self._report(value / max(1, maximum), f" (step {value}/{maximum})")

    def _report(self, part: float, suffix: str) -> None:
        done = sum(self._weight(n) for n in self._done) + part * self._weight(self._current)
        name = self._classes.get(self._current, "starting")
        self._emit(done / self._total, f"{self._label}: {name}{suffix}")


def _open_socket(base_url: str, client_id: str) -> Any:
    if _ws_client is None:
        return None
    ws_base = re.sub(r"^http", "ws", base_url.rstrip("/"))
    try:
        sock = _ws_client.create_connection(f"{ws_base}/ws?clientId={urllib.parse.quote(client_id)}", timeout=5.0)
        sock.settimeout(POLL_SEC)
        return sock
    except Exception:
        return None


def _pump_socket(sock: Any, prompt_id: str, progress: Progress) -> Tuple[bool, bool]:
    """Reads one message. Returns (socket still usable, prompt ended)."""
    try:
        raw = sock.recv()
    except _ws_client.WebSocketTimeoutException:
        return True, False
    except Exception:
        return False, False
    if not isinstance(raw, str):
        return True, False  # binary preview image
    if not raw:
        return False, False
    try:
        message = json.loads(raw)
    except ValueError:
        return True, False
    data = message.get("data") or {}
    if data.get("prompt_id") != prompt_id:
        return True, False
    kind = message.get("type")
    if kind == "execution_cached":
        progress.cached([str(n) for n in data.get("nodes") or []])
    elif kind == "executing":
        if data.get("node") is None:
            return True, True
        progress.node(str(data["node"]))
    elif kind == "progress":
        progress.step(int(data.get("value") or 0), int(data.get("max") or 1))
    return True, kind in ("execution_success", "execution_error", "execution_interrupted")


def follow_prompt(
    base_url: str,
    prompt_id: str,
    progress: Progress,
    client_id: str,
    sock: Any = None,
    run_limit_sec: float = DEFAULT_RUN_LIMIT_SEC,
) -> Dict[str, Any]:
    """Waits for a prompt and returns its history entry. Raises JobError if there will be no result."""
    hint = f" Resume it with Direct3DImportCompletedJob, PromptId '{prompt_id}'."
    running_since: Optional[float] = None
    trouble_since: Optional[float] = None
    trouble_kind = ""
    next_poll = 0.0
    try:
        while True:
            ended = False
            if sock is not None:
                alive, ended = _pump_socket(sock, prompt_id, progress)
                if not alive:
                    sock.close()
                    sock = None
            else:
                time.sleep(min(1.0, POLL_SEC))
            now = time.monotonic()
            if not ended and now < next_poll:
                continue
            next_poll = now + POLL_SEC

            state = prompt_state(base_url, prompt_id)
            if state.kind == "done" and state.entry is not None:
                return state.entry
            if state.kind in ("error", "cancelled"):
                raise JobError(state.detail, prompt_id, cancelled=state.kind == "cancelled", is_gpu_trouble=state.is_gpu_trouble)
            if state.kind in ("offline", "missing"):
                if trouble_kind != state.kind or trouble_since is None:
                    trouble_kind, trouble_since = state.kind, now
                waited = now - trouble_since
                if state.kind == "offline" and waited >= OFFLINE_GRACE_SEC:
                    raise JobError("ComfyUI stopped answering while the job was running (closed or crashed). "
                                   "Start it again and queue the job again.", prompt_id, resumable=True)
                if state.kind == "missing" and waited >= MISSING_GRACE_SEC:
                    raise JobError(f"ComfyUI does not know prompt '{prompt_id}'. It was restarted, or the id is wrong. "
                                   "Finished meshes stay in ComfyUI's output folder.", prompt_id)
                continue
            trouble_since, trouble_kind = None, ""
            if state.kind == "queued":
                progress.queued(state.ahead)
            elif state.kind == "running":
                running_since = running_since if running_since is not None else now
            if running_since is not None and now - running_since > run_limit_sec:
                raise JobError(f"Still running in ComfyUI after {int(run_limit_sec // 60)} minutes, so SLOPYDEV stopped "
                               f"waiting. The job was not cancelled.{hint}", prompt_id, resumable=True)
            if sock is None and state.kind != "busy":
                sock = _open_socket(base_url, client_id)
    finally:
        if sock is not None:
            sock.close()


def run_prompt(
    base_url: str,
    graph: Dict[str, Any],
    start: int,
    end: int,
    label: str,
    run_limit_sec: float,
    on_queued: Any = None,
    job_id: str = "",
) -> Tuple[str, Dict[str, Any]]:
    """Runs a graph and returns (prompt_id, history entry). A graphics memory failure is cleared and tried once more."""
    try:
        return _run_once(base_url, graph, start, end, label, run_limit_sec, on_queued, job_id)
    except JobError as exc:
        if not exc.is_gpu_trouble or not _unload_models(base_url):
            raise
        emit_event({"event": "progress", "prompt_id": job_id or exc.prompt_id, "status": "running", "progress": start,
                    "stage": "The graphics card had trouble. Its memory was cleared, trying once more..."})
    return _run_once(base_url, graph, start, end, label, run_limit_sec, on_queued, job_id)


def _unload_models(base_url: str) -> bool:
    """Empties ComfyUI's graphics memory but keeps the steps it already finished, so a second run is shorter."""
    code, _resp, _err = comfy_http_json(base_url, "/free", "POST", {"unload_models": True})
    if code != 200:
        return False
    time.sleep(FREE_WAIT_SEC)
    return True


def _run_once(
    base_url: str,
    graph: Dict[str, Any],
    start: int,
    end: int,
    label: str,
    run_limit_sec: float,
    on_queued: Any,
    job_id: str,
) -> Tuple[str, Dict[str, Any]]:
    """Submits a graph and waits for it. Returns (prompt_id, history entry)."""
    client_id = f"{OUTPUT_PREFIX}{uuid.uuid4().hex[:12]}"
    sock = _open_socket(base_url, client_id)  # before submitting, so no event is missed
    prompt_id = str(uuid.uuid4())  # ours, so a job whose reply got lost can still be found
    body = {"prompt": graph, "client_id": client_id, "prompt_id": prompt_id}
    code, resp, err = comfy_http_json(base_url, "/prompt", "POST", body, 60.0)
    resp = resp if isinstance(resp, dict) else {}
    prompt_id = str(resp.get("prompt_id") or prompt_id)
    problems = _node_problems(resp.get("node_errors"), graph)
    was_too_busy_to_answer = code == -1
    if (code != 200 and not was_too_busy_to_answer) or problems:
        if sock is not None:
            sock.close()
        if code == 200:
            cancel_prompt(base_url, prompt_id)  # ComfyUI would run the valid half of a broken graph
        reason = problems or str((resp.get("error") or {}).get("message") if isinstance(resp.get("error"), dict)
                                 else resp.get("error") or err)
        raise JobError(f"ComfyUI rejected the workflow: {reason[:700]}")
    if on_queued is not None:
        on_queued(prompt_id)
    progress = Progress(graph, prompt_id, start, end, label, job_id)
    return prompt_id, follow_prompt(base_url, prompt_id, progress, client_id, sock, run_limit_sec)


def _node_problems(node_errors: Any, graph: Dict[str, Any]) -> str:
    if not isinstance(node_errors, dict):
        return ""
    found = []
    for nid, info in node_errors.items():
        name = str((graph.get(nid) or {}).get("class_type") or nid)
        for error in (info or {}).get("errors") or []:
            found.append(f"{name}: {error.get('message', '')} {error.get('details', '')}".strip())
    return "; ".join(found)


def cancel_prompt(base_url: str, prompt_id: str) -> bool:
    """Cancels one prompt, queued or running. Never touches other jobs in the queue."""
    state = prompt_state(base_url, prompt_id)
    if state.kind == "queued":
        code, _resp, _err = comfy_http_json(base_url, "/queue", "POST", {"delete": [prompt_id]})
        return code == 200
    if state.kind == "running":
        code, _resp, _err = comfy_http_json(base_url, "/interrupt", "POST", {"prompt_id": prompt_id})
        return code == 200
    return False


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

def list_outputs(entry: Dict[str, Any]) -> Tuple[List[ComfyFile], List[ComfyFile]]:
    """(models, images) of a history entry, in ComfyUI's order."""
    models: List[ComfyFile] = []
    images: List[ComfyFile] = []

    def visit(value: Any, node: str) -> None:
        if isinstance(value, list):
            for item in value:
                visit(item, node)
        elif isinstance(value, dict):
            name = value.get("filename")
            if isinstance(name, str) and name:
                item = ComfyFile(name, str(value.get("subfolder") or ""), str(value.get("type") or "output"), node)
                if name.lower().endswith(MODEL_EXTS):
                    models.append(item)
                elif name.lower().endswith(IMAGE_EXTS):
                    images.append(item)
            for inner in value.values():
                visit(inner, node)

    for node_id, output in (entry.get("outputs") or {}).items():
        visit(output, str(node_id))
    return models, images


def choose_meshes(models: List[ComfyFile]) -> Tuple[Optional[ComfyFile], Optional[ComfyFile]]:
    """(mesh to use, mesh to bake from). Only saved files count, never node previews."""
    saved = [m for m in models if m.type == "output"]
    high = next((m for m in saved if d3dgraph.HIGHPOLY_SUFFIX in m.filename), None)
    others = [m for m in saved if m is not high]
    main = next((m for m in others if "raw" not in m.filename.lower()), others[0] if others else high)
    return main, high or main


def history_graph(entry: Dict[str, Any]) -> Dict[str, Any]:
    prompt = entry.get("prompt")
    graph = prompt[2] if isinstance(prompt, list) and len(prompt) > 2 else None
    return graph if isinstance(graph, dict) else {}


def reference_views(graph: Dict[str, Any]) -> Tuple[Dict[str, str], List[d3dgraph.Box]]:
    """Which pictures a sculpt graph used: ({view: image ref}, crop boxes for a 4-view sheet)."""
    used = d3dgraph.prune_to_saved_mesh(d3dgraph.fold_switches(graph))
    crops = [n["inputs"].get("crop_region") for n in used.values() if n.get("class_type") == d3dgraph.CROP_NODE]
    loads = [n for _i, n in sorted(used.items()) if n.get("class_type") == "LoadImage"]
    if not loads:
        return {}, []
    if len(crops) == 4 and all(isinstance(c, dict) for c in crops):
        boxes = sorted((c["x"], c["y"], c["width"], c["height"]) for c in crops)
        return {view: loads[0]["inputs"]["image"] for view in d3dgraph.SHEET_ORDER}, boxes
    titles = [str((n.get("_meta") or {}).get("title") or "").lower() for n in loads]
    colors = [n for n, t in zip(loads, titles) if not any(k in t for k in ("clay", "grey", "gray", "refiner"))]
    return {"front": (colors or loads)[0]["inputs"]["image"]}, []


def saved_prefix(graph: Dict[str, Any]) -> str:
    names = [str((n.get("inputs") or {}).get("filename_prefix") or "") for n in graph.values()
             if isinstance(n, dict) and n.get("class_type") == d3dgraph.SAVE_MESH_NODE]
    ours = [n for n in names if n.startswith(OUTPUT_PREFIX) and d3dgraph.HIGHPOLY_SUFFIX not in n]
    return ours[0] if ours else ""


def find_latest_prompt(base_url: str) -> str:
    """Newest sculpt job SLOPYDEV sent to this ComfyUI: running, queued or finished."""
    candidates: List[Tuple[float, str]] = []

    def consider(item: Any) -> None:
        if isinstance(item, list) and len(item) > 2 and isinstance(item[2], dict):
            prefix = saved_prefix(item[2])
            if prefix and not prefix.endswith(d3dgraph.FINISHED_SUFFIX):
                candidates.append((float(item[0]), str(item[1])))

    code, queue, err = comfy_http_json(base_url, "/queue")
    if code != 200:
        raise JobError(f"ComfyUI not reachable at {base_url} ({err}).")
    for key in ("queue_running", "queue_pending"):
        for item in queue.get(key) or []:
            consider(item)
    code, history, _err = comfy_http_json(base_url, "/history?max_items=64")
    for entry in (history.values() if code == 200 and isinstance(history, dict) else []):
        consider(entry.get("prompt"))
    if not candidates:
        raise JobError("ComfyUI has no SLOPYDEV Direct3D job since it was started. Finished meshes stay in its output folder.")
    return max(candidates)[1]


def silhouette_overlap(mesh_mask: pathlib.Path, picture_mask: pathlib.Path) -> Optional[float]:
    """Intersection over union of the mesh outline and the picture outline (1.0 = identical)."""
    if Image is None or not mesh_mask.is_file() or not picture_mask.is_file():
        return None
    size = (256, 256)
    with Image.open(mesh_mask) as a, Image.open(picture_mask) as b:
        first = a.convert("L").resize(size).point(lambda v: 255 if v > 127 else 0)
        second = b.convert("L").resize(size).point(lambda v: 255 if v > 127 else 0)
    both = ImageChops.darker(first, second).histogram()[255]
    either = ImageChops.lighter(first, second).histogram()[255]
    return both / either if either else None


class FinishOptions(NamedTuple):
    enabled: bool = True
    target_faces: int = 25000
    texture_size: int = 2048
    mirror_back: bool = True


AIM_RUN_LIMIT_SEC = 300.0


def _score_angles(
    base_url: str, sculpt: ComfyFile, picture_ref: str, points: Sequence[d3daim.Point], sweep: d3daim.Sweep,
    work_dir: pathlib.Path, local_output_dir: str, job_id: str,
) -> List[float]:
    graph = d3daim.build_aim_graph(sculpt.annotated, picture_ref, points, sweep)
    _pid, entry = run_prompt(base_url, graph, 85, 86, "Finding the picture's angle", AIM_RUN_LIMIT_SEC, job_id=job_id)
    _models, images = list_outputs(entry)
    saved: Dict[str, List[pathlib.Path]] = {}
    for item in images:
        files = saved.setdefault(item.node, [])
        path = work_dir / f"{item.node}_{len(files)}.png"
        if not comfy_download(base_url, item, path, local_output_dir):
            raise JobError("a test view could not be downloaded")
        files.append(path)
    if not saved.get("aim_picture") or len(saved.get("aim_views", [])) != len(sweep.angles()):
        raise JobError("ComfyUI returned too few test views")
    return d3daim.score_views(saved["aim_picture"][0], saved["aim_views"])


def find_aim(
    base_url: str, sculpt: ComfyFile, picture_ref: str, points: Sequence[d3daim.Point], local_output_dir: str, job_id: str,
) -> d3daim.Aim:
    """The angle the front picture was drawn from. Straight from the front if it cannot be told."""
    def score(sweep: d3daim.Sweep) -> List[float]:
        with tempfile.TemporaryDirectory(prefix="slopydev_aim_") as folder:
            return _score_angles(base_url, sculpt, picture_ref, points, sweep, pathlib.Path(folder), local_output_dir, job_id)

    aim = d3daim.choose_aim(score(d3daim.COARSE))
    if (aim.yaw, aim.pitch) == (0.0, 0.0):
        return aim
    sweep = d3daim.fine_sweep(aim.yaw, aim.pitch)
    return d3daim.refine_aim(aim, sweep, score(sweep))


def aimed_cameras(
    base_url: str, sculpt: ComfyFile, sculpt_path: pathlib.Path, picture_ref: str, local_output_dir: str, job_id: str,
) -> Tuple[d3daim.Aim, Dict[str, Any], List[str]]:
    """(angle, extra build_finish_graph arguments, warnings). Never stops the texture pass, except on a cancel."""
    if Image is None:
        return d3daim.Aim(), {}, []
    try:
        points = d3daim.read_glb_points(sculpt_path)
        aim = find_aim(base_url, sculpt, picture_ref, points, local_output_dir, job_id)
    except (JobError, OSError, ValueError, KeyError, IndexError, struct.error) as exc:
        if isinstance(exc, JobError) and exc.cancelled:
            raise
        return d3daim.Aim(), {}, [f"The picture's angle could not be checked, so it was used as a straight front view: {exc}"]
    if (aim.yaw, aim.pitch) == (0.0, 0.0):
        return aim, {"is_round": d3daim.is_round(points)}, []
    return aim, {"front_camera": d3daim.framed_camera(points, aim.yaw, aim.pitch),
                 "back_camera": d3daim.framed_camera(points, aim.yaw + 180.0, -aim.pitch)}, []


def finish_mesh(
    base_url: str,
    source: ComfyFile,
    info: d3dgraph.GlbInfo,
    sculpt_graph: Dict[str, Any],
    options: FinishOptions,
    out_dir: pathlib.Path,
    asset_name: str,
    local_output_dir: str,
    job_id: str = "",
    sculpt: Optional[Tuple[ComfyFile, pathlib.Path]] = None,
) -> Dict[str, Any]:
    """Runs the FINISH graph. Returns result fields, or raises JobError."""
    views, boxes = reference_views(sculpt_graph)
    if not views:
        raise JobError("the reference picture of this job could not be found")
    aim, cameras, warnings = d3daim.Aim(), {}, []
    if sculpt is not None and list(views) == ["front"]:
        aim, cameras, warnings = aimed_cameras(base_url, *sculpt, views["front"], local_output_dir, job_id)
    target = options.target_faces if options.target_faces > 0 else d3dgraph.SAFE_IMPORT_FACES
    graph = d3dgraph.build_finish_graph(
        mesh_ref=source.annotated, info=info, views=views, sheet_boxes=boxes,
        target_faces=target, texture_size=options.texture_size, mirror_front_to_back=options.mirror_back,
        filename_prefix=f"{OUTPUT_PREFIX}{asset_name}", **cameras)
    _pid, entry = run_prompt(base_url, graph, 86, 93, "Baking textures", FINISH_RUN_LIMIT_SEC, job_id=job_id)
    models, images = list_outputs(entry)
    final = next((m for m in models if m.node == "save" and m.type == "output"), None)
    path = out_dir / f"{asset_name}.glb"
    if final is None or not comfy_download(base_url, final, path, local_output_dir):
        raise JobError("the textured mesh could not be downloaded")
    done = d3dgraph.read_glb_info(path)
    if not done.has_uvs or done.images < 2:
        raise JobError("the textured mesh came back without textures")

    pictures: Dict[str, pathlib.Path] = {}
    for item in images:
        dest = out_dir / f"{asset_name}_{item.node}{pathlib.Path(item.filename).suffix.lower()}"
        if comfy_download(base_url, item, dest, local_output_dir):
            pictures[item.node] = dest
    overlap = None
    if "check_mesh" in pictures and "check_picture" in pictures:
        overlap = silhouette_overlap(pictures["check_mesh"], pictures["check_picture"])
    if overlap is not None and overlap < MIN_ALIGNMENT:
        warnings.append(f"The front picture and the mesh outline match only {overlap:.0%}, so colours may sit in the wrong "
                        "place. Use a straight-on front view of the whole object.")
    return {
        "model_path": str(path), "triangles": done.triangles, "game_ready": True, "textured": True,
        "preview_path": str(pictures.get("preview", "")), "alignment": round(overlap, 3) if overlap is not None else None,
        "picture_yaw": aim.yaw, "picture_pitch": aim.pitch,
        "warnings": warnings,
    }


def collect_result(
    base_url: str,
    prompt_id: str,
    entry: Dict[str, Any],
    out_dir: pathlib.Path,
    asset_name: str,
    finish: FinishOptions,
    local_output_dir: str = "",
) -> Dict[str, Any]:
    """Downloads a finished sculpt and runs the finishing pass on it."""
    models, _images = list_outputs(entry)
    main, bake_source = choose_meshes(models)
    if main is None or bake_source is None:
        raise JobError("The ComfyUI workflow finished but saved no mesh (check its Save GLB node).", prompt_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = pathlib.Path(main.filename).suffix.lower() or ".glb"
    fallback = out_dir / f"{asset_name}_untextured{suffix}"
    emit_event({"event": "progress", "prompt_id": prompt_id, "status": "downloading", "progress": 85,
                "stage": f"Downloading {main.filename} from ComfyUI..."})
    if not comfy_download(base_url, main, fallback, local_output_dir):
        raise JobError(f"Could not download {main.filename} from ComfyUI.", prompt_id, resumable=True)

    result: Dict[str, Any] = {
        "event": "complete", "ok": True, "provider": "local_comfyui_direct3d", "prompt_id": prompt_id,
        "asset_name": asset_name, "model_path": str(fallback), "preview_path": "", "texture_dir": "",
        "triangles": 0, "game_ready": False, "textured": False, "warnings": [],
        "comfy_highpoly": bake_source.filename,
    }
    if suffix != ".glb":
        return {**result, "warnings": ["The workflow did not save a GLB, so the texture pass was skipped."]}
    try:
        info = d3dgraph.read_glb_info(fallback)
    except ValueError as exc:
        raise JobError(f"ComfyUI saved an unusable mesh: {exc}", prompt_id)
    result["triangles"] = info.triangles
    if not finish.enabled:
        return result
    try:
        extra = finish_mesh(base_url, bake_source, info, history_graph(entry), finish, out_dir, asset_name,
                            local_output_dir, prompt_id, (main, fallback))
        return {**result, **extra}
    except (JobError, OSError, ValueError) as exc:
        if isinstance(exc, JobError) and exc.cancelled:
            raise JobError(str(exc), prompt_id, resumable=True, cancelled=True)
        return {**result, "warnings": [f"The texture pass failed, so the plain mesh was used: {exc}"]}


def failure_event(exc: JobError) -> Dict[str, Any]:
    event = {"event": "complete", "ok": False, "prompt_id": exc.prompt_id, "error": str(exc)}
    if exc.resumable and exc.prompt_id:
        event["resumable"] = True
    if exc.cancelled:
        event["cancelled"] = True
    return event
