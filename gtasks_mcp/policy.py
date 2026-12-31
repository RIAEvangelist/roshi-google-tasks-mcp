"""Lockable Local Privacy Policy & Redaction Engine for Roshi's Google Tasks MCP.

Supports:
- Ignored accounts and ignored task lists (by ID or case-insensitive title substring)
- Custom regex redaction patterns (plus built-in optional sensitive-pattern redaction)
- CLI-lockable policy (`locked: true` with SHA-256 lock hash) so AI agents cannot weaken
  user-configured privacy boundaries (`PolicyLockedError` / `PolicyViolationError`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .config import atomic_write_json, ensure_private_dir, get_state_dir


class PolicyLockedError(PermissionError):
    """Raised when attempting to modify a CLI-locked privacy policy from an MCP tool."""


class PolicyViolationError(PermissionError):
    """Raised when an operation targets an ignored account or task list."""


DEFAULT_REDACTION_PATTERNS: list[dict[str, str]] = [
    {"name": "ssn", "pattern": r"\b\d{3}-\d{2}-\d{4}\b", "replacement": "[REDACTED-SSN]"},
    {"name": "credit_card", "pattern": r"\b(?:\d[ -]*?){13,16}\b", "replacement": "[REDACTED-CARD]"},
    {"name": "bearer_token", "pattern": r"(?i)\b(?:bearer|ya29\.|1//)[A-Za-z0-9._\-+/=]{12,}\b", "replacement": "[REDACTED-TOKEN]"},
]


def policy_path(state_dir: Path | None = None) -> Path:
    return ensure_private_dir(state_dir or get_state_dir()) / "privacy_policy.json"


def _default_policy() -> dict[str, Any]:
    return {
        "locked": False,
        "lock_hash": "",
        "ignored_accounts": [],
        "ignored_tasklist_ids": [],
        "ignored_tasklist_titles": [],
        "enable_default_redactions": True,
        "custom_redactions": [],
        "updated_at": "",
    }


def load_policy(state_dir: Path | None = None) -> dict[str, Any]:
    pol = _default_policy()
    p = policy_path(state_dir)
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                pol.update(raw)
        except Exception:
            pass
    return pol


def save_policy(pol: dict[str, Any], state_dir: Path | None = None, *, allow_locked: bool = False) -> dict[str, Any]:
    existing = load_policy(state_dir)
    if existing.get("locked") and not allow_locked:
        raise PolicyLockedError(
            "Privacy policy is CLI-locked. Only the local user may unlock or modify it via `roshi-tasks-cli privacy unlock`."
        )
    out = _default_policy()
    out.update(pol)
    out["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    atomic_write_json(policy_path(state_dir), out, mode=0o600)
    return out


def lock_policy(passphrase: str, state_dir: Path | None = None) -> dict[str, Any]:
    clean = (passphrase or "").strip()
    if len(clean) < 4:
        raise ValueError("Lock passphrase must be at least 4 characters.")
    pol = load_policy(state_dir)
    pol["locked"] = True
    pol["lock_hash"] = hashlib.sha256(clean.encode("utf-8")).hexdigest()
    return save_policy(pol, state_dir, allow_locked=True)


def unlock_policy(passphrase: str, state_dir: Path | None = None) -> dict[str, Any]:
    pol = load_policy(state_dir)
    if not pol.get("locked"):
        return pol
    digest = hashlib.sha256((passphrase or "").strip().encode("utf-8")).hexdigest()
    if digest != str(pol.get("lock_hash") or ""):
        raise PolicyLockedError("Invalid privacy policy unlock passphrase.")
    pol["locked"] = False
    pol["lock_hash"] = ""
    return save_policy(pol, state_dir, allow_locked=True)


def is_account_ignored(account_id: str, policy: dict[str, Any]) -> bool:
    needle = (account_id or "").strip().lower()
    if not needle:
        return False
    ignored = {str(x).strip().lower() for x in (policy.get("ignored_accounts") or []) if str(x).strip()}
    return needle in ignored


def is_tasklist_ignored(tasklist_id: str, title: str, policy: dict[str, Any]) -> bool:
    tid = (tasklist_id or "").strip()
    t_low = (title or "").strip().lower()
    ignored_ids = {str(x).strip() for x in (policy.get("ignored_tasklist_ids") or []) if str(x).strip()}
    if tid and tid in ignored_ids:
        return True
    for pat in policy.get("ignored_tasklist_titles") or []:
        p = str(pat).strip().lower()
        if p and p in t_low:
            return True
    return False


def assert_allowed(
    *,
    account_id: str = "",
    tasklist_id: str = "",
    tasklist_title: str = "",
    state_dir: Path | None = None,
) -> None:
    pol = load_policy(state_dir)
    if account_id and is_account_ignored(account_id, pol):
        raise PolicyViolationError(f"Account '{account_id}' is blocked by the local privacy policy.")
    if (tasklist_id or tasklist_title) and is_tasklist_ignored(tasklist_id, tasklist_title, pol):
        raise PolicyViolationError("Target task list is blocked by the local privacy policy.")


def redact_text(text: str, policy: dict[str, Any] | None = None, *, state_dir: Path | None = None) -> str:
    if not text:
        return ""
    pol = policy if policy is not None else load_policy(state_dir)
    out = str(text)
    rules: list[dict[str, str]] = []
    if pol.get("enable_default_redactions", True):
        rules.extend(DEFAULT_REDACTION_PATTERNS)
    for item in pol.get("custom_redactions") or []:
        if isinstance(item, dict) and item.get("pattern"):
            rules.append(
                {
                    "name": str(item.get("name") or "custom"),
                    "pattern": str(item["pattern"]),
                    "replacement": str(item.get("replacement") or "[REDACTED]"),
                }
            )
    for r in rules:
        try:
            out = re.sub(r["pattern"], r["replacement"], out)
        except re.error:
            continue
    return out


def sanitize_task_dict(task: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    out = dict(task)
    if out.get("title"):
        out["title"] = redact_text(str(out["title"]), policy)
    if out.get("notes"):
        out["notes"] = redact_text(str(out["notes"]), policy)
    return out


def public_policy_summary(state_dir: Path | None = None) -> dict[str, Any]:
    pol = load_policy(state_dir)
    return {
        "locked": bool(pol.get("locked")),
        "ignored_accounts_count": len(pol.get("ignored_accounts") or []),
        "ignored_tasklist_ids_count": len(pol.get("ignored_tasklist_ids") or []),
        "ignored_tasklist_titles_count": len(pol.get("ignored_tasklist_titles") or []),
        "enable_default_redactions": bool(pol.get("enable_default_redactions", True)),
        "custom_redactions_count": len(pol.get("custom_redactions") or []),
        "updated_at": pol.get("updated_at") or "",
    }
