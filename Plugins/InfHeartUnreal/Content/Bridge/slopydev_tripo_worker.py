#!/usr/bin/env python3
"""
SLOPYDEV Tripo 3D Auth, Verification & Async Generation Worker (v2.1)
--------------------------------------------------------------------
Zero-dependency Python 3 worker bundled with SLOPYDEV Studio for Unreal Engine 5.9.

Security:
  - User-entered API keys are encrypted at rest with Windows DPAPI (CryptProtectData,
    per-user scope) at %LOCALAPPDATA%/SlopyDev/tripo_auth.dat.
  - Also integrates seamlessly with official `tripo-cli` profiles (~/.tripo/config.json)
    and browser OAuth (`tripo login`).
  - Raw API keys are NEVER written to .uproject, plugin directories, stdout, or stderr.

Subcommands:
  status                         Verify active credentials & return live credit balance.
  set-key [--region ov|cn]       Read API key from stdin, verify live, encrypt via DPAPI.
  clear-key                      Delete DPAPI key override (reverts to tripo-cli profile).
  switch-profile --profile NAME  Switch active tripo-cli profile & verify live balance.
  text-to-3d ...                 Generate 3D asset from text, poll progress, download files.
  image-to-3d ...                Upload image, generate 3D asset, poll progress, download.
  download-task --task-id ID ... Poll/download an existing Tripo task without new credits.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import json
import mimetypes
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from typing import Any, Dict, List, Optional, Tuple

for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

REGION_BASE_URLS = {
    "ov": "https://openapi.tripo3d.ai",
    "cn": "https://openapi.tripo3d.com",
}

MODEL_ALIASES = {
    "p2": "P2-20260801",
    "p2.0": "P2-20260801",
    "tripo-p2": "P2-20260801",
    "p1": "P1-20260311",
    "p1.0": "P1-20260311",
    "tripo-p1": "P1-20260311",
    "v3.5": "v3.5-20261108",
    "h3.5": "v3.5-20261108",
    "tripo-v3.5": "v3.5-20261108",
    "v3.1": "v3.1-20260211",
    "h3.1": "v3.1-20260211",
    "tripo-v3.1": "v3.1-20260211",
    "v3.0": "v3.0-20250812",
    "h3.0": "v3.0-20250812",
    "tripo-v3.0": "v3.0-20250812",
    "v2.5": "v2.5-20250123",
    "v2.0": "v2.0-20240919",
}

DEFAULT_MODEL_VERSION = "P2-20260801"


# ---------------------------------------------------------------------------
# Helpers & Masking
# ---------------------------------------------------------------------------

def mask_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 10:
        return k[:3] + "..."
    return f"{k[:8]}...{k[-4:]}"


def emit_event(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def sanitize_filename(name: str, fallback: str = "TripoAsset") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_\-]+", "_", (name or "").strip()).strip("_")
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = "SM_" + cleaned
    return cleaned[:64]


def resolve_model_version(raw: str) -> str:
    val = (raw or "").strip()
    if not val or val.lower() == "auto" or val.lower() == "default":
        return DEFAULT_MODEL_VERSION
    return MODEL_ALIASES.get(val.lower(), val)


def dpapi_store_path() -> pathlib.Path:
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return pathlib.Path(local) / "SlopyDev" / "tripo_auth.dat"


def tripo_cli_config_path() -> pathlib.Path:
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    return pathlib.Path(home) / ".tripo" / "config.json"


def find_tripo_cli() -> Optional[str]:
    for cand in ("tripo.cmd", "tripo.exe", "tripo"):
        found = shutil.which(cand)
        if found:
            return found
    appdata = os.environ.get("APPDATA") or ""
    if appdata:
        npm_cmd = pathlib.Path(appdata) / "npm" / "tripo.cmd"
        if npm_cmd.is_file():
            return str(npm_cmd)
    return None


# ---------------------------------------------------------------------------
# Windows DPAPI Secure Credential Storage
# ---------------------------------------------------------------------------

class DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(raw_bytes: bytes) -> bytes:
    if sys.platform != "win32":
        return raw_bytes
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(raw_bytes, len(raw_bytes))
    in_blob = DATA_BLOB(len(raw_bytes), in_buf)
    out_blob = DATA_BLOB()
    # CRYPTPROTECT_UI_FORBIDDEN = 0x1
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "SLOPYDEV Tripo 3D Credential",
        None,
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptProtectData failed (error {ctypes.GetLastError()})")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(enc_bytes: bytes) -> bytes:
    if sys.platform != "win32":
        return enc_bytes
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(enc_bytes, len(enc_bytes))
    in_blob = DATA_BLOB(len(enc_bytes), in_buf)
    out_blob = DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0x1,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(f"CryptUnprotectData failed (error {ctypes.GetLastError()})")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def load_dpapi_credential() -> Optional[Dict[str, Any]]:
    path = dpapi_store_path()
    if not path.is_file():
        return None
    try:
        raw = _dpapi_unprotect(path.read_bytes())
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict) and data.get("api_key"):
            return data
    except Exception:
        return None
    return None


def save_dpapi_credential(api_key: str, region: str) -> None:
    path = dpapi_store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    reg = "cn" if (region or "").lower() == "cn" else "ov"
    payload = json.dumps(
        {
            "api_key": api_key.strip(),
            "region": reg,
            "api_base_url": REGION_BASE_URLS[reg],
            "saved_at": int(time.time()),
        }
    ).encode("utf-8")
    path.write_bytes(_dpapi_protect(payload))


def clear_dpapi_credential() -> bool:
    path = dpapi_store_path()
    if path.is_file():
        path.unlink()
        return True
    return False


# ---------------------------------------------------------------------------
# Tripo CLI Config & Credential Resolution
# ---------------------------------------------------------------------------

def read_tripo_cli_config() -> Tuple[Optional[str], List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    cfg_path = tripo_cli_config_path()
    if not cfg_path.is_file():
        return None, [], {}
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return None, [], {}
    profiles_raw = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
    active = cfg.get("active_profile") or ""
    if not active and profiles_raw:
        active = next(iter(profiles_raw.keys()))
    profiles_list: List[Dict[str, Any]] = []
    for name, entry in profiles_raw.items():
        if not isinstance(entry, dict):
            continue
        reg = entry.get("region") or "ov"
        profiles_list.append(
            {
                "name": name,
                "region": reg,
                "active": name == active,
                "hasKey": bool(entry.get("api_key")),
            }
        )
    return active or None, profiles_list, profiles_raw


def resolve_credentials(profile_override: Optional[str] = None) -> Dict[str, Any]:
    cli_path = find_tripo_cli()
    active_prof, profiles_list, profiles_raw = read_tripo_cli_config()
    dpapi_cred = load_dpapi_credential()

    api_key = ""
    region = "ov"
    source = "none"
    active_name = active_prof or ""

    if profile_override and profile_override in profiles_raw:
        entry = profiles_raw[profile_override]
        api_key = str(entry.get("api_key") or "").strip()
        region = str(entry.get("region") or "ov").strip().lower()
        source = f"profile:{profile_override}"
        active_name = profile_override
    elif dpapi_cred and dpapi_cred.get("api_key"):
        api_key = str(dpapi_cred["api_key"]).strip()
        region = str(dpapi_cred.get("region") or "ov").strip().lower()
        source = "dpapi_key"
    elif active_prof and active_prof in profiles_raw:
        entry = profiles_raw[active_prof]
        api_key = str(entry.get("api_key") or "").strip()
        region = str(entry.get("region") or "ov").strip().lower()
        source = f"profile:{active_prof}"
        active_name = active_prof
    elif os.environ.get("TRIPO_API_KEY"):
        api_key = os.environ["TRIPO_API_KEY"].strip()
        region = (os.environ.get("TRIPO_REGION") or "ov").strip().lower()
        source = "env:TRIPO_API_KEY"

    if region not in REGION_BASE_URLS:
        region = "ov"

    return {
        "api_key": api_key,
        "masked_key": mask_key(api_key),
        "region": region,
        "api_base_url": REGION_BASE_URLS[region],
        "source": source,
        "profile": active_name,
        "profiles": profiles_list,
        "cli_installed": bool(cli_path),
        "has_saved_key": bool(dpapi_cred and dpapi_cred.get("api_key")),
    }


# ---------------------------------------------------------------------------
# Tripo OpenAPI v2 HTTP Client
# ---------------------------------------------------------------------------

def tripo_http_json(
    method: str,
    base_url: str,
    path: str,
    api_key: str,
    body_obj: Optional[Dict[str, Any]] = None,
    timeout: float = 30.0,
) -> Tuple[int, Dict[str, Any]]:
    url = base_url.rstrip("/") + path
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": "SLOPYDEV-UE59/2.1",
    }
    data = None
    if body_obj is not None:
        data = json.dumps(body_obj).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"message": raw or str(exc)}
        return exc.code, parsed
    except Exception as exc:
        return 0, {"message": str(exc)}


def tripo_upload_image(base_url: str, api_key: str, image_path: pathlib.Path) -> Tuple[bool, str, str]:
    """Uploads an image via Tripo V3 POST /v3/files and returns (ok, file_token, error_msg)."""
    if not image_path.is_file():
        return False, "", f"Source image does not exist: {image_path}"
    mime_type = mimetypes.guess_type(str(image_path))[0] or "image/png"
    boundary = "----SlopyDevTripoBoundary" + uuid.uuid4().hex
    file_bytes = image_path.read_bytes()
    filename = image_path.name

    parts = [
        f"--{boundary}\r\n".encode("utf-8"),
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode("utf-8"),
        f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8"),
        file_bytes,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)

    url = base_url.rstrip("/") + "/v3/files"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Accept": "application/json",
        "User-Agent": "SLOPYDEV-UE59/2.1",
    }
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=90.0) as resp:
            parsed = json.loads(resp.read().decode("utf-8", errors="replace"))
            if parsed.get("code") == 0 and isinstance(parsed.get("data"), dict):
                token = parsed["data"].get("file_token") or parsed["data"].get("image_token") or ""
                if token:
                    return True, token, ""
            return False, "", f"Tripo upload rejected: {parsed.get('message') or parsed}"
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        return False, "", f"HTTP {exc.code} during image upload: {err_body[:300]}"
    except Exception as exc:
        return False, "", f"Image upload failed: {exc}"


def verify_balance(api_key: str, region: str) -> Tuple[bool, Optional[int], Optional[int], str, str]:
    """Verifies API key live against Tripo V3 GET /v3/account/balance.
    Returns (ok, balance, frozen, resolved_region, error_msg).
    """
    if not api_key:
        return False, None, None, region, "No Tripo API key or CLI session found. Click Login or paste a Tripo API key."

    regions_to_try = [region]
    alt = "cn" if region == "ov" else "ov"
    regions_to_try.append(alt)

    last_err = ""
    for reg in regions_to_try:
        base = REGION_BASE_URLS[reg]
        status, parsed = tripo_http_json("GET", base, "/v3/account/balance", api_key, timeout=15.0)
        if status == 200 and parsed.get("code") == 0 and isinstance(parsed.get("data"), dict):
            bal = int(parsed["data"].get("balance", 0))
            frozen = int(parsed["data"].get("frozen", 0))
            return True, bal, frozen, reg, ""
        msg = parsed.get("message") or f"HTTP {status}"
        last_err = f"{msg} ({reg})"
        # Only retry alternate region on auth failure
        if status not in (401, 403) and parsed.get("code") not in (2000, 2001, 2002, 2003, 2004, 2006):
            break

    return False, None, None, region, last_err


def collect_output_urls(output: Any) -> List[Tuple[str, str]]:
    """Walks Tripo V3 task.output recursively for URL strings (string or {url} dicts)."""
    found: List[Tuple[str, str]] = []
    if not output:
        return found

    def visit(val: Any, path: str) -> None:
        if isinstance(val, str):
            if val.startswith("http://") or val.startswith("https://"):
                found.append((path, val))
            return
        if isinstance(val, list):
            for idx, item in enumerate(val):
                visit(item, f"{path}[{idx}]")
            return
        if isinstance(val, dict):
            for k, v in val.items():
                visit(v, f"{path}.{k}" if path else str(k))

    visit(output, "")
    return found


def download_file(url: str, dest_path: pathlib.Path, timeout: float = 180.0) -> pathlib.Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "SLOPYDEV-UE59/2.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        with open(dest_path, "wb") as f:
            shutil.copyfileobj(resp, f)
    return dest_path


def guess_extension_from_url(url: str, default_ext: str = ".glb") -> str:
    parsed = urllib.parse.urlparse(url)
    ext = pathlib.Path(parsed.path).suffix.lower()
    if ext in (".glb", ".gltf", ".fbx", ".obj", ".usdz", ".stl", ".png", ".jpg", ".jpeg", ".webp", ".zip"):
        return ext
    return default_ext


# ---------------------------------------------------------------------------
# Subcommand Handlers
# ---------------------------------------------------------------------------

def build_status_dict(profile_override: Optional[str] = None) -> Dict[str, Any]:
    cred = resolve_credentials(profile_override=profile_override)
    ok, balance, frozen, resolved_region, err = verify_balance(cred["api_key"], cred["region"])
    return {
        "ok": True,
        "authenticated": ok,
        "cliInstalled": cred["cli_installed"],
        "hasSavedKey": cred["has_saved_key"],
        "maskedKey": cred["masked_key"],
        "source": cred["source"],
        "profile": cred["profile"],
        "profiles": cred["profiles"],
        "region": resolved_region,
        "apiBaseUrl": REGION_BASE_URLS.get(resolved_region, REGION_BASE_URLS["ov"]),
        "balance": balance if ok else 0,
        "frozen": frozen if ok else 0,
        "error": "" if ok else err,
    }


def cmd_status(args: argparse.Namespace) -> int:
    emit_event(build_status_dict(profile_override=args.profile))
    return 0


def cmd_set_key(args: argparse.Namespace) -> int:
    raw_in = sys.stdin.read().strip()
    api_key = ""
    region = (args.region or "ov").strip().lower()
    if raw_in.startswith("{"):
        try:
            obj = json.loads(raw_in)
            api_key = str(obj.get("apiKey") or obj.get("api_key") or "").strip()
            if obj.get("region"):
                region = str(obj["region"]).strip().lower()
        except Exception:
            api_key = raw_in
    else:
        api_key = raw_in

    if not api_key:
        emit_event({"ok": False, "authenticated": False, "error": "Empty API key provided."})
        return 1

    ok, balance, frozen, resolved_region, err = verify_balance(api_key, region)
    if not ok:
        emit_event(
            {
                "ok": False,
                "authenticated": False,
                "maskedKey": mask_key(api_key),
                "error": f"Tripo key verification failed: {err}",
            }
        )
        return 1

    save_dpapi_credential(api_key, resolved_region)
    status = build_status_dict()
    status["saved"] = True
    emit_event(status)
    return 0


def cmd_clear_key(_args: argparse.Namespace) -> int:
    removed = clear_dpapi_credential()
    status = build_status_dict()
    status["cleared"] = removed
    emit_event(status)
    return 0


def cmd_switch_profile(args: argparse.Namespace) -> int:
    target = (args.profile or "").strip()
    if not target:
        emit_event({"ok": False, "error": "Missing --profile name."})
        return 1

    # Clear DPAPI override so the chosen tripo-cli profile becomes active immediately
    clear_dpapi_credential()

    cli = find_tripo_cli()
    if cli:
        try:
            subprocess.run(
                [cli, "use", target, "--yes", "--no-open"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except Exception:
            pass

    # Also ensure ~/.tripo/config.json active_profile matches if profile exists there
    cfg_path = tripo_cli_config_path()
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(cfg.get("profiles"), dict) and target in cfg["profiles"]:
                cfg["active_profile"] = target
                cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        except Exception:
            pass

    emit_event(build_status_dict())
    return 0


def poll_and_download_task(
    base_url: str,
    api_key: str,
    task_id: str,
    out_dir: pathlib.Path,
    asset_name: str,
    poll_interval: float,
    timeout_sec: float,
    target_format: str = "glb",
) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + max(30.0, timeout_sec)
    last_status = ""
    last_progress = -1
    task_data: Dict[str, Any] = {}

    while time.time() < deadline:
        http_code, resp = tripo_http_json("GET", base_url, f"/v3/tasks/{urllib.parse.quote(task_id)}", api_key, timeout=25.0)
        if http_code != 200 or resp.get("code") != 0:
            msg = resp.get("message") or f"HTTP {http_code}"
            return {"event": "complete", "ok": False, "task_id": task_id, "error": f"Tripo poll error: {msg}"}

        task_data = resp.get("data") or {}
        status = str(task_data.get("status") or "unknown").lower()
        progress = int(task_data.get("progress") or 0)

        if status != last_status or progress != last_progress:
            stage_map = {
                "queued": "Queued in Tripo 3D cloud...",
                "running": f"Generating 3D geometry & PBR textures ({progress}%)...",
                "success": "Generation complete — downloading 3D model...",
                "failed": "Tripo generation failed",
                "cancelled": "Tripo task cancelled",
                "banned": "Prompt rejected by Tripo safety filter",
                "expired": "Tripo task expired",
            }
            emit_event(
                {
                    "event": "progress",
                    "task_id": task_id,
                    "status": status,
                    "progress": progress,
                    "stage": stage_map.get(status, f"Tripo status: {status}"),
                }
            )
            last_status = status
            last_progress = progress

        if status == "success":
            break
        if status in ("failed", "cancelled", "banned", "expired"):
            err_msg = task_data.get("error") or task_data.get("message") or f"Tripo task ended with status '{status}'."
            return {"event": "complete", "ok": False, "task_id": task_id, "status": status, "error": str(err_msg)}

        time.sleep(max(1.0, poll_interval))
    else:
        return {"event": "complete", "ok": False, "task_id": task_id, "error": f"Timed out after {int(timeout_sec)}s waiting for Tripo task {task_id}."}

    # Optional FBX conversion task if explicitly requested
    output = task_data.get("output") or {}
    if target_format.lower() == "fbx":
        emit_event(
            {
                "event": "progress",
                "task_id": task_id,
                "status": "converting",
                "progress": 92,
                "stage": "Converting Tripo mesh to FBX...",
            }
        )
        conv_code, conv_resp = tripo_http_json(
            "POST",
            base_url,
            "/v3/models/convert",
            api_key,
            {"input": task_id, "format": "FBX"},
            timeout=30.0,
        )
        if conv_code == 200 and conv_resp.get("code") == 0:
            conv_id = (conv_resp.get("data") or {}).get("task_id") or ""
            if conv_id:
                conv_res = poll_and_download_task(
                    base_url, api_key, conv_id, out_dir, asset_name, poll_interval, 180.0, target_format="raw"
                )
                if conv_res.get("ok"):
                    conv_res["source_task_id"] = task_id
                    return conv_res

    urls = collect_output_urls(output)
    model_url = ""
    preview_url = ""
    texture_urls: List[Tuple[str, str]] = []

    # Prioritize pbr_model > model > base_model > any model-ext URL
    for pref in ("pbr_model", "model", "base_model"):
        for field, url in urls:
            low_f = field.lower()
            if low_f == pref or low_f.startswith(pref + "."):
                model_url = url
                break
        if model_url:
            break

    for field, url in urls:
        ext_guess = guess_extension_from_url(url, "")
        low_f = field.lower()
        if not model_url and ext_guess in (".glb", ".gltf", ".fbx", ".obj", ".usdz", ".zip"):
            model_url = url
        elif not preview_url and "uv_render" not in low_f and ("rendered" in low_f or "preview" in low_f):
            preview_url = url
        elif any(k in low_f for k in ("albedo", "base_color", "normal", "roughness", "metallic", "ao", "pbr_texture")):
            texture_urls.append((field, url))

    if not model_url:
        return {
            "event": "complete",
            "ok": False,
            "task_id": task_id,
            "error": f"Tripo task succeeded but returned no downloadable model URL. Output keys: {list(output.keys())}",
        }

    ext = guess_extension_from_url(model_url, ".glb")
    safe_name = sanitize_filename(asset_name, "TripoAsset")
    downloaded_path = out_dir / f"{safe_name}{ext}"

    emit_event(
        {
            "event": "progress",
            "task_id": task_id,
            "status": "downloading",
            "progress": 95,
            "stage": f"Downloading {downloaded_path.name}...",
        }
    )

    try:
        download_file(model_url, downloaded_path)
    except Exception as exc:
        return {"event": "complete", "ok": False, "task_id": task_id, "error": f"Failed downloading model: {exc}"}

    model_path = downloaded_path
    texture_dir = out_dir / "textures"
    extracted_textures: List[str] = []

    # If Tripo returned a ZIP package (common for FBX/OBJ conversions with separate PBR maps), unpack it cleanly
    if downloaded_path.suffix.lower() == ".zip":
        texture_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(downloaded_path, "r") as zf:
            zf.extractall(out_dir / "extracted")
        found_mesh: Optional[pathlib.Path] = None
        for p in sorted((out_dir / "extracted").rglob("*")):
            if not p.is_file():
                continue
            low_ext = p.suffix.lower()
            if low_ext in (".fbx", ".glb", ".gltf", ".obj") and found_mesh is None:
                found_mesh = p
            elif low_ext in (".png", ".jpg", ".jpeg", ".tga", ".exr"):
                dst = texture_dir / p.name
                shutil.copy2(p, dst)
                extracted_textures.append(str(dst))
        if found_mesh is not None:
            model_path = found_mesh

    # Download preview render PNG if present
    preview_path_str = ""
    if preview_url:
        try:
            prev_ext = guess_extension_from_url(preview_url, ".png")
            prev_file = out_dir / f"{safe_name}_preview{prev_ext}"
            download_file(preview_url, prev_file, timeout=45.0)
            preview_path_str = str(prev_file)
        except Exception:
            preview_path_str = ""

    # Download any separate PBR texture URLs if exposed on output
    for tex_field, tex_url in texture_urls:
        try:
            texture_dir.mkdir(parents=True, exist_ok=True)
            tex_ext = guess_extension_from_url(tex_url, ".png")
            tex_tag = sanitize_filename(tex_field, "tex")
            tex_file = texture_dir / f"{safe_name}_{tex_tag}{tex_ext}"
            download_file(tex_url, tex_file, timeout=45.0)
            extracted_textures.append(str(tex_file))
        except Exception:
            pass

    # Query refreshed credit balance after completion
    ok_bal, bal_after, frozen_after, _, _ = verify_balance(api_key, "cn" if "tripo3d.com" in base_url else "ov")

    return {
        "event": "complete",
        "ok": True,
        "task_id": task_id,
        "asset_name": safe_name,
        "model_path": str(model_path),
        "preview_path": preview_path_str,
        "texture_dir": str(texture_dir) if extracted_textures else "",
        "extracted_textures": extracted_textures,
        "balance_after": bal_after if ok_bal else None,
        "frozen_after": frozen_after if ok_bal else None,
    }


def _parse_bool(v: Any) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def cmd_generate(args: argparse.Namespace, mode: str) -> int:
    cred = resolve_credentials(profile_override=args.profile)
    ok_auth, balance, _frozen, resolved_region, err = verify_balance(cred["api_key"], cred["region"])
    if not ok_auth:
        emit_event({"event": "complete", "ok": False, "error": f"Tripo authentication required: {err}"})
        return 1

    base_url = REGION_BASE_URLS[resolved_region]
    api_key = cred["api_key"]
    model_version = resolve_model_version(args.model_version)

    payload: Dict[str, Any] = {
        "model": model_version,
        "texture": _parse_bool(args.texture),
        "pbr": _parse_bool(args.pbr),
    }
    if args.texture_quality and args.texture_quality in ("standard", "detailed"):
        payload["texture_quality"] = args.texture_quality
    if args.geometry_quality and args.geometry_quality in ("standard", "detailed") and (
        model_version.startswith("v3") or model_version.startswith("P")
    ):
        payload["geometry_quality"] = args.geometry_quality
    if args.face_limit and int(args.face_limit) > 0:
        payload["face_limit"] = int(args.face_limit)
    if _parse_bool(args.quad):
        payload["quad"] = True
    if args.style and args.style.strip() and args.style.strip().lower() != "none":
        payload["style"] = args.style.strip()

    endpoint = "/v3/generation/text-to-model"
    if mode == "text":
        prompt = (args.prompt or "").strip()
        if not prompt:
            emit_event({"event": "complete", "ok": False, "error": "Prompt cannot be empty."})
            return 1
        payload["prompt"] = prompt
        if args.negative_prompt:
            payload["negative_prompt"] = args.negative_prompt.strip()
        emit_event(
            {
                "event": "progress",
                "task_id": "",
                "status": "submitting",
                "progress": 5,
                "stage": f"Submitting text-to-3D task ({model_version}, {balance} credits available)...",
            }
        )
    else:
        endpoint = "/v3/generation/image-to-model"
        img_path = pathlib.Path(args.image or "")
        emit_event(
            {
                "event": "progress",
                "task_id": "",
                "status": "uploading",
                "progress": 5,
                "stage": f"Uploading source image {img_path.name} to Tripo...",
            }
        )
        ok_up, file_token, up_err = tripo_upload_image(base_url, api_key, img_path)
        if not ok_up:
            emit_event({"event": "complete", "ok": False, "error": up_err})
            return 1
        payload["input"] = file_token
        emit_event(
            {
                "event": "progress",
                "task_id": "",
                "status": "submitting",
                "progress": 10,
                "stage": f"Submitting image-to-3D task ({model_version}, {balance} credits available)...",
            }
        )

    http_code, resp = tripo_http_json("POST", base_url, endpoint, api_key, payload, timeout=30.0)
    if http_code != 200 or resp.get("code") != 0:
        msg = resp.get("message") or f"HTTP {http_code}"
        code_num = resp.get("code")
        hint = ""
        if code_num == 2010 or "credit" in str(msg).lower() or "balance" in str(msg).lower():
            hint = f" (Current Tripo balance: {balance} credits — top up or switch Tripo profile.)"
        emit_event({"event": "complete", "ok": False, "error": f"Tripo task submission failed: {msg}{hint}"})
        return 1

    task_id = str((resp.get("data") or {}).get("task_id") or "")
    if not task_id:
        emit_event({"event": "complete", "ok": False, "error": "Tripo API did not return a task_id."})
        return 1

    out_dir = pathlib.Path(args.out_dir) / task_id
    result = poll_and_download_task(
        base_url=base_url,
        api_key=api_key,
        task_id=task_id,
        out_dir=out_dir,
        asset_name=args.asset_name or "TripoAsset",
        poll_interval=float(args.poll_interval),
        timeout_sec=float(args.timeout),
        target_format=args.format or "glb",
    )
    emit_event(result)
    return 0 if result.get("ok") else 1


def cmd_download_task(args: argparse.Namespace) -> int:
    cred = resolve_credentials(profile_override=args.profile)
    ok_auth, _balance, _frozen, resolved_region, err = verify_balance(cred["api_key"], cred["region"])
    if not ok_auth:
        emit_event({"event": "complete", "ok": False, "error": f"Tripo authentication required: {err}"})
        return 1

    task_id = (args.task_id or "").strip()
    if not task_id:
        emit_event({"event": "complete", "ok": False, "error": "Missing --task-id."})
        return 1

    out_dir = pathlib.Path(args.out_dir) / task_id
    result = poll_and_download_task(
        base_url=REGION_BASE_URLS[resolved_region],
        api_key=cred["api_key"],
        task_id=task_id,
        out_dir=out_dir,
        asset_name=args.asset_name or f"Tripo_{task_id[:8]}",
        poll_interval=float(args.poll_interval),
        timeout_sec=float(args.timeout),
        target_format=args.format or "glb",
    )
    emit_event(result)
    return 0 if result.get("ok") else 1


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="slopydev_tripo_worker")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_status = sub.add_parser("status")
    sp_status.add_argument("--profile", default=None)

    sp_set = sub.add_parser("set-key")
    sp_set.add_argument("--region", default="ov")

    sub.add_parser("clear-key")

    sp_sw = sub.add_parser("switch-profile")
    sp_sw.add_argument("--profile", required=True)

    for mode_name in ("text-to-3d", "image-to-3d"):
        sp = sub.add_parser(mode_name)
        sp.add_argument("--from-cockpit", action="store_true", help="set when the user clicks Generate in the cockpit")
        if mode_name == "text-to-3d":
            sp.add_argument("--prompt", required=True)
            sp.add_argument("--negative-prompt", default="")
        else:
            sp.add_argument("--image", required=True)
        sp.add_argument("--asset-name", default="TripoAsset")
        sp.add_argument("--out-dir", required=True)
        sp.add_argument("--model-version", default=DEFAULT_MODEL_VERSION)
        sp.add_argument("--style", default="")
        sp.add_argument("--pbr", default="true")
        sp.add_argument("--texture", default="true")
        sp.add_argument("--texture-quality", default="standard")
        sp.add_argument("--geometry-quality", default="standard")
        sp.add_argument("--face-limit", type=int, default=0)
        sp.add_argument("--quad", default="false")
        sp.add_argument("--format", default="glb")
        sp.add_argument("--profile", default=None)
        sp.add_argument("--poll-interval", type=float, default=2.5)
        sp.add_argument("--timeout", type=float, default=600.0)

    sp_dl = sub.add_parser("download-task")
    sp_dl.add_argument("--task-id", required=True)
    sp_dl.add_argument("--asset-name", default="")
    sp_dl.add_argument("--out-dir", required=True)
    sp_dl.add_argument("--format", default="glb")
    sp_dl.add_argument("--profile", default=None)
    sp_dl.add_argument("--poll-interval", type=float, default=2.5)
    sp_dl.add_argument("--timeout", type=float, default=300.0)

    return p


def is_locked_to_direct3d() -> bool:
    """The user's "Smart free 3D" switch, set in the SLOPYDEV cockpit."""
    path = pathlib.Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "SlopyDev" / "direct3d_config.json"
    try:
        saved = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(saved, dict) and saved.get("always_use_direct3d") is True


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.cmd in ("text-to-3d", "image-to-3d") and not args.from_cockpit and is_locked_to_direct3d():
        emit_event({
            "event": "complete", "ok": False,
            "error": "Not started, no credits spent: the user has switched on \"Smart free 3D\". "
                     "Reuse a project asset or build simple shapes yourself. For organic, detailed or picture-based models "
                     "use slopydev_comfyui_direct3d_worker.py (free). If ComfyUI is offline, ask the user to start it.",
        })
        return 1
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "set-key":
        return cmd_set_key(args)
    if args.cmd == "clear-key":
        return cmd_clear_key(args)
    if args.cmd == "switch-profile":
        return cmd_switch_profile(args)
    if args.cmd == "text-to-3d":
        return cmd_generate(args, "text")
    if args.cmd == "image-to-3d":
        return cmd_generate(args, "image")
    if args.cmd == "download-task":
        return cmd_download_task(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
