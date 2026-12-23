"""Talks to an agent CLI over ACP, for work that runs without a person: the Critic and the Producer's builder."""

from __future__ import annotations

import json
import pathlib
import queue
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List

Json = Dict[str, Any]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
POLL_S = 5.0


class AgentError(RuntimeError):
    """The agent could not do what it was asked. The message is for the user."""


class AgentTimeout(AgentError):
    """The agent took too long or went silent."""


def pick_option(params: Json, allowed: bool) -> Json:
    wanted = ("allow_once", "allow_always") if allowed else ("reject_once", "reject_always")
    options = {str(o.get("kind")): o.get("optionId") for o in params.get("options") or []}
    chosen = next((options[k] for k in wanted if options.get(k)), None)
    return {"outcome": {"outcome": "selected", "optionId": chosen} if chosen else {"outcome": "cancelled"}}


class Agent:
    """One agent process, spoken to over ACP. Permission requests are answered by `allow`, never by a person."""

    def __init__(self, command: List[str], cwd: pathlib.Path, log: Callable[[Json], None], errors: pathlib.Path,
                 allow: Callable[[Json], bool], name: str = "The agent") -> None:
        self.log, self.allow, self.name, self._next_id = log, allow, name, 0
        self.last_heard = time.time()
        self.said = ""
        self._answers: "queue.Queue[Json]" = queue.Queue()
        self._errors = errors.open("ab")
        self._process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._errors, cwd=str(cwd),
            encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
        )
        self._write_lock = threading.Lock()
        self._said: List[str] = []
        threading.Thread(target=self._read, daemon=True).start()

    def _send(self, message: Json) -> None:
        assert self._process.stdin
        with self._write_lock:
            self._process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            self._process.stdin.flush()

    def _read(self) -> None:
        assert self._process.stdout
        for line in self._process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            self.last_heard = time.time()
            if "method" in message:
                self._on_message(message)
            else:
                self._answers.put(message)
        self._answers.put({"id": -1, "error": {"message": "The program stopped."}})

    def _on_message(self, message: Json) -> None:
        params = message.get("params") or {}
        if message["method"] == "session/request_permission":
            allowed = self.allow(params)
            self.log({"permission": params.get("toolCall"), "allowed": allowed})
            self._send({"id": message["id"], "result": pick_option(params, allowed)})
        elif "id" in message:
            self._send({"id": message["id"], "error": {"code": -32601, "message": "Nobody is here to answer. Decide yourself."}})
        elif message["method"] == "session/update":
            self._note(params.get("update") or {})

    def _note(self, update: Json) -> None:
        """Whole passages, not one line per word."""
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            self._said.append(str((update.get("content") or {}).get("text", "")))
        elif kind in ("tool_call", "tool_call_update"):
            self.flush_speech()
            self.log({k: update[k] for k in ("title", "kind", "status", "rawInput") if update.get(k)})

    def flush_speech(self) -> None:
        said, self._said = "".join(self._said).strip(), []
        if said:
            self.said = f"{self.said}\n{said}".strip()
            self.log({"says": said})

    def request(self, method: str, params: Json, timeout: float, silence: float = 0.0) -> Json:
        """Waits for the answer. With `silence`, gives up when the agent shows no sign of life for that long."""
        self._next_id += 1
        self.last_heard = time.time()
        wanted, until = self._next_id, time.time() + timeout
        self._send({"id": wanted, "method": method, "params": params})
        while True:
            try:
                reply = self._answers.get(timeout=max(0.01, min(POLL_S, until - time.time())))
            except queue.Empty as exc:
                if time.time() >= until:
                    raise AgentTimeout(f"{self.name} did not answer in time ({method}).") from exc
                if silence and time.time() - self.last_heard > silence:
                    raise AgentTimeout(f"{self.name} went silent for {silence / 60:.0f} minutes.") from exc
                continue
            if reply.get("id") not in (wanted, -1):
                continue
            if "error" in reply:
                raise AgentError(f"{self.name}: {(reply['error'] or {}).get('message', 'unknown error')}")
            return reply.get("result") or {}

    def close(self) -> None:
        self.flush_speech()
        if self._process.poll() is None:
            subprocess.run(["taskkill", "/PID", str(self._process.pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW, check=False)
        self._errors.close()
