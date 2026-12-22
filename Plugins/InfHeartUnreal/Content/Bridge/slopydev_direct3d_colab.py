"""
Runs a Direct3D job on a rented Google Colab machine (G4 = RTX PRO 6000 Blackwell, 96 GB) instead of this PC.

The machine gets the same ComfyUI version and the same model files as this PC, and its port is forwarded here.
So the rest of the worker talks to it like to a local ComfyUI: only the address is different. The Colab side is in
slopydev_colab_host.py, which runs inside WSL and always switches the machine off again.

It uses the user's own Colab compute units, so it only runs when the user has switched it on.
"""

from __future__ import annotations

import contextlib
import json
import pathlib
import queue
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional

from slopydev_direct3d_jobs import JobError, emit_event

DEFAULT_GPU = "G4"
DEFAULT_WSL_DISTRO = "Ubuntu"
SESSION_PREFIX = "slopydev-"
READY_LIMIT_SEC = 2700
STOP_LIMIT_SEC = 240
STATUS_LIMIT_SEC = 40
CANCEL_POLL_SEC = 1.0
LONELY_LIMIT_SEC = 600
RUN_ON_CHOICES = ("", "local", "colab")

COMFYUI_REPO = "https://github.com/Comfy-Org/ComfyUI"
COMFYUI_TAG = "v0.49.0"
COMFYUI_COMMIT = "81ede5430d11d1b4020e8bf0d84fbf990896696e"

SIGN_IN_HELP = "Use 'Sign in to Colab' in the 3D Studio, and tick the Colab box on Google's permissions page."
_HOST_STARTER = "import sys,json;s=json.loads(sys.stdin.buffer.raw.readline());exec(compile(s.pop('source'),'colab_host','exec'),{'SETTINGS':s})"


class ModelFile(NamedTuple):
    folder: str
    repo: str
    name: str
    size: int

    @property
    def url(self) -> str:
        return f"https://huggingface.co/Comfy-Org/{self.repo}/resolve/main/{self.folder}/{self.name}"


BASE_MODELS = (
    ModelFile("diffusion_models", "TRELLIS.2", "trellis_2_int8_convrot.safetensors", 5253048192),
    ModelFile("diffusion_models", "Direct3D-v3", "direct3d_v3_1.1_512_bf16.safetensors", 3041896250),
    ModelFile("diffusion_models", "Direct3D-v3", "direct3d_v3_1.1_1024_bf16.safetensors", 3041896250),
    ModelFile("diffusion_models", "Direct3D-v3", "direct3d_v3_1.1_1536_bf16.safetensors", 3041896250),
    ModelFile("clip_vision", "Direct3D-v3", "dino_v3_vit_h_bf16.safetensors", 1681247696),
    ModelFile("clip_vision", "Pixal3D", "dino_v3_L_naf_fp32.safetensors", 1215214176),
    ModelFile("vae", "Pixal3D", "trellis_2_shape_vae_bf16.safetensors", 1095844024),
    ModelFile("background_removal", "BiRefNet", "birefnet.safetensors", 444473596),
)
MULTI_VIEW_MODELS = (
    ModelFile("diffusion_models", "Pixal3D", "pixal3d_multiview_int8_convrot.safetensors", 5584555824),
)


class ColabUnavailable(Exception):
    """No Colab machine could be used. Nothing was sculpted yet, so the job can still run on this PC."""


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def is_on(value: Any) -> bool:
    return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")


def wants_colab(run_on: str, cfg: Dict[str, Any]) -> bool:
    """The choice made for this job wins. Without one, the user's pipeline checkbox decides."""
    choice = (run_on or "").strip().lower()
    if choice not in RUN_ON_CHOICES:
        raise JobError(f"Unknown place to run '{run_on}'. Use local or colab, or leave it empty.")
    return choice == "colab" if choice else is_on(cfg.get("colab_in_pipeline"))


def models_for(command: str, base_generator: str) -> List[ModelFile]:
    needs_multi_view = command == "multi-view" or "pixal" in (base_generator or "").lower()
    return [*BASE_MODELS, *(MULTI_VIEW_MODELS if needs_multi_view else ())]


# ---------------------------------------------------------------------------
# Setup script for the rented machine
# ---------------------------------------------------------------------------

def build_lonely_watch(limit_sec: int) -> str:
    """Bash that switches the machine off when this PC gave no sign of life for a while, e.g. after a power cut."""
    return f"""cat > lonely.sh <<'WATCH'
while sleep 10; do
  quiet=$(( $(date +%s) - $(stat -c %Y alive) ))
  [ "$quiet" -lt {limit_sec} ] && continue
  address=$(cat /proc/[0-9]*/environ 2>/dev/null | tr '\\0' '\\n' | grep -m1 '^TBE_RUNTIME_ADDR=' | cut -d= -f2-)
  curl -s -m 20 -X POST "http://$address/unassign"
done
WATCH
touch alive
(setsid nohup bash lonely.sh > lonely.log 2>&1 < /dev/null &)"""


def build_setup_script(models: List[ModelFile]) -> str:
    """Bash for the Colab machine. Its last status line is DONE, FAIL <why>, or what it is doing."""
    total = sum(m.size for m in models)
    downloads = "\n".join(
        f"fetch {shlex.quote(m.folder)} {shlex.quote(m.name)} {m.size} {shlex.quote(m.url)} & jobs_list+=($!)" for m in models)
    return f"""#!/bin/bash
cd /content/slopydev
say() {{ echo "$1" >> status; }}
fail() {{ say "FAIL $1"; exit 1; }}
fetch() {{
  local file="ComfyUI/models/$1/$2"
  mkdir -p "ComfyUI/models/$1"
  for try in 1 2 3 4 5; do
    curl -sfL --retry 3 -C - -o "$file" "$4"
    [ "$(stat -c %s "$file" 2>/dev/null)" = "$3" ] && return 0
    sleep 2
  done
  return 1
}}
{build_lonely_watch(LONELY_LIMIT_SEC)}
say "Checking the graphics card..."
nvidia-smi --query-gpu=name,memory.total --format=csv,noheader || fail "The machine has no graphics card."
say "Installing ComfyUI {COMFYUI_TAG}..."
rm -rf ComfyUI
git clone -q --depth 1 --branch {COMFYUI_TAG} {COMFYUI_REPO} ComfyUI || fail "ComfyUI could not be downloaded."
[ "$(git -C ComfyUI rev-parse HEAD)" = "{COMFYUI_COMMIT}" ] || fail "ComfyUI {COMFYUI_TAG} is not the expected version."
python3 -m pip install -q -r ComfyUI/requirements.txt websocket-client & pip_job=$!
jobs_list=()
{downloads}
while [ -n "$(jobs -rp)" ]; do
  have=$(du -sb ComfyUI/models | cut -f1)
  say "Loading models onto the Colab machine ($((have / 1000000000)) of {total // 1000000000} GB)..."
  sleep 5
done
wait $pip_job || fail "ComfyUI's Python packages could not be installed."
for job in "${{jobs_list[@]}}"; do wait $job || fail "A model file could not be downloaded."; done
say "Starting ComfyUI on the Colab machine..."
cd ComfyUI
setsid nohup python3 main.py --listen 127.0.0.1 --port 8188 --disable-auto-launch > ../comfyui.log 2>&1 < /dev/null &
cd ..
for try in $(seq 1 90); do
  curl -sf http://127.0.0.1:8188/system_stats > /dev/null && {{ say DONE; exit 0; }}
  sleep 2
done
tail -n 5 comfyui.log
fail "ComfyUI did not start."
"""


# ---------------------------------------------------------------------------
# The rented machine
# ---------------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def host_command(distro: str) -> List[str]:
    return ["wsl.exe", "-d", distro, "--exec", "python3", "-u", "-c", _HOST_STARTER]


def _hidden_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


class RentedMachine:
    """Talks to slopydev_colab_host.py. Closing its stdin is what switches the machine off."""

    def __init__(self, cfg: Dict[str, Any], models: List[ModelFile]) -> None:
        self.session = SESSION_PREFIX + uuid.uuid4().hex[:8]
        self.url = ""
        self.rented_at = time.monotonic()
        self.stop_problem = ""
        self._events: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
        self._close_lock = threading.Lock()
        self._closed = False
        self._over = threading.Event()  # the helper reported "stopped", or ended
        self._is_off = False
        self._asked_colab = False
        settings = {
            "source": (pathlib.Path(__file__).resolve().parent / "slopydev_colab_host.py").read_text(encoding="utf-8"),
            "session": self.session, "port": _free_port(), "gpu": str(cfg.get("colab_gpu") or DEFAULT_GPU),
            "setup_script": build_setup_script(models)}
        try:
            self._process = subprocess.Popen(
                host_command(str(cfg.get("colab_wsl_distro") or DEFAULT_WSL_DISTRO)), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=_hidden_window())
            self._process.stdin.write(json.dumps(settings).encode("utf-8") + b"\n")
            self._process.stdin.flush()
        except OSError as exc:
            raise ColabUnavailable(f"Ubuntu (WSL) could not be started: {exc}") from exc
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for raw in self._process.stdout:
            line = raw.decode("utf-8", errors="replace").replace("\x00", "").strip()
            try:
                event = json.loads(line)
            except ValueError:
                event = None
            if not isinstance(event, dict):
                event = {"state": "noise", "text": line}
            self._asked_colab = self._asked_colab or event.get("state") == "progress"
            if event.get("state") == "stopped":
                self._is_off = bool(event.get("ok"))
                self._over.set()
            self._events.put(event)
        self._over.set()
        self._events.put(None)

    def wait_until_ready(self) -> str:
        give_up_at = time.monotonic() + READY_LIMIT_SEC
        noise = ""
        while True:
            try:
                event = self._events.get(timeout=max(0.1, give_up_at - time.monotonic()))
            except queue.Empty:
                raise ColabUnavailable(f"The Colab machine was not ready after {READY_LIMIT_SEC // 60} minutes.") from None
            if event is None:
                raise ColabUnavailable(f"The Colab helper in Ubuntu ended early. {noise}".strip())
            state = event.get("state")
            if state == "progress":
                emit_event({"event": "progress", "status": "preparing", "progress": int(event.get("percent") or 2),
                            "stage": f"Colab: {event.get('text')}"})
            elif state == "ready":
                self.url = f"http://127.0.0.1:{event['port']}"
                return self.url
            elif state == "failed":
                reason = str(event.get("reason") or "unknown problem")
                raise ColabUnavailable(f"{reason} {SIGN_IN_HELP}" if event.get("kind") == "signin" else reason)
            elif state == "noise":
                noise = str(event.get("text") or noise)[:300]

    def close(self) -> str:
        """Switches the machine off and waits for proof. Returns a warning, or "" when it is really off."""
        with self._close_lock:
            if self._closed:
                return self.stop_problem
            self._closed = True
            with contextlib.suppress(OSError):
                self._process.stdin.close()
            self._over.wait(STOP_LIMIT_SEC)
            if self._asked_colab and not self._is_off:
                self.stop_problem = (
                    f"SLOPYDEV could not confirm that the Colab machine '{self.session}' was switched off. It uses compute units "
                    "while it is on: open colab.research.google.com, choose Runtime > Manage sessions and end it.")
            return self.stop_problem

    @property
    def minutes(self) -> float:
        return round((time.monotonic() - self.rented_at) / 60, 1)


def _watch_for_cancel(cancel_file: str, machine: RentedMachine, done: threading.Event, on_cancelled: Callable[[str], None]) -> None:
    path = pathlib.Path(cancel_file)
    while not done.wait(CANCEL_POLL_SEC):
        if path.exists():
            on_cancelled(machine.close())
            return


@contextlib.contextmanager
def rented_machine(
    cfg: Dict[str, Any], models: List[ModelFile], cancel_file: str, on_cancelled: Callable[[str], None],
) -> Iterator[RentedMachine]:
    """A ready ComfyUI on Colab, switched off afterwards. Raises ColabUnavailable if there is none."""
    machine = RentedMachine(cfg, models)
    done = threading.Event()
    if cancel_file:
        threading.Thread(target=_watch_for_cancel, args=(cancel_file, machine, done, on_cancelled), daemon=True).start()
    try:
        try:
            machine.wait_until_ready()
        except ColabUnavailable as exc:
            raise ColabUnavailable(f"{exc} {machine.close()}".strip()) from exc
        yield machine
    finally:
        machine.close()
        done.set()


# ---------------------------------------------------------------------------
# Is Colab usable?
# ---------------------------------------------------------------------------

def colab_status(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Asks Colab for the unit balance. Costs nothing and starts no machine."""
    distro = str(cfg.get("colab_wsl_distro") or DEFAULT_WSL_DISTRO)
    try:
        done = subprocess.run(
            ["wsl.exe", "-d", distro, "--exec", "bash", "-lc", "command -v colab >/dev/null || exit 127; colab usage"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=STATUS_LIMIT_SEC, creationflags=_hidden_window())
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ready": False, "detail": f"Ubuntu (WSL) did not answer: {type(exc).__name__}"}
    text = re.sub(r"\s+", " ", done.stdout.decode("utf-8", errors="replace").replace("\x00", "").replace("[colab]", "")).strip()
    if done.returncode == 127:
        return {"ready": False, "detail": "Google's Colab tool is not installed in Ubuntu (uv tool install google-colab-cli)."}
    if done.returncode != 0 or re.search(r"unauthorized|failed to|authorization code|warning", text, re.I):
        return {"ready": False, "needsSignIn": True, "detail": f"Not signed in to Colab. {SIGN_IN_HELP}"}
    return {"ready": True, "detail": text[:200]}


def describe_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return {"inPipeline": is_on(cfg.get("colab_in_pipeline")), "fallbackToPc": is_on(cfg.get("colab_fallback_local", True)),
            "gpu": str(cfg.get("colab_gpu") or DEFAULT_GPU), "ready": None, "detail": ""}


# ---------------------------------------------------------------------------
# Running a job on the chosen machine
# ---------------------------------------------------------------------------

def run_where_asked(
    command: Callable[[Any], Dict[str, Any]], args: Any, cfg: Dict[str, Any], on_cancelled: Callable[[str], None],
) -> Dict[str, Any]:
    """Runs a sculpt command on Colab or on this PC. `command` gets the address to use in args.url."""
    if not wants_colab(args.run_on, cfg):
        return {**command(args), "ran_on": "local"}

    models = models_for(args.cmd, getattr(args, "base_generator", "") or str(cfg.get("default_base_generator") or ""))
    machine: Optional[RentedMachine] = None
    try:
        with rented_machine(cfg, models, args.cancel_file, on_cancelled) as machine:
            result = command(type(args)(**{**vars(args), "url": machine.url}))
    except ColabUnavailable as exc:
        if not is_on(cfg.get("colab_fallback_local", True)):
            raise JobError(f"Colab could not be used: {exc}") from exc
        note = f"Colab could not be used, so this ran on your PC. {exc}"
        emit_event({"event": "progress", "status": "preparing", "progress": 4, "stage": note})
        result = command(args)
        return {**result, "ran_on": "local", "warnings": [note, *result.get("warnings", [])]}
    except JobError as exc:
        # The machine and everything on it are gone, so there is nothing left to resume.
        problem = machine.stop_problem if machine else ""
        raise JobError(f"{exc} (This ran on Colab, and that machine is switched off, so the job cannot be resumed.) {problem}".strip(),
                       exc.prompt_id, resumable=False, cancelled=exc.cancelled) from exc
    warnings = [*result.get("warnings", []), *([machine.stop_problem] if machine.stop_problem else [])]
    return {**result, "warnings": warnings, "ran_on": "colab", "colab_minutes": machine.minutes}


if __name__ == "__main__":
    sys.exit("This is a library. Run slopydev_comfyui_direct3d_worker.py instead.")
