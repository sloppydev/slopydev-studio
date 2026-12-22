#!/usr/bin/env python3
"""Repo CLI wrapper for SLOPYDEV Global Agent Error Log & Nature-Aware Digest Compiler.

Usage (from workspace root):
  python _tools/error_digest.py harvest --compile --out-md runs/error_digest.md
  python _tools/error_digest.py digest --markdown
  python _tools/error_digest.py mark-solved --sig <sig_id> --note "Fixed in ..." --fixed-in 2.3.0
  python _tools/error_digest.py reopen --sig <sig_id>
"""
from __future__ import annotations

import pathlib
import sys

BRIDGE_DIR = pathlib.Path(__file__).resolve().parent.parent / "Plugins" / "InfHeartUnreal" / "Content" / "Bridge"
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import slopydev_error_log  # noqa: E402

if __name__ == "__main__":
    sys.exit(slopydev_error_log.main())
