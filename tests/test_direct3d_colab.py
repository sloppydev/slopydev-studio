"""Running Direct3D on Google Colab, tested with a stand-in for Colab. Rents nothing and needs no sign-in."""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Dict, Iterator, List

import pytest

from test_direct3d_worker import comfy, picture  # noqa: F401  (fixtures)
import slopydev_direct3d_colab as d3dcolab
import slopydev_direct3d_jobs as d3djobs
import slopydev_comfyui_direct3d_worker as worker

ROOT = pathlib.Path(__file__).resolve().parents[1]

FAKE_HOST = """
import json, sys
s = json.loads(sys.stdin.readline())
say = lambda **f: print(json.dumps(f), flush=True)
mode, port, log = sys.argv[1:4]
open(log, "a").write("rented\\n")
if mode == "capacity": say(state="failed", kind="capacity", reason="Colab gave no G4 machine.")
elif mode == "signin": say(state="failed", kind="signin", reason="Colab refused the Google sign-in.")
elif mode == "slow": say(state="progress", percent=3, text="Loading models")
elif mode == "dies": sys.exit("boom")
else:
    say(state="progress", percent=2, text="Asking Colab for a G4 machine...")
    say(state="ready", port=int(port))
sys.stdin.read()
open(log, "a").write("stopped\\n")
say(state="stopped", ok=(mode != "stuck"))
"""


class FakeColab:
    def __init__(self, tmp_path: pathlib.Path, port: int) -> None:
        self.mode, self.port = "ok", port
        self.script, self.log_path = tmp_path / "fake_host.py", tmp_path / "colab.log"
        self.script.write_text(FAKE_HOST, encoding="utf-8")

    def command(self, _distro: str) -> List[str]:
        return [sys.executable, "-u", str(self.script), self.mode, str(self.port), str(self.log_path)]

    @property
    def log(self) -> List[str]:
        return self.log_path.read_text().split() if self.log_path.exists() else []


@pytest.fixture
def colab(monkeypatch: pytest.MonkeyPatch, comfy: Any, tmp_path: pathlib.Path) -> FakeColab:  # noqa: F811
    fake = FakeColab(tmp_path, int(comfy.url.rsplit(":", 1)[1]))
    monkeypatch.setattr(d3dcolab, "host_command", fake.command)
    return fake


def sculpt(capsys: Any, monkeypatch: Any, picture: pathlib.Path, out: pathlib.Path, *extra: str) -> Dict[str, Any]:  # noqa: F811
    monkeypatch.setattr(sys, "argv", ["worker", "single-view", "--image", str(picture), "--asset-name", "Egg", "--out-dir", str(out), *extra])
    worker.main()
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    return {**lines[-1], "_events": lines[:-1]}


# ---------------------------------------------------------------------------
# Where a job runs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("run_on, checkbox, expected", [
    ("", False, False), ("", True, True), ("local", True, False), ("colab", False, True), ("", "true", True), ("", "false", False)])
def test_job_choice_wins_over_the_pipeline_checkbox(run_on, checkbox, expected):
    assert d3dcolab.wants_colab(run_on, {"colab_in_pipeline": checkbox}) is expected


def test_colab_is_off_until_the_user_switches_it_on(comfy, colab, capsys, monkeypatch, picture, tmp_path):  # noqa: F811
    result = sculpt(capsys, monkeypatch, picture, tmp_path / "out", "--url", comfy.url)
    assert result["ok"] and result["ran_on"] == "local" and colab.log == []


def test_checkbox_sends_the_job_to_colab_and_switches_the_machine_off(comfy, colab, capsys, monkeypatch, picture, tmp_path):  # noqa: F811
    worker.save_config({"colab_in_pipeline": True, "comfyui_url": "http://127.0.0.1:9"})  # this PC is unreachable
    result = sculpt(capsys, monkeypatch, picture, tmp_path / "out")
    assert result["ok"] and result["textured"] and result["ran_on"] == "colab"
    assert pathlib.Path(result["model_path"]).is_file()
    assert colab.log == ["rented", "stopped"]


@pytest.mark.parametrize("mode, words", [("capacity", "no G4 machine"), ("signin", "tick the Colab box"), ("dies", "ended early")])
def test_without_a_machine_the_job_runs_on_this_pc(comfy, colab, capsys, monkeypatch, picture, tmp_path, mode, words):  # noqa: F811
    colab.mode = mode
    result = sculpt(capsys, monkeypatch, picture, tmp_path / "out", "--run-on", "colab", "--url", comfy.url)
    assert result["ok"] and result["ran_on"] == "local"
    assert any(words in w for w in result["warnings"])


def test_without_fallback_the_reason_is_reported(comfy, colab, capsys, monkeypatch, picture, tmp_path):  # noqa: F811
    worker.save_config({"colab_fallback_local": False})
    colab.mode = "capacity"
    result = sculpt(capsys, monkeypatch, picture, tmp_path / "out", "--run-on", "colab", "--url", comfy.url)
    assert not result["ok"] and "no G4 machine" in result["error"] and comfy.submitted == []


def test_failed_sculpt_switches_the_machine_off_and_is_not_resumable(comfy, colab, capsys, monkeypatch, picture, tmp_path):  # noqa: F811
    comfy.node_errors = {"1": {"errors": [{"message": "bad", "details": ""}]}}
    result = sculpt(capsys, monkeypatch, picture, tmp_path / "out", "--run-on", "colab")
    assert not result["ok"] and not result.get("resumable") and colab.log == ["rented", "stopped"]


def test_unconfirmed_stop_is_a_warning(comfy, colab, capsys, monkeypatch, picture, tmp_path):  # noqa: F811
    colab.mode = "stuck"
    result = sculpt(capsys, monkeypatch, picture, tmp_path / "out", "--run-on", "colab")
    assert result["ok"] and any("could not confirm" in w for w in result["warnings"])


def test_cancel_during_setup_switches_the_machine_off(colab, tmp_path):
    colab.mode = "slow"
    cancel, seen = tmp_path / "cancel", []
    threading.Timer(0.5, cancel.touch).start()
    with pytest.raises(d3dcolab.ColabUnavailable):
        with d3dcolab.rented_machine({}, [], str(cancel), seen.append):
            pass
    assert seen == [""] and colab.log == ["rented", "stopped"]


def test_multi_view_also_loads_its_own_model():
    names = lambda *a: {m.name for m in d3dcolab.models_for(*a)}  # noqa: E731
    assert "pixal3d_multiview_int8_convrot.safetensors" in names("multi-view", "")
    assert "pixal3d_multiview_int8_convrot.safetensors" not in names("single-view", "trellis2")


def test_colab_gets_every_model_the_workflows_need():
    known = {m.name for m in d3dcolab.models_for("multi-view", "")}
    for path in (ROOT / "Plugins/InfHeartUnreal/Content/Bridge/workflows").glob("*.json"):
        for node in json.loads(path.read_text(encoding="utf-8-sig")).values():
            for value in node["inputs"].values():
                if isinstance(value, str) and value.endswith(".safetensors"):
                    assert value in known


# ---------------------------------------------------------------------------
# The Linux side, through the real Windows -> WSL path
# ---------------------------------------------------------------------------

def _has_wsl() -> bool:
    if not shutil.which("wsl.exe"):
        return False
    try:
        return subprocess.run(["wsl.exe", "-d", "Ubuntu", "--exec", "true"], timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


needs_wsl = pytest.mark.skipif(not _has_wsl(), reason="needs Ubuntu in WSL")

FAKE_COLAB = r"""#!/usr/bin/env python3
import json, os, sys, pathlib, time
home = pathlib.Path(os.environ["HOME"]); mode = (home / "mode").read_text().strip(); args = sys.argv[1:]
config = pathlib.Path(args[args.index("--config") + 1]); args = args[2:]
alive = home / "alive"; open(home / "log", "a").write(" ".join(args[:1]) + "\n")
if mode == "signin": sys.exit("[colab] failed to issue request: Unauthorized")
if args[0] == "sessions":
    print("[?] users-own-notebook | Hardware: G4 | Shape: STANDARD | Variant: GPU")
    if alive.exists(): print(f"[{alive.read_text()}] gpu-g4-1 | Hardware: G4 | Shape: STANDARD | Variant: GPU")
elif args[0] == "new":
    if mode == "busy": sys.exit("[colab] Allocation refused (precondition failed). This can mean too many active sessions.")
    if mode == "capacity": sys.exit("[colab] Backend returned HTTP 503 while allocating G4. If this is a first-time account, open Colab.")
    alive.write_text(args[2]); config.write_text(json.dumps({args[2]: {"endpoint": "gpu-g4-1"}}))
    if mode == "hangs": time.sleep(600)
elif args[0] == "stop":
    assert args[2] == alive.read_text()
    if mode != "stuck": alive.unlink()
"""
FAKE_SSH = r"""#!/usr/bin/env python3
import http.server, os, pathlib, sys
home = pathlib.Path(os.environ["HOME"]); args = sys.argv[1:]
if "-L" in args:
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self): self.send_response(200); self.end_headers(); self.wfile.write(b"{}")
        def log_message(self, *a): pass
    http.server.HTTPServer(("127.0.0.1", int(args[args.index("-L") + 1].split(":")[1])), H).serve_forever()
elif "cat > setup.sh" in args[-1]: (home / "setup.sh").write_text(sys.stdin.read())
else:
    mode = (home / "mode").read_text().strip()
    print("[colab] --force: killing stale SSH sessions...")
    print("status:" + ("FAIL A model file could not be downloaded." if mode == "badsetup" else "DONE"))
"""


class LinuxSide:
    """A Linux home folder whose colab and ssh commands are the stand-ins above."""

    def __init__(self) -> None:
        self.home = self.sh("mktemp -d /tmp/slopydev-test-XXXXXX").strip()
        self.write("bin/colab", FAKE_COLAB)
        self.write("bin/ssh", FAKE_SSH)
        self.write(".profile", 'export PATH="$HOME/bin:/usr/bin:/bin"\n')
        self.sh(f"chmod +x {self.home}/bin/*")

    @staticmethod
    def sh(line: str, stdin: str = "") -> str:
        done = subprocess.run(["wsl.exe", "-d", "Ubuntu", "--exec", "bash", "-c", line], input=stdin.encode(), stdout=subprocess.PIPE, timeout=60)
        return done.stdout.decode()

    def write(self, name: str, text: str) -> None:
        self.sh(f"mkdir -p $(dirname {self.home}/{name}) && cat > {self.home}/{name}", text)

    def command(self, distro: str) -> List[str]:
        real = REAL_HOST_COMMAND(distro)
        at = real.index("--exec") + 1
        return [*real[:at], "env", f"HOME={self.home}", *real[at:]]

    def has(self, name: str) -> bool:
        return self.sh(f"test -e {self.home}/{name} && echo yes").strip() == "yes"

    def wait_gone(self, name: str, limit: float = 30) -> bool:
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if not self.has(name):
                return True
            time.sleep(0.5)
        return False

    def processes(self) -> str:
        return self.sh(f"grep -lz 'HOME={self.home}' /proc/[0-9]*/environ 2>/dev/null").strip()


REAL_HOST_COMMAND = d3dcolab.host_command


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> Iterator[LinuxSide]:
    side = LinuxSide()
    monkeypatch.setattr(d3dcolab, "host_command", side.command)
    yield side
    side.sh(f"rm -rf {side.home}")


@needs_wsl
@pytest.mark.parametrize("mode, problem", [("ok", ""), ("stuck", "could not confirm")])
def test_linux_side_rents_forwards_and_switches_off(linux, mode, problem):
    linux.write("mode", mode)
    with d3dcolab.rented_machine({}, d3dcolab.models_for("single-view", ""), "", lambda _p: None) as machine:
        assert d3djobs.comfy_http_json(machine.url, "/system_stats")[0] == 200
        assert linux.has("alive")
    assert (problem in machine.stop_problem) if problem else machine.stop_problem == ""
    assert linux.has("alive") is (mode == "stuck")
    assert linux.processes() == ""
    script = linux.sh(f"cat {linux.home}/setup.sh; bash -n {linux.home}/setup.sh && echo SYNTAX-OK")
    assert "SYNTAX-OK" in script and d3dcolab.COMFYUI_COMMIT in script and "\r" not in script


@needs_wsl
@pytest.mark.parametrize("mode, words", [("signin", "sign-in"), ("capacity", "no G4 machine free"), ("busy", "no further graphics machine"), ("badsetup", "model file")])
def test_linux_side_explains_failures_and_leaves_nothing_on(linux, mode, words):
    linux.write("mode", mode)
    with pytest.raises(d3dcolab.ColabUnavailable, match=words):
        with d3dcolab.rented_machine({}, [], "", lambda _p: None):
            pass
    assert not linux.has("alive")


@needs_wsl
def test_cancel_while_colab_is_still_answering(linux, tmp_path):
    linux.write("mode", "hangs")
    cancel, seen = tmp_path / "cancel", []
    threading.Timer(6, cancel.touch).start()
    with pytest.raises(d3dcolab.ColabUnavailable):
        with d3dcolab.rented_machine({}, [], str(cancel), seen.append):
            pass
    assert seen == [""] and not linux.has("alive")


@needs_wsl
@pytest.mark.parametrize("victim", ["worker", "wsl"])
def test_machine_is_switched_off_when_the_worker_is_killed(linux, victim):
    linux.write("mode", "ok")
    command = linux.command("Ubuntu")
    code = ("import sys,time;sys.path.insert(0,sys.argv[1]);import json,slopydev_direct3d_colab as c;"
            "c.host_command=lambda d:json.loads(sys.argv[2]);m=c.RentedMachine({},[]);m.wait_until_ready();"
            "print('READY',m._process.pid,flush=True);time.sleep(600)")
    child = subprocess.Popen([sys.executable, "-c", code, str(worker.d3djobs.__file__).rsplit("slopydev_", 1)[0], json.dumps(command)], stdout=subprocess.PIPE)
    try:
        line = b""
        while not line.startswith(b"READY"):
            line = child.stdout.readline()
            assert line, "the worker ended early"
        assert linux.has("alive")
        if victim == "worker":
            child.kill()
        else:
            subprocess.run(["taskkill", "/F", "/PID", line.split()[1].decode()], stdout=subprocess.DEVNULL)
        assert linux.wait_gone("alive")
    finally:
        child.kill()


@needs_wsl
def test_lonely_watch_does_not_hold_up_the_setup(linux):
    """The setup waits for its background jobs, so the watcher must not be one of them."""
    script = "cd \"$1\"\n" + d3dcolab.build_lonely_watch(9999) + "\n[ -z \"$(jobs -rp)\" ] && echo NOTHING-TO-WAIT-FOR\nsleep 1; for p in $(pgrep -f lonely.sh); do [ \"$(readlink /proc/$p/cwd)\" = \"$PWD\" ] && kill $p; done\n"
    linux.write("try.sh", script)
    answer = linux.sh(f"bash {linux.home}/try.sh {linux.home}; test -e {linux.home}/alive && echo ALIVE; cat {linux.home}/lonely.log")
    assert answer.split() == ["NOTHING-TO-WAIT-FOR", "ALIVE"]
