#!/usr/bin/env python3
"""
Encrypted Runtime Configuration Loader for Weekday Market Morning Briefing.

Priority order (zero hardcoded feed URLs in tracked source code):
1. `BRIEFING_CONFIG_JSON` environment variable (GitHub Actions Encrypted Secret;
   accepts raw JSON or standard base64-encoded JSON).
2. Local Windows DPAPI-encrypted vault file (`.briefing_config.dpapi`), encrypted
   with the current Windows user's logon credentials via Win32 `CryptProtectData`.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import json
import os
import sys
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DPAPI_VAULT_PATH = BASE_DIR / ".briefing_config.dpapi"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def dpapi_encrypt(plaintext: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI encryption is only supported on Windows hosts.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    in_blob = _DATA_BLOB(len(plaintext), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "BriefingConfig",
        None,
        None,
        None,
        0x01,  # CRYPTPROTECT_UI_FORBIDDEN
        ctypes.byref(out_blob),
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_decrypt(ciphertext: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Windows DPAPI decryption is only supported on Windows hosts.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    in_blob = _DATA_BLOB(len(ciphertext), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0x01,  # CRYPTPROTECT_UI_FORBIDDEN
        ctypes.byref(out_blob),
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def save_dpapi_config(config: dict[str, Any], vault_path: Path = DPAPI_VAULT_PATH) -> None:
    raw = json.dumps(config, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    enc = dpapi_encrypt(raw)
    vault_path.write_bytes(base64.b64encode(enc))


def _parse_config_str(raw_str: str) -> dict[str, Any]:
    s = raw_str.strip()
    if not s:
        raise ValueError("Empty BRIEFING_CONFIG_JSON value.")
    if s.startswith("{"):
        return json.loads(s)
    decoded = base64.b64decode(s).decode("utf-8")
    return json.loads(decoded)


def load_runtime_config(vault_path: Path = DPAPI_VAULT_PATH) -> dict[str, Any]:
    env_val = os.environ.get("BRIEFING_CONFIG_JSON", "").strip()
    if env_val:
        cfg = _parse_config_str(env_val)
        if not isinstance(cfg, dict):
            raise ValueError("BRIEFING_CONFIG_JSON must decode to a JSON object.")
        return cfg

    if os.name == "nt" and vault_path.exists():
        enc_b64 = vault_path.read_bytes().strip()
        raw = dpapi_decrypt(base64.b64decode(enc_b64))
        cfg = json.loads(raw.decode("utf-8"))
        if not isinstance(cfg, dict):
            raise ValueError("DPAPI config vault must decode to a JSON object.")
        return cfg

    raise RuntimeError(
        "Encrypted runtime config unavailable: set BRIEFING_CONFIG_JSON secret or seal local .briefing_config.dpapi vault."
    )


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sample = {"retention_days": 30, "test": True}
        b64 = base64.b64encode(json.dumps(sample).encode("utf-8")).decode("ascii")
        parsed = _parse_config_str(b64)
        assert parsed == sample
        if os.name == "nt":
            ct = dpapi_encrypt(b'{"dpapi":true}')
            assert json.loads(dpapi_decrypt(ct).decode("utf-8")) == {"dpapi": True}
        print("Config loader self-test PASSED")
