"""OS-native Zero-PII storage root & atomic JSON config store for Roshi's Google Tasks MCP.

Canonical runtime storage (strictly outside source repositories):
  - Windows: %LOCALAPPDATA%\\TWiN\\Roshi-MCP\\tasks\\
  - macOS:   ~/Library/Application Support/TWiN/Roshi-MCP/tasks/
  - Linux:   ${XDG_DATA_HOME:-~/.local/share}/TWiN/Roshi-MCP/tasks/

Overridable via ROSHI_GOOGLE_TASKS_HOME or TWIN_ROSHI_HOME.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import platform
import tempfile
from pathlib import Path
from typing import Any

from . import STORAGE_SUBDIR


def get_storage_root() -> Path:
    """Return the OS-native per-MCP storage root (`TWiN/Roshi-MCP/tasks`)."""
    explicit = os.environ.get("ROSHI_GOOGLE_TASKS_HOME", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()

    twin_home = os.environ.get("TWIN_ROSHI_HOME", "").strip()
    if twin_home:
        return Path(twin_home).expanduser().resolve() / STORAGE_SUBDIR

    system = platform.system().lower()
    if system == "windows":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "TWiN" / "Roshi-MCP" / STORAGE_SUBDIR
    if system == "darwin":
        return Path.home() / "Library" / "Application Support" / "TWiN" / "Roshi-MCP" / STORAGE_SUBDIR
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "TWiN" / "Roshi-MCP" / STORAGE_SUBDIR


def get_shared_root() -> Path:
    """Return the cross-MCP shared data root (`TWiN/Roshi-MCP/shared`)."""
    return get_storage_root().parent / "shared"


def tighten_file_permissions(path: Path, mode: int = 0o600) -> None:
    if os.name != "nt":
        try:
            os.chmod(path, mode)
        except OSError:
            pass


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def get_state_dir(root: Path | None = None) -> Path:
    return ensure_private_dir((root or get_storage_root()) / "state")


def get_tokens_dir(state_dir: Path | None = None) -> Path:
    return ensure_private_dir((state_dir or get_state_dir()) / "tokens")


def get_vault_dir(root: Path | None = None) -> Path:
    return ensure_private_dir((root or get_storage_root()) / "vault")


def get_vault_db_path(root: Path | None = None) -> Path:
    return get_vault_dir(root) / "tasks.db"


def get_exports_dir(root: Path | None = None) -> Path:
    return ensure_private_dir((root or get_storage_root()) / "exports")


def get_logs_dir(root: Path | None = None) -> Path:
    return ensure_private_dir((root or get_storage_root()) / "logs")


def atomic_write_json(path: Path, data: Any, *, indent: int = 2, mode: int = 0o600) -> None:
    ensure_private_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=indent, ensure_ascii=False)
            fh.write("\n")
        tighten_file_permissions(tmp_path, mode=mode)
        tmp_path.replace(path)
        tighten_file_permissions(path, mode=mode)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def config_path(state_dir: Path | None = None) -> Path:
    return ensure_private_dir(state_dir or get_state_dir()) / "config.json"


DEFAULT_CONFIG: dict[str, Any] = {
    "default_account": "",
    "timezone": "local",
    "working_hours_start": "09:00",
    "working_hours_end": "17:00",
    "default_focus_block_minutes": 30,
    "calendar_sidecar_enabled": True,
    "notify_speech_on_sync": False,
    "post_agent_board_events": False,
    "updated_at": "",
}


def load_config(state_dir: Path | None = None) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    p = config_path(state_dir)
    if p.is_file():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    return cfg


def save_config(updates: dict[str, Any], state_dir: Path | None = None) -> dict[str, Any]:
    cfg = load_config(state_dir)
    for k, v in updates.items():
        if k in DEFAULT_CONFIG and v is not None:
            cfg[k] = v
    cfg["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    atomic_write_json(config_path(state_dir), cfg)
    return cfg


def get_public_config(state_dir: Path | None = None) -> dict[str, Any]:
    cfg = load_config(state_dir)
    return {
        "storage_root": str(get_storage_root()),
        "state_dir": str(state_dir or get_state_dir()),
        "default_account": cfg.get("default_account") or "",
        "timezone": cfg.get("timezone") or "local",
        "working_hours_start": cfg.get("working_hours_start") or "09:00",
        "working_hours_end": cfg.get("working_hours_end") or "17:00",
        "default_focus_block_minutes": int(cfg.get("default_focus_block_minutes") or 30),
        "calendar_sidecar_enabled": bool(cfg.get("calendar_sidecar_enabled", True)),
        "notify_speech_on_sync": bool(cfg.get("notify_speech_on_sync", False)),
        "post_agent_board_events": bool(cfg.get("post_agent_board_events", False)),
        "updated_at": cfg.get("updated_at") or "",
    }
