#!/usr/bin/env python3
"""Deterministic multi-agent swarm locking, rate-limit handoff, and check-gate helper.

Standard-library Python 3.9+ CLI used by Antigravity, Gemini CLI, Codex, Claude Code, Grok, and Hermes.

Commands (run from workspace root):
  python -I _tools/swarm_lock.py init <task_id> [--title "..."] [--desc "..."]
  python -I _tools/swarm_lock.py claim <task_id> --agent <name> --model <model> --stage <NN_stage> [--ttl 900] [--editor-lock] [--token <lock_token>]
  python -I _tools/swarm_lock.py handoff <task_id> --token <lock_token> --reason <rate_limit|quota|...> [--tripo-task-id <id>] [--note "..."]
  python -I _tools/swarm_lock.py complete <task_id> --token <lock_token> --stage <NN_stage> --next <next_stage|done> [--tripo-task-id <id>] [--asset-path <path>]
  python -I _tools/swarm_lock.py release <task_id> --token <lock_token> [--editor-lock]
  python -I _tools/swarm_lock.py status [task_id]

`claim` prints a `lock_token` that identifies this session. Keep it: renewing the lease (claim again),
handoff, complete and release all need it. If it is lost, wait for the lease to expire and claim again,
or have a human pass --force to handoff/release.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

if os.name == "nt":
    import msvcrt
else:
    import fcntl

for _s in (sys.stdin, sys.stdout, sys.stderr):
    try:
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = ROOT / "runs"
TEMPLATE_DIR = ROOT / "_templates" / "run-template"
DEFAULT_EDITOR_LOCK = ".ue-editor.lock"
GUARD_FILE = ".swarm.guard"
GUARD_TIMEOUT_SEC = 10.0


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso_utc(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(raw: str) -> Optional[dt.datetime]:
    val = (raw or "").strip().strip('"').strip("'")
    if not val:
        return None
    try:
        if val.endswith("Z"):
            val = val[:-1] + "+00:00"
        return dt.datetime.fromisoformat(val).astimezone(dt.timezone.utc)
    except Exception:
        return None


def sanitize_slug(raw: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", (raw or "").strip().lower()).strip("-")
    if not s:
        raise ValueError("task_id must contain alphanumeric characters")
    return s[:64]


def emit(obj: Dict[str, Any], code: int = 0) -> int:
    sys.stdout.write(json.dumps(obj, ensure_ascii=True) + "\n")
    sys.stdout.flush()
    return code


def rebuild_runs_index() -> None:
    idx_script = ROOT / "_tools" / "index.py"
    if idx_script.is_file():
        subprocess.run(
            [sys.executable, "-I", str(idx_script), "runs"],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def _try_os_lock(fd: int) -> bool:
    try:
        if os.name == "nt":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


@contextlib.contextmanager
def lock_guard() -> Iterator[None]:
    """Lets one process at a time inspect and change lock files.

    The operating system drops this lock if the process dies, so it can never go stale.
    Not reentrant.
    """
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(RUNS_DIR / GUARD_FILE), os.O_CREAT | os.O_RDWR)
    try:
        deadline = time.monotonic() + GUARD_TIMEOUT_SEC
        while not _try_os_lock(fd):
            if time.monotonic() >= deadline:
                raise TimeoutError("Timed out waiting for another swarm_lock.py process")
            time.sleep(0.02)
        yield
    finally:
        os.close(fd)  # closing also releases the OS lock


def read_lock(lock_path: Path) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Returns (lock_dict_or_none, is_expired). An unreadable lock counts as expired, not as missing."""
    if not lock_path.is_file():
        return None, True
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, True
    if not isinstance(data, dict):
        return {}, True
    exp = parse_iso_utc(str(data.get("lease_expires_utc") or ""))
    return data, (exp is None) or (exp <= utc_now())


def public_lock(lock: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Lock details that are safe to show to other agents."""
    return None if lock is None else {k: v for k, v in lock.items() if k != "lock_token"}


def holds_lock(lock: Optional[Dict[str, Any]], token: str) -> bool:
    return bool(lock and token and lock.get("lock_token") == token)


def acquire_lock_file(lock_path: Path, payload: Dict[str, Any]) -> Tuple[bool, Optional[Dict[str, Any]], bool]:
    """Creates, renews (same lock_token) or takes over an expired lock.
    Returns (acquired, previous_lock, was_stale_takeover).
    """
    with lock_guard():
        existing, expired = read_lock(lock_path)
        is_renewal = holds_lock(existing, str(payload.get("lock_token") or ""))
        if existing is not None and not expired and not is_renewal:
            return False, existing, False
        lock_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return True, existing, existing is not None and not is_renewal


def _unlink_if_held(lock_path: Path, token: str, force: bool = False) -> bool:
    """Caller must be inside lock_guard()."""
    existing, _ = read_lock(lock_path)
    if existing is None or not (force or holds_lock(existing, token)):
        return False
    lock_path.unlink()
    return True


def release_lock_file(lock_path: Path, token: str, force: bool = False) -> bool:
    with lock_guard():
        return _unlink_if_held(lock_path, token, force)


def lock_holder_error(run_dir: Path, token: str) -> Optional[Dict[str, Any]]:
    """Explains why this session may not change the run, or None if it holds the lock."""
    lock, _ = read_lock(run_dir / "LOCK.json")
    if holds_lock(lock, token):
        return None
    return {
        "ok": False,
        "error": "not_lock_holder",
        "task_id": run_dir.name,
        "owner": public_lock(lock),
        "hint": "Pass --token with the lock_token printed by `claim`. If the lease was lost, claim the run again.",
    }


def parse_status_md(path: Path) -> Tuple[Dict[str, str], str]:
    text = path.read_text(encoding="utf-8-sig")
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    front_raw = text[3:end].strip("\r\n")
    body = text[end + 4:]
    fields: Dict[str, str] = {}
    for line in front_raw.splitlines():
        m = re.match(r"^([A-Za-z0-9_]+):\s*(.*)$", line)
        if m:
            k = m.group(1)
            v = m.group(2).strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            fields[k] = v
    return fields, body


def write_status_md(path: Path, fields: Dict[str, str], body: str) -> None:
    order = [
        "task_id",
        "status",
        "current_stage",
        "claimed_by",
        "model",
        "lease_expires_utc",
        "provider",
        "tripo_task_id",
        "comfyui_prompt_id",
        "ue_asset_path",
        "roblox_asset_path",
        "failover_count",
        "last_error",
    ]
    lines = ["---"]
    written = set()
    for k in order:
        if k in fields:
            written.add(k)
            val = fields[k]
            if k == "failover_count" and str(val).isdigit():
                lines.append(f"{k}: {val}")
            elif k in ("status", "current_stage") and val and " " not in val:
                lines.append(f"{k}: {val}")
            else:
                lines.append(f"{k}: {json.dumps(str(val))}")
    for k, val in fields.items():
        if k not in written:
            lines.append(f"{k}: {json.dumps(str(val))}")
    lines.append("---")
    content = "\n".join(lines) + body
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


def append_handoff_log(body: str, note: str) -> str:
    ts = iso_utc(utc_now())
    entry = f"- `{ts}` {note}"
    if "## Handoff Log" in body:
        return body.rstrip() + "\n" + entry + "\n"
    return body.rstrip() + "\n\n## Handoff Log\n" + entry + "\n"


def update_stage_table(body: str, stage: str, stage_status: str, agent_model: str, verdict: str) -> str:
    pattern = re.compile(rf"^(\|\s*`{re.escape(stage)}`\s*\|)([^|]*\|)([^|]*\|)([^|]*\|)(.*)$", re.M)

    def repl(m: re.Match) -> str:
        return f"{m.group(1)} {stage_status} | {agent_model} | {verdict} |{m.group(5)}"

    return pattern.sub(repl, body, count=1)


def cmd_init(args: argparse.Namespace) -> int:
    slug = sanitize_slug(args.task_id)
    dest = RUNS_DIR / slug
    if dest.exists():
        return emit({"ok": False, "error": f"Run already exists: runs/{slug}"}, 1)
    if not TEMPLATE_DIR.is_dir():
        return emit({"ok": False, "error": f"Missing template folder: {TEMPLATE_DIR}"}, 1)

    shutil.copytree(TEMPLATE_DIR, dest)
    title = args.title or slug.replace("-", " ").title()
    desc = args.desc or f"ICM pipeline run for {title}"

    ctx_path = dest / "CONTEXT.md"
    if ctx_path.is_file():
        t = ctx_path.read_text(encoding="utf-8")
        t = t.replace("{Asset or Task Name}", title)
        t = t.replace("{One-line target asset/feature summary for runs/_index.md}", desc)
        t = t.replace("{task_id}", slug)
        with ctx_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(t)

    st_path = dest / "STATUS.md"
    if st_path.is_file():
        t = st_path.read_text(encoding="utf-8")
        t = t.replace("{task_id}", slug)
        with st_path.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(t)

    rebuild_runs_index()
    return emit({"ok": True, "task_id": slug, "path": f"runs/{slug}"})


def cmd_claim(args: argparse.Namespace) -> int:
    slug = sanitize_slug(args.task_id)
    run_dir = RUNS_DIR / slug
    st_path = run_dir / "STATUS.md"
    if not st_path.is_file():
        return emit({"ok": False, "error": f"Run not found: runs/{slug}/STATUS.md"}, 1)

    now = utc_now()
    exp = now + dt.timedelta(seconds=max(60, args.ttl))
    token = args.token or uuid.uuid4().hex
    lock_payload = {
        "task_id": slug,
        "lock_token": token,
        "agent": args.agent,
        "model": args.model,
        "stage": args.stage,
        "claimed_utc": iso_utc(now),
        "lease_expires_utc": iso_utc(exp),
    }

    lock_path = run_dir / "LOCK.json"
    ok, prev_lock, was_stale = acquire_lock_file(lock_path, lock_payload)
    if not ok:
        return emit(
            {
                "ok": False,
                "error": "run_locked",
                "task_id": slug,
                "owner": public_lock(prev_lock),
            },
            2,
        )

    editor_lock_acquired = False
    if args.editor_lock:
        ed_path = RUNS_DIR / args.editor_lock_name
        deadline = time.time() + max(0, args.editor_wait)
        while True:
            ed_now = utc_now()
            ed_exp = ed_now + dt.timedelta(seconds=max(60, args.editor_ttl))
            ed_payload = {
                "task_id": slug,
                "lock_token": token,
                "agent": args.agent,
                "model": args.model,
                "stage": args.stage,
                "claimed_utc": iso_utc(ed_now),
                "lease_expires_utc": iso_utc(ed_exp),
            }
            ed_ok, ed_prev, _ = acquire_lock_file(ed_path, ed_payload)
            if ed_ok:
                editor_lock_acquired = True
                break
            if time.time() >= deadline:
                if not holds_lock(prev_lock, token):  # keep a lease this session already had
                    release_lock_file(lock_path, token)
                return emit(
                    {
                        "ok": False,
                        "error": "editor_locked",
                        "editor_lock": args.editor_lock_name,
                        "owner": public_lock(ed_prev),
                    },
                    3,
                )
            time.sleep(2.0)

    fields, body = parse_status_md(st_path)
    prev_status = fields.get("status", "")
    prev_agent = fields.get("claimed_by", "")
    failovers = int(fields.get("failover_count", "0") or "0")
    is_failover = (prev_status == "handoff_needed") or was_stale or (
        bool(prev_agent) and prev_agent != args.agent and prev_status == "in_progress"
    )
    if is_failover:
        failovers += 1

    fields["task_id"] = slug
    fields["status"] = "in_progress"
    fields["current_stage"] = args.stage
    fields["claimed_by"] = args.agent
    fields["model"] = args.model
    fields["lease_expires_utc"] = iso_utc(exp)
    fields["failover_count"] = str(failovers)
    fields["last_error"] = ""
    if getattr(args, "provider", ""):
        fields["provider"] = args.provider

    body = update_stage_table(body, args.stage, "in_progress", f"{args.agent} / {args.model}", "pending")
    note = f"Claimed `{args.stage}` by `{args.agent}` ({args.model})" + (" [failover pickup]" if is_failover else "")
    body = append_handoff_log(body, note)
    write_status_md(st_path, fields, body)
    rebuild_runs_index()

    return emit(
        {
            "ok": True,
            "task_id": slug,
            "stage": args.stage,
            "agent": args.agent,
            "model": args.model,
            "lock_token": token,
            "lease_expires_utc": iso_utc(exp),
            "failover_pickup": is_failover,
            "failover_count": failovers,
            "provider": fields.get("provider", ""),
            "tripo_task_id": fields.get("tripo_task_id", ""),
            "comfyui_prompt_id": fields.get("comfyui_prompt_id", ""),
            "editor_lock_acquired": editor_lock_acquired,
        }
    )


def cmd_handoff(args: argparse.Namespace) -> int:
    slug = sanitize_slug(args.task_id)
    run_dir = RUNS_DIR / slug
    st_path = run_dir / "STATUS.md"
    if not st_path.is_file():
        return emit({"ok": False, "error": f"Run not found: runs/{slug}/STATUS.md"}, 1)

    with lock_guard():
        denied = None if args.force else lock_holder_error(run_dir, args.token)
        if denied:
            return emit(denied, 2)
        fields = _write_handoff(args, run_dir, st_path)
    rebuild_runs_index()
    return emit({
        "ok": True,
        "task_id": slug,
        "status": "handoff_needed",
        "provider": fields.get("provider", ""),
        "tripo_task_id": fields.get("tripo_task_id", ""),
        "comfyui_prompt_id": fields.get("comfyui_prompt_id", ""),
    })


def _write_handoff(args: argparse.Namespace, run_dir: Path, st_path: Path) -> Dict[str, str]:
    fields, body = parse_status_md(st_path)
    fields["status"] = "handoff_needed"
    fields["lease_expires_utc"] = ""
    fields["last_error"] = args.reason
    if args.provider:
        fields["provider"] = args.provider
    if args.tripo_task_id:
        fields["tripo_task_id"] = args.tripo_task_id
    if args.comfy_prompt_id:
        fields["comfyui_prompt_id"] = args.comfy_prompt_id

    extra = f" - {args.note}" if args.note else ""
    body = append_handoff_log(body, f"Handoff requested on `{fields.get('current_stage', '')}` (`{args.reason}`){extra}")
    write_status_md(st_path, fields, body)
    release_run_and_editor(args, run_dir)
    return fields


def release_run_and_editor(args: argparse.Namespace, run_dir: Path) -> None:
    """Caller must be inside lock_guard(). The editor lock is only dropped if this run's holder owns it."""
    run_lock, _ = read_lock(run_dir / "LOCK.json")
    token = args.token or str((run_lock or {}).get("lock_token") or "")
    _unlink_if_held(RUNS_DIR / args.editor_lock_name, token)
    _unlink_if_held(run_dir / "LOCK.json", token, force=getattr(args, "force", False))


def cmd_complete(args: argparse.Namespace) -> int:
    slug = sanitize_slug(args.task_id)
    run_dir = RUNS_DIR / slug
    st_path = run_dir / "STATUS.md"
    if not st_path.is_file():
        return emit({"ok": False, "error": f"Run not found: runs/{slug}/STATUS.md"}, 1)

    check_path = run_dir / args.stage / "check.md"
    if not check_path.is_file():
        return emit({"ok": False, "error": f"Hard check gate failed: missing runs/{slug}/{args.stage}/check.md"}, 2)
    first_line = check_path.read_text(encoding="utf-8-sig").splitlines()[0].strip() if check_path.read_text(encoding="utf-8-sig").strip() else ""
    if first_line.lower() != "pass":
        return emit({"ok": False, "error": f"Hard check gate failed: line 1 of check.md is '{first_line}' (must be 'pass')"}, 2)

    with lock_guard():
        denied = lock_holder_error(run_dir, args.token)
        if denied:
            return emit(denied, 2)
        fields = _write_completion(args, st_path)
        release_run_and_editor(args, run_dir)
    rebuild_runs_index()
    return emit({"ok": True, "task_id": slug, "completed_stage": args.stage, "next_stage": fields["current_stage"], "status": fields["status"]})


def _write_completion(args: argparse.Namespace, st_path: Path) -> Dict[str, str]:
    fields, body = parse_status_md(st_path)
    agent_model = f"{fields.get('claimed_by', '-')} / {fields.get('model', '-')}"
    if args.provider:
        fields["provider"] = args.provider
    if args.tripo_task_id:
        fields["tripo_task_id"] = args.tripo_task_id
    if args.comfy_prompt_id:
        fields["comfyui_prompt_id"] = args.comfy_prompt_id
    if args.asset_path:
        key = "roblox_asset_path" if "roblox_asset_path" in fields else "ue_asset_path"
        fields[key] = args.asset_path

    is_done = args.next.lower() == "done"
    fields["current_stage"] = "done" if is_done else args.next
    fields["status"] = "complete" if is_done else "briefed"
    fields["lease_expires_utc"] = ""
    fields["last_error"] = ""

    body = update_stage_table(body, args.stage, "done", agent_model, "pass")
    body = append_handoff_log(body, f"Completed `{args.stage}` (`pass`) -> next `{fields['current_stage']}`")
    write_status_md(st_path, fields, body)
    return fields


def cmd_release(args: argparse.Namespace) -> int:
    slug = sanitize_slug(args.task_id)
    run_dir = RUNS_DIR / slug
    editor_path = RUNS_DIR / args.editor_lock_name
    with lock_guard():
        run_lock, _ = read_lock(run_dir / "LOCK.json")
        if run_lock is not None and not args.force:
            denied = lock_holder_error(run_dir, args.token)
            if denied:
                return emit(denied, 2)
        # Forcing one run must not free the editor while a different run is using it.
        editor_lock, _ = read_lock(editor_path)
        force_editor = args.force and (editor_lock or {}).get("task_id", slug) == slug
        r1 = _unlink_if_held(run_dir / "LOCK.json", args.token, args.force)
        r2 = args.editor_lock and _unlink_if_held(editor_path, args.token, force_editor)
    return emit({"ok": True, "task_id": slug, "released_run_lock": r1, "released_editor_lock": r2})


def cmd_status(args: argparse.Namespace) -> int:
    with lock_guard():
        return emit(collect_status(args))


def collect_status(args: argparse.Namespace) -> Dict[str, Any]:
    runs = []
    if RUNS_DIR.is_dir():
        for d in sorted(RUNS_DIR.iterdir()):
            if not d.is_dir() or not (d / "STATUS.md").is_file():
                continue
            if args.task_id and d.name != sanitize_slug(args.task_id):
                continue
            fields, _ = parse_status_md(d / "STATUS.md")
            lock_data, expired = read_lock(d / "LOCK.json")
            runs.append(
                {
                    "task_id": d.name,
                    "status": fields.get("status", ""),
                    "current_stage": fields.get("current_stage", ""),
                    "claimed_by": fields.get("claimed_by", ""),
                    "model": fields.get("model", ""),
                    "provider": fields.get("provider", ""),
                    "tripo_task_id": fields.get("tripo_task_id", ""),
                    "comfyui_prompt_id": fields.get("comfyui_prompt_id", ""),
                    "failover_count": int(fields.get("failover_count", "0") or "0"),
                    "locked": lock_data is not None and not expired,
                    "lock_stale": lock_data is not None and expired,
                }
            )
    ed_lock, ed_exp = read_lock(RUNS_DIR / args.editor_lock_name)
    return {
        "ok": True,
        "runs": runs,
        "editor_lock": None if ed_lock is None else {**public_lock(ed_lock), "expired": ed_exp},
    }


def main() -> int:
    p = argparse.ArgumentParser(prog="swarm_lock")
    p.add_argument("--editor-lock-name", default=DEFAULT_EDITOR_LOCK)
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_init = sub.add_parser("init")
    sp_init.add_argument("task_id")
    sp_init.add_argument("--title", default="")
    sp_init.add_argument("--desc", default="")

    sp_claim = sub.add_parser("claim")
    sp_claim.add_argument("task_id")
    sp_claim.add_argument("--agent", required=True)
    sp_claim.add_argument("--model", required=True)
    sp_claim.add_argument("--stage", required=True)
    sp_claim.add_argument("--ttl", type=int, default=900)
    sp_claim.add_argument("--editor-lock", action="store_true")
    sp_claim.add_argument("--editor-ttl", type=int, default=300)
    sp_claim.add_argument("--editor-wait", type=int, default=60)
    sp_claim.add_argument("--provider", default="")
    sp_claim.add_argument("--token", default="", help="lock_token from an earlier claim, to renew that lease")

    sp_ho = sub.add_parser("handoff")
    sp_ho.add_argument("task_id")
    sp_ho.add_argument("--reason", required=True)
    sp_ho.add_argument("--token", default="")
    sp_ho.add_argument("--force", action="store_true", help="human override when the token is lost")
    sp_ho.add_argument("--provider", default="")
    sp_ho.add_argument("--tripo-task-id", default="")
    sp_ho.add_argument("--comfy-prompt-id", default="")
    sp_ho.add_argument("--note", default="")

    sp_done = sub.add_parser("complete")
    sp_done.add_argument("task_id")
    sp_done.add_argument("--stage", required=True)
    sp_done.add_argument("--token", default="")
    sp_done.add_argument("--next", required=True)
    sp_done.add_argument("--provider", default="")
    sp_done.add_argument("--tripo-task-id", default="")
    sp_done.add_argument("--comfy-prompt-id", default="")
    sp_done.add_argument("--asset-path", default="")

    sp_rel = sub.add_parser("release")
    sp_rel.add_argument("task_id")
    sp_rel.add_argument("--editor-lock", action="store_true")
    sp_rel.add_argument("--token", default="")
    sp_rel.add_argument("--force", action="store_true", help="human override when the token is lost")

    sp_st = sub.add_parser("status")
    sp_st.add_argument("task_id", nargs="?", default="")

    args = p.parse_args()
    if args.cmd == "init":
        return cmd_init(args)
    if args.cmd == "claim":
        return cmd_claim(args)
    if args.cmd == "handoff":
        return cmd_handoff(args)
    if args.cmd == "complete":
        return cmd_complete(args)
    if args.cmd == "release":
        return cmd_release(args)
    if args.cmd == "status":
        return cmd_status(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
