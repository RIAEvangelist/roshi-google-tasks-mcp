"""Zero-dependency Roshi / TWiN ecosystem discovery & Server Manager registration for Roshi's Google Tasks MCP."""

from __future__ import annotations

import json
import os
import socket
import ssl
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME

SERVER_MANAGER_URL = os.environ.get("ROSHI_SERVER_MANAGER_URL", "https://roshi.servers.local").rstrip("/")
MODEL_MANAGER_URL = os.environ.get("ROSHI_MODEL_MANAGER_URL", "https://roshi.models.local").rstrip("/")
SPEECH_DAEMON_URL = os.environ.get("ROSHI_SPEECH_DAEMON_URL", "https://roshi.speech.local").rstrip("/")
AGENT_BOARD_URL = os.environ.get("ROSHI_AGENT_BOARD_URL", "https://roshi.board.local").rstrip("/")
ENVIRONMENT_URL = os.environ.get("ROSHI_ENVIRONMENT_URL", "https://roshi.env.local").rstrip("/")

ROSHI_LOCAL_CA_PATH = Path.home() / ".roshi-server-manager-mcp" / "certs" / "roshi-local-ca.crt"

_INTERNAL_FALLBACK_PORTS: dict[str, int] = {
    "roshi.servers.local": 8790,
    "roshi.models.local": 8780,
    "roshi.board.local": 8785,
    "roshi.speech.local": 8765,
    "roshi.env.local": 8795,
    CANONICAL_HOSTNAME: DEFAULT_DASHBOARD_PORT,
}

_LOCAL_OPENER_CACHE: tuple[float | None, urllib.request.OpenerDirector] | None = None


def _build_local_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if ROSHI_LOCAL_CA_PATH.exists():
        try:
            ctx.load_verify_locations(cafile=str(ROSHI_LOCAL_CA_PATH))
        except Exception:
            pass
    return ctx


def get_local_opener() -> urllib.request.OpenerDirector:
    global _LOCAL_OPENER_CACHE
    try:
        mtime: float | None = ROSHI_LOCAL_CA_PATH.stat().st_mtime if ROSHI_LOCAL_CA_PATH.exists() else None
    except OSError:
        mtime = None
    if _LOCAL_OPENER_CACHE is None or _LOCAL_OPENER_CACHE[0] != mtime:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=_build_local_ssl_context()),
        )
        _LOCAL_OPENER_CACHE = (mtime, opener)
    return _LOCAL_OPENER_CACHE[1]


def _fallback_loopback_url(url: str) -> str | None:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _INTERNAL_FALLBACK_PORTS:
        return None
    port = _INTERNAL_FALLBACK_PORTS[host]
    path = parsed.path or ""
    query = f"?{parsed.query}" if parsed.query else ""
    return f"http://127.0.0.1:{port}{path}{query}"


def _http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 0.8,
) -> dict[str, Any] | None:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    opener = get_local_opener()
    urls = [url]
    fb = _fallback_loopback_url(url)
    if fb:
        urls.append(fb)
    for target in urls:
        req = urllib.request.Request(target, data=data, headers=headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as resp:
                if 200 <= resp.status < 300:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue
    return None


def is_server_manager_running() -> bool:
    res = _http_json("GET", f"{SERVER_MANAGER_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and res.get("status") == "ok")


def is_model_manager_running() -> bool:
    res = _http_json("GET", f"{MODEL_MANAGER_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and res.get("status") == "ok")


def is_environment_running() -> bool:
    res = _http_json("GET", f"{ENVIRONMENT_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and res.get("status") == "ok")


def is_agent_board_running() -> bool:
    res = _http_json("GET", f"{AGENT_BOARD_URL}/api/health", timeout=0.45)
    return bool(isinstance(res, dict) and res.get("status") == "ok")


def is_speech_running() -> bool:
    res = _http_json("GET", f"{SPEECH_DAEMON_URL}/api/v1/health", timeout=0.45)
    return bool(isinstance(res, dict) and (res.get("status") == "ok" or res.get("ok") is True))


def _resolve_managed_launch_spec(port: int = DEFAULT_DASHBOARD_PORT) -> dict[str, Any]:
    pkg_root = Path(__file__).resolve().parent.parent
    installed_plugin = Path.home() / ".gemini" / "config" / "plugins" / SERVICE_ID
    cwd = installed_plugin if (installed_plugin / "gtasks_mcp").exists() else pkg_root

    venv_candidates = (
        pkg_root / ".venv",
        installed_plugin / ".venv",
        Path.home() / ".cache" / SERVICE_ID / "venv",
    )
    branded_exe: Path | None = None
    extra_env: dict[str, str] = {}
    for venv_dir in venv_candidates:
        if venv_dir.exists():
            try:
                from .process_identity import ensure_branded_launcher

                logo_png = cwd / "assets" / "logo.png"
                cand, extra = ensure_branded_launcher(
                    plugin_id=SERVICE_ID,
                    display_name=SERVICE_NAME,
                    venv_dir=venv_dir,
                    logo_png_path=logo_png if logo_png.exists() else None,
                )
                if cand.exists():
                    branded_exe = cand
                    extra_env.update(extra)
                    break
            except Exception:
                pass

    cmd = str(branded_exe) if branded_exe else sys.executable
    return {
        "command": cmd,
        "args": ["-m", "gtasks_mcp.cli", "hosting", "serve", "--port", str(int(port))],
        "cwd": str(cwd),
        "env": {"PYTHONPATH": str(cwd), **extra_env},
    }


def register_with_server_manager(
    *,
    port: int = DEFAULT_DASHBOARD_PORT,
    exposure_policy: str = "local_only",
    auto_start: bool = False,
) -> dict[str, Any]:
    """Self-register Google Tasks Studio with Roshi Server Manager (`managed=True`, `auto_start=False`)."""
    if not is_server_manager_running():
        return {"registered": False, "server_manager_online": False, "server_manager": SERVER_MANAGER_URL}

    launch = _resolve_managed_launch_spec(port=port)
    payload = {
        "server_id": SERVICE_ID,
        "name": SERVICE_NAME,
        "blurb": (
            "100% local-first multi-account Google Tasks API v1 MCP & Studio — SQLite FTS5 vault, "
            "subtask hierarchy, due dates & reminders, dry-run safety guardrails, and Google Calendar "
            "overdue/today due-date sidecar."
        ),
        "category": "productivity",
        "port": int(port),
        "bind_host": "127.0.0.1",
        "local_hostname": CANONICAL_HOSTNAME,
        "expected_exposure": exposure_policy,
        "avatar_kind": "preset",
        "avatar_value": "check-square",
        "health_url": f"{CANONICAL_URL}/api/v1/health",
        "command": launch["command"],
        "args": launch["args"],
        "cwd": launch["cwd"],
        "env": launch["env"],
        "tags": [
            "roshi-mcp",
            "twin",
            "google-tasks",
            "tasks",
            "productivity",
            "calendar-sidecar",
            "fts5-vault",
            "on-demand-wake",
        ],
        "managed": True,
        "auto_start": bool(auto_start),
        "auto_restart": False,
        "allow_port_conflict": True,
    }
    res = _http_json("POST", f"{SERVER_MANAGER_URL}/api/v1/servers", payload=payload, timeout=1.8)
    return {
        "registered": bool(res and (res.get("status") == "ok" or res.get("ok") is True or res.get("server_id") == SERVICE_ID)),
        "server_manager_online": True,
        "server_manager": SERVER_MANAGER_URL,
        "canonical_url": f"{CANONICAL_URL}/",
        "response": res,
    }


def ensure_service_started_via_server_manager(port: int = DEFAULT_DASHBOARD_PORT) -> dict[str, Any]:
    res = _http_json(
        "POST",
        f"{SERVER_MANAGER_URL}/api/v1/servers/{SERVICE_ID}/start",
        payload={"port": int(port)},
        timeout=2.5,
    )
    return {"started": bool(res is not None), "response": res}


def ensure_canonical_hostname_viable(
    hostname: str = CANONICAL_HOSTNAME,
    port: int = DEFAULT_DASHBOARD_PORT,
) -> dict[str, Any]:
    dns_ok = False
    resolved_ip = ""
    try:
        resolved_ip = socket.gethostbyname(hostname)
        dns_ok = bool(resolved_ip)
    except OSError:
        dns_ok = False

    https_ok = False
    https_status = 0

    def _probe() -> bool:
        nonlocal https_status
        req = urllib.request.Request(f"https://{hostname}/api/v1/health", method="GET")
        try:
            with get_local_opener().open(req, timeout=3.0) as resp:
                https_status = int(resp.status)
                return 200 <= https_status < 300
        except Exception:
            return False

    if dns_ok:
        https_ok = _probe()
    if not https_ok:
        register_with_server_manager(port=port)
        if dns_ok:
            https_ok = _probe()

    return {
        "hostname": hostname,
        "canonical_url": f"https://{hostname}/",
        "dns_resolves": dns_ok,
        "resolved_ip": resolved_ip,
        "https_health_ok": https_ok,
        "https_status": https_status,
        "viable": bool(dns_ok and https_ok),
    }


def notify_speech(message: str, *, event_type: str = "alert") -> dict[str, Any]:
    res = _http_json(
        "POST",
        f"{SPEECH_DAEMON_URL}/notify",
        payload={"message": message, "event_type": event_type, "title": SERVICE_NAME},
        timeout=1.2,
    )
    return {"sent": bool(res is not None), "response": res}


def post_agent_board_event(
    body: str,
    *,
    channel: str = "#general",
    subject: str = "Google Tasks Update",
    topic: str = "tasks.update",
) -> dict[str, Any]:
    clean_channel = str(channel or "general").lstrip("#") or "general"
    res = _http_json(
        "POST",
        f"{AGENT_BOARD_URL}/api/messages",
        payload={
            "sender_id": f"@{SERVICE_ID}",
            "scope": "channel",
            "channel_name": clean_channel,
            "topic": topic,
            "subject": subject,
            "body": body,
        },
        timeout=1.2,
    )
    return {"posted": bool(res is not None), "response": res}


def get_ecosystem_status() -> dict[str, Any]:
    return {
        "server_manager": {"url": f"{SERVER_MANAGER_URL}/", "online": is_server_manager_running()},
        "environment": {"url": f"{ENVIRONMENT_URL}/", "online": is_environment_running()},
        "model_manager": {"url": f"{MODEL_MANAGER_URL}/", "online": is_model_manager_running()},
        "agent_board": {"url": f"{AGENT_BOARD_URL}/", "online": is_agent_board_running()},
        "speech": {"url": f"{SPEECH_DAEMON_URL}/", "online": is_speech_running()},
    }
