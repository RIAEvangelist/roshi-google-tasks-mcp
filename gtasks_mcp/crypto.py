"""Local secret encryption for Roshi's Google Tasks MCP OAuth client secrets & tokens.

Uses native Windows DPAPI (`CryptProtectData` / `CryptUnprotectData` via stdlib `ctypes`)
on Windows so credentials are cryptographically bound to the current OS user profile with
zero third-party dependencies. On macOS/Linux (or when DPAPI is unavailable), uses
authenticated PBKDF2-HMAC-SHA256 + HMAC-SHA256 stream encryption backed by an owner-only
(`0600`) machine key under `<state_dir>/.vault_key`.

SECURITY CONTRACT:
- Never log, print, or include decrypted tokens or client secrets in exceptions or return dicts.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any

from .config import atomic_write_json, ensure_private_dir, get_state_dir, tighten_file_permissions

_ENTROPY = b"roshi-google-tasks-mcp-v1"
_MAC_DOMAIN = b"gtasks-v1"


class SecretCryptoError(RuntimeError):
    """Raised when encrypting or decrypting local OAuth secrets fails."""


if sys.platform == "win32":

    class _DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", ctypes.c_uint32),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    _crypt32 = ctypes.windll.crypt32
    _kernel32 = ctypes.windll.kernel32
    _crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_wchar_p,
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptProtectData.restype = ctypes.c_bool
    _crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_DATA_BLOB),
    ]
    _crypt32.CryptUnprotectData.restype = ctypes.c_bool
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p


def _dpapi_protect(plaintext: bytes, entropy: bytes = _ENTROPY) -> bytes:
    if sys.platform != "win32":
        raise SecretCryptoError("DPAPI is only available on Windows")
    in_buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = _DATA_BLOB(len(plaintext), in_buf)
    ent_blob = _DATA_BLOB(len(entropy), ent_buf)
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "roshi-google-tasks-mcp",
        ctypes.byref(ent_blob),
        None,
        None,
        0x01,  # CRYPTPROTECT_UI_FORBIDDEN
        ctypes.byref(out_blob),
    )
    if not ok:
        raise SecretCryptoError("Windows DPAPI CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(ciphertext: bytes, entropy: bytes = _ENTROPY) -> bytes:
    if sys.platform != "win32":
        raise SecretCryptoError("DPAPI is only available on Windows")
    in_buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = _DATA_BLOB(len(ciphertext), in_buf)
    ent_blob = _DATA_BLOB(len(entropy), ent_buf)
    out_blob = _DATA_BLOB()
    ok = _crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        ctypes.byref(ent_blob),
        None,
        None,
        0x01,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise SecretCryptoError("Windows DPAPI CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        _kernel32.LocalFree(out_blob.pbData)


def _load_or_create_master_key(state_dir: Path) -> bytes:
    ensure_private_dir(state_dir)
    key_path = state_dir / ".vault_key"
    if key_path.exists():
        raw = key_path.read_text(encoding="utf-8").strip()
        try:
            key = base64.urlsafe_b64decode(raw.encode("ascii"))
            if len(key) == 32:
                return key
        except Exception as exc:
            raise SecretCryptoError("Corrupt local vault key") from exc
    key = secrets.token_bytes(32)
    key_path.write_text(base64.urlsafe_b64encode(key).decode("ascii") + "\n", encoding="utf-8")
    tighten_file_permissions(key_path)
    return key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def _hmac_stream_encrypt(plaintext: bytes, master_key: bytes) -> dict[str, str]:
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    derived = hashlib.pbkdf2_hmac("sha256", master_key, salt, 120_000, dklen=64)
    enc_key, mac_key = derived[:32], derived[32:]
    stream = _keystream(enc_key, nonce, len(plaintext))
    ct = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, _MAC_DOMAIN + salt + nonce + ct, hashlib.sha256).digest()
    return {
        "scheme": "hmac-ctr-sha256-v1",
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
        "tag": base64.b64encode(tag).decode("ascii"),
    }


def _hmac_stream_decrypt(envelope: dict[str, str], master_key: bytes) -> bytes:
    salt = base64.b64decode(envelope["salt"])
    nonce = base64.b64decode(envelope["nonce"])
    ct = base64.b64decode(envelope["ct"])
    tag = base64.b64decode(envelope["tag"])
    derived = hashlib.pbkdf2_hmac("sha256", master_key, salt, 120_000, dklen=64)
    enc_key, mac_key = derived[:32], derived[32:]
    expected = hmac.new(mac_key, _MAC_DOMAIN + salt + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise SecretCryptoError("Secret authentication tag mismatch")
    stream = _keystream(enc_key, nonce, len(ct))
    return bytes(a ^ b for a, b in zip(ct, stream))


def active_crypto_backend() -> str:
    if sys.platform == "win32" and not os.environ.get("ROSHI_FORCE_PORTABLE_CRYPTO"):
        return "windows-dpapi"
    return "hmac-ctr-sha256-v1"


def write_encrypted_json(path: Path, data: dict[str, Any], *, state_dir: Path | None = None) -> None:
    sdir = ensure_private_dir(state_dir or get_state_dir())
    plaintext = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if active_crypto_backend() == "windows-dpapi":
        blob = _dpapi_protect(plaintext)
        envelope: dict[str, Any] = {
            "encrypted": True,
            "scheme": "windows-dpapi-v1",
            "data": base64.b64encode(blob).decode("ascii"),
        }
    else:
        master = _load_or_create_master_key(sdir)
        inner = _hmac_stream_encrypt(plaintext, master)
        envelope = {"encrypted": True, **inner}
    atomic_write_json(path, envelope, indent=2, mode=0o600)


def read_encrypted_json(path: Path, *, state_dir: Path | None = None) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return None
    if not raw.get("encrypted"):
        return raw
    scheme = str(raw.get("scheme") or "")
    if scheme == "windows-dpapi-v1":
        blob = base64.b64decode(raw["data"])
        plaintext = _dpapi_unprotect(blob)
        return json.loads(plaintext.decode("utf-8"))
    if scheme == "hmac-ctr-sha256-v1":
        sdir = ensure_private_dir(state_dir or get_state_dir())
        master = _load_or_create_master_key(sdir)
        plaintext = _hmac_stream_decrypt(raw, master)
        return json.loads(plaintext.decode("utf-8"))
    raise SecretCryptoError(f"Unsupported secret encryption scheme: {scheme}")
