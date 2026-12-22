"""
Runs inside WSL (Linux), started by slopydev_direct3d_colab.py. Google's Colab command line tool only
supports Linux and macOS, so this small host does the Colab side for one Direct3D job:

  rent a machine -> set up ComfyUI on it -> forward its port to this PC -> wait -> switch the machine off

The first line on stdin is a JSON object with the settings. After that, stdin only stays open: when it closes,
because the job ended, was cancelled, or the worker or Unreal died, the machine is switched off. A rented
machine costs compute units for as long as it is on, so every way out of this file goes through shut_down().
If this PC loses power or its connection, nothing here can run. For that, the machine gets a sign of life all the
time and ends itself when there was none for a while (see build_setup_script in slopydev_direct3d_colab.py).

Reports one JSON object per line: {"state": "progress" | "ready" | "failed" | "stopped", ...}
"""

import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request

HOME = pathlib.Path.home()
STATE_DIR = HOME / ".config" / "slopydev-colab"
KEY_PATH = STATE_DIR / "id_ed25519"
SESSIONS_PATH = STATE_DIR / "sessions.json"
REMOTE_DIR = "/content/slopydev"
REMOTE_PORT = 8188
NEW_MACHINE_LIMIT_SEC = 420
SETUP_LIMIT_SEC = 1800
STOP_TRIES = 3
SIGN_OF_LIFE_SEC = 5
SETUP_END_MARK = "# end of setup"
SIGN_IN_SIGNS = ("unauthorized", "authorization code", "authorize colab-cli", "invalid_grant", "401")

_print_lock = threading.Lock()


def report(state, **fields):
    with _print_lock:
        try:
            print(json.dumps({"state": state, **fields}), flush=True)
        except OSError:
            pass  # the worker is gone; what matters now is switching the machine off


def last_words(text, limit=300):
    """The readable end of a tool's output, without its drawn boxes."""
    lines = [line.strip(" │╭╰─╮╯") for line in (text or "").splitlines()]
    return " ".join(line for line in lines if line)[-limit:]


def listed_machines(output):
    """(name, id, line) of each machine in the answer of "colab sessions"."""
    found = re.findall(r"^\s*\[([^\]]+)\] (\S+) \| (.*)$", output or "", re.M)
    return [(name, endpoint, line) for name, endpoint, line in found]


def saved_endpoint(name):
    try:
        saved = json.loads(SESSIONS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    entries = saved.get("sessions", saved) if isinstance(saved, dict) else {}
    entry = entries.get(name) if isinstance(entries, dict) else None
    return str(entry.get("endpoint") or "") if isinstance(entry, dict) else ""


class HostError(Exception):
    def __init__(self, kind, reason):
        super().__init__(reason)
        self.kind = kind


class Machine:
    def __init__(self, settings):
        self.settings = settings
        self.name = settings["session"]
        self.port = int(settings["port"])
        self.closing = threading.Event()
        self.maybe_rented = False
        self.endpoint = ""  # Colab's own id of the machine
        self.endpoints_before = set()
        self._children = set()
        self._children_lock = threading.Lock()

    # -- processes ---------------------------------------------------------

    def start(self, argv, **options):
        """A login shell is used because the tool, and the key store it signs in with, are set up there."""
        with self._children_lock:
            if self.closing.is_set():
                raise HostError("closing", "The job ended.")
            child = subprocess.Popen(["bash", "-lc", 'exec "$@"', "_", *argv], start_new_session=True, **options)
            self._children.add(child)
        return child

    def run(self, argv, limit, stdin_text=""):
        child = self.start(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            output, _none = child.communicate(stdin_text, timeout=limit)
            return child.returncode, output or ""
        except subprocess.TimeoutExpired:
            self.kill(child)
            return -1, f"No answer after {limit} seconds."
        finally:
            with self._children_lock:
                self._children.discard(child)

    @staticmethod
    def kill(child):
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except OSError:
            pass
        child.wait()

    def colab(self, *args):
        return ["colab", "--config", str(SESSIONS_PATH), *args]

    def ssh(self, *args, replace=False):
        """Colab allows one connection per machine. replace=True ends one of ours that broke but still counts as open."""
        force = ["--force"] if replace else []
        bridge = " ".join(self.colab("ssh", "--proxy-mode", *force, "-s", self.name, "--identity", str(KEY_PATH)))
        return ["ssh", "-T", "-i", str(KEY_PATH), "-o", f"ProxyCommand={bridge}", "-o", "IdentitiesOnly=yes",
                "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
                "-o", "ConnectTimeout=60", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4", *args]

    # -- steps -------------------------------------------------------------

    def prepare(self):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        STATE_DIR.chmod(0o700)
        code, _output = self.run(["which", "colab"], 30)
        if code != 0:
            raise HostError("tool", "Google's Colab tool is not installed in Ubuntu. Install it there with: uv tool install google-colab-cli")
        if not KEY_PATH.is_file():
            code, output = self.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "slopydev-colab", "-f", str(KEY_PATH)], 30)
            if code != 0:
                raise HostError("tool", f"Could not make a connection key: {last_words(output)}")

    def rent(self):
        gpu = self.settings["gpu"]
        report("progress", percent=2, text=f"Asking Colab for a {gpu} machine...")
        code, output = self.run(self.colab("sessions"), 60)
        if code != 0:
            raise self.refusal(output)
        self.endpoints_before = {endpoint for _name, endpoint, _line in listed_machines(output)}
        self.maybe_rented = True  # from here on it may exist, even if the answer never arrives
        code, output = self.run(self.colab("new", "-s", self.name, "--gpu", gpu), NEW_MACHINE_LIMIT_SEC)
        if code != 0:
            raise self.refusal(output)
        self.endpoint = saved_endpoint(self.name)
        report("progress", percent=2, text="Got a machine. Connecting to it...")

    def refusal(self, output):
        if any(sign in output.lower() for sign in SIGN_IN_SIGNS):
            return HostError("signin", "Colab refused the Google sign-in.")
        if "precondition failed" in output:
            return HostError("capacity", "Colab allows no further graphics machine on this account right now. Usually another one is "
                             "still running: wait until that job is done, or look at Runtime > Manage sessions on colab.research.google.com.")
        if re.search(r"HTTP 50[234]", output):
            return HostError("capacity", f"Colab has no {self.settings['gpu']} machine free for you right now. Try again later. "
                             "If you have never used Colab, open colab.research.google.com once and accept its terms.")
        return HostError("capacity", f"Colab gave no {self.settings['gpu']} machine: {last_words(output)}")

    def set_up(self):
        """The setup runs on its own on the machine, so a dropped connection only means looking again."""
        # The end mark proves the whole script arrived; the folder makes sure it is only started once.
        launch = (f"mkdir -p {REMOTE_DIR} && cd {REMOTE_DIR} && cat > setup.sh && tail -n 1 setup.sh | grep -qx '{SETUP_END_MARK}' && "
                  "touch status && if mkdir started 2>/dev/null; then (setsid nohup bash setup.sh > setup.log 2>&1 < /dev/null &) ; fi")
        script = f"{self.settings['setup_script'].rstrip()}\n{SETUP_END_MARK}\n"
        for attempt in range(1, 6):
            code, output = self.run(self.ssh("root@colab-runtime", launch, replace=attempt > 1), 120, script)
            if code == 0:
                break
            if attempt == 5:
                raise HostError("setup", f"Could not connect to the Colab machine: {last_words(output)}")
            self.closing.wait(5)

        give_up_at = time.monotonic() + SETUP_LIMIT_SEC
        last_text, code = "", 0
        look = f"touch {REMOTE_DIR}/alive; echo \"status:$(tail -n 1 {REMOTE_DIR}/status)\"; tail -n 6 {REMOTE_DIR}/setup.log"
        while time.monotonic() < give_up_at:
            code, output = self.run(self.ssh("root@colab-runtime", look, replace=code != 0), 60)
            found = re.search(r"^status:(.*)$", output, re.M) if code == 0 else None
            line = found.group(1).strip() if found else ""
            if line == "DONE":
                return
            if line.startswith("FAIL"):
                raise HostError("setup", f"Setting up the Colab machine failed: {line[4:].strip()} {last_words(output)}")
            if line and line != last_text:
                last_text = line
                report("progress", percent=3, text=line)
            self.closing.wait(4)
        raise HostError("setup", f"The Colab machine was not ready after {SETUP_LIMIT_SEC // 60} minutes.")

    def forward(self):
        """Keeps the port open and the signs of life going for the whole job, and reconnects after a drop."""
        listen = f"while read -r _; do touch {REMOTE_DIR}/alive; done"
        def keep_open():
            while not self.closing.is_set():
                try:
                    child = self.start(self.ssh("-o", "ExitOnForwardFailure=yes", "-L", f"127.0.0.1:{self.port}:127.0.0.1:{REMOTE_PORT}",
                                                "root@colab-runtime", listen, replace=True), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except HostError:
                    return
                while child.poll() is None and not self.closing.is_set():
                    try:
                        child.stdin.write(b"\n")
                        child.stdin.flush()
                    except OSError:
                        break
                    self.closing.wait(SIGN_OF_LIFE_SEC)
                if self.closing.is_set():
                    return
                self.kill(child)
                with self._children_lock:
                    self._children.discard(child)
                self.closing.wait(2)

        threading.Thread(target=keep_open, daemon=True).start()
        give_up_at = time.monotonic() + 180
        while time.monotonic() < give_up_at and not self.closing.is_set():
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/system_stats", timeout=10) as answer:
                    if answer.status == 200:
                        return
            except (OSError, ValueError):
                pass
            self.closing.wait(2)
        raise HostError("setup", "ComfyUI on the Colab machine did not answer.")

    # -- the way out -------------------------------------------------------

    def shut_down(self):
        with self._children_lock:
            self.closing.set()
            children = list(self._children)
        for child in children:
            self.kill(child)
        if not self.maybe_rented:
            report("stopped", ok=True)
            return
        detail = ""
        for _attempt in range(STOP_TRIES):
            self._colab_once("stop", "-s", self.name)
            code, detail = self._colab_once("sessions")
            if code == 0 and not self.still_listed(detail):
                report("stopped", ok=True)
                return
            time.sleep(3)
        report("stopped", ok=False, reason=last_words(detail))

    def still_listed(self, output):
        """Is our machine in Colab's list? Other machines may be notebooks the user opened, so those are left alone."""
        for name, endpoint, line in listed_machines(output):
            if name == self.name or (self.endpoint and endpoint == self.endpoint):
                return True
            is_new_and_unknown = not self.endpoint and name == "?" and endpoint not in self.endpoints_before
            if is_new_and_unknown and self.settings["gpu"].lower() in line.lower():
                return True
        return False

    def _colab_once(self, *args):
        """Like run(), but still allowed while closing."""
        try:
            done = subprocess.run(["bash", "-lc", 'exec "$@"', "_", *self.colab(*args)], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
            return done.returncode, done.stdout or ""
        except subprocess.TimeoutExpired:
            return -1, "Colab did not answer."


def bring_up(machine):
    try:
        machine.prepare()
        machine.rent()
        machine.set_up()
        machine.forward()
        report("ready", port=machine.port)
    except HostError as exc:
        if exc.kind != "closing":
            report("failed", kind=exc.kind, reason=str(exc))
    except Exception as exc:  # the worker waits for an answer, also when this file has a bug
        report("failed", kind="setup", reason=f"{type(exc).__name__}: {exc}")


def main(settings):
    machine = Machine(settings)
    for name in ("SIGTERM", "SIGHUP", "SIGINT"):
        signal.signal(getattr(signal, name), lambda *_args: os.close(0) if not machine.closing.is_set() else None)
    threading.Thread(target=bring_up, args=(machine,), daemon=True).start()
    try:
        while os.read(0, 4096):
            pass
    except OSError:
        pass
    for name in ("SIGTERM", "SIGHUP", "SIGINT"):
        signal.signal(getattr(signal, name), signal.SIG_IGN)
    machine.shut_down()
    os._exit(0)


if "SETTINGS" in globals():
    main(globals()["SETTINGS"])
