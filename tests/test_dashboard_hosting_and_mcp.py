"""End-to-end tests for Studio Dashboard HTTP API, Intranet LAN QR, CLI, MCP tools, and Zero-PII repo hygiene."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import httpx
import pytest

from gtasks_mcp import CANONICAL_HOSTNAME, DEFAULT_DASHBOARD_PORT, SERVICE_ID
from gtasks_mcp.auth import AuthManager
from gtasks_mcp.cli import main as cli_main
from gtasks_mcp.dashboard import create_dashboard_server
from gtasks_mcp.service import TasksService
from gtasks_mcp.vault import TasksVault

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_studio_dashboard_http_and_lan_qr_flow(tmp_path: Path) -> None:
    sdir = tmp_path / "state"
    auth = AuthManager(state_dir=sdir)
    auth.register_account(email="studio@offline.local", label="Studio Local", mode="local", set_default=True)
    vault = TasksVault(db_path=tmp_path / "vault" / "tasks.db")
    svc = TasksService(state_dir=sdir, vault=vault, auth=auth)

    srv, port = create_dashboard_server(port=0, service=svc)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    try:
        # HTML Studio controls + Zen Mokugyo loader + canonical PWA origin guard
        r_html = httpx.get(f"{base}/", timeout=5.0)
        assert r_html.status_code == 200
        html = r_html.text
        for marker in (
            "splitLeft",
            "splitRight",
            "toggleTheater",
            "toggleFullscreen",
            "mokugyoLoader",
            "/assets/mokugyo.png",
            "/assets/mokugyo-mallet.png",
            "CANONICAL_HOST = 'roshi.tasks.local'",
        ):
            assert marker in html, f"Missing Studio UI marker: {marker}"

        # PWA manifest, service worker, and assets
        assert httpx.get(f"{base}/manifest.webmanifest", timeout=5.0).json()["short_name"] == "Roshi Tasks"
        assert "fetch(event.request)" in httpx.get(f"{base}/sw.js", timeout=5.0).text
        assert httpx.get(f"{base}/assets/logo.png", timeout=5.0).status_code == 200
        assert httpx.get(f"{base}/assets/mokugyo.png", timeout=5.0).status_code == 200

        # Health & Doctor
        assert httpx.get(f"{base}/api/v1/health", timeout=5.0).json()["service_id"] == SERVICE_ID
        doc = httpx.get(f"{base}/api/v1/doctor", timeout=5.0).json()
        assert doc["canonical_url"] == f"https://{CANONICAL_HOSTNAME}/"

        # Dry-run create -> confirmed create -> search -> sidecar -> export
        c_dry = httpx.post(
            f"{base}/api/v1/tasks/create",
            json={"title": "Verify Studio API", "due_date": "2026-12-28", "dry_run": True},
            timeout=5.0,
        ).json()
        assert c_dry["dry_run"] is True

        c_ok = httpx.post(
            f"{base}/api/v1/tasks/create",
            json={"title": "Verify Studio API", "due_date": "2026-12-28", "dry_run": False, "confirm": True},
            timeout=5.0,
        ).json()
        assert c_ok["ok"] is True and c_ok["dry_run"] is False

        srch = httpx.get(f"{base}/api/v1/tasks/search?q=Studio", timeout=5.0).json()
        assert srch["count"] == 1

        sc = httpx.get(f"{base}/api/v1/calendar-sidecar?date=2026-12-28", timeout=5.0).json()
        assert sc["ok"] is True and sc["dry_run_only"] is True

        # Local-Only default -> Enable Intranet -> Offline SVG QR share -> Disable Intranet
        h0 = httpx.get(f"{base}/api/v1/hosting", timeout=5.0).json()
        assert h0["mode"] == "local_only"

        h1 = httpx.post(f"{base}/api/v1/hosting", json={"action": "enable_intranet"}, timeout=5.0).json()
        assert h1["mode"] == "intranet" and h1["token_configured"] is True

        sh = httpx.get(f"{base}/api/v1/hosting/share", timeout=5.0).json()
        assert sh["intranet_enabled"] is True
        assert "<svg" in sh["qr_svg"]

        h2 = httpx.post(f"{base}/api/v1/hosting", json={"action": "disable_intranet"}, timeout=5.0).json()
        assert h2["mode"] == "local_only"
    finally:
        srv.shutdown()
        srv.server_close()


def test_cli_smoke_and_mcp_server_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("ROSHI_GOOGLE_TASKS_HOME", str(tmp_path / "tasks_home"))
    assert cli_main(["doctor"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["service_id"] == SERVICE_ID
    assert out["canonical_url"] == "https://roshi.tasks.local/"

    assert cli_main(["accounts", "add-local", "--email", "cli@offline.local", "--label", "CLI Local"]) == 0
    capsys.readouterr()
    assert cli_main(["create", "CLI Dry Run Item"]) == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["dry_run"] is True

    assert cli_main(["create", "CLI Confirmed Item", "--confirm"]) == 0
    ok_out = json.loads(capsys.readouterr().out)
    assert ok_out["dry_run"] is False and ok_out["task"]["title"] == "CLI Confirmed Item"

    # Verify FastMCP server registers all core tools cleanly
    from gtasks_mcp import server as mcp_server

    assert mcp_server.mcp is not None
    assert callable(mcp_server.tasks_doctor)
    assert callable(mcp_server.calendar_due_sidecar)


def test_ecosystem_manifests_and_zero_pii_hygiene() -> None:
    plugin = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["name"] == SERVICE_ID
    assert plugin["daemon"]["port"] == DEFAULT_DASHBOARD_PORT == 8828
    assert plugin["daemon"]["hostname"] == "roshi.tasks.local"

    mcp_cfg = json.loads((REPO_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
    assert mcp_cfg["roshi_ecosystem"]["auto_start"] is False
    assert mcp_cfg["roshi_ecosystem"]["exposure"] == "local_only"
    assert mcp_cfg["roshi_ecosystem"]["canonical_url"] == "https://roshi.tasks.local/"

    # Zero-PII scan across repository source/docs/manifests (no private emails or OS user paths)
    forbidden_patterns = [
        re.compile(r"C:\\Users\\[A-Za-z0-9_.-]+", re.IGNORECASE),
        re.compile(r"/(?:Users|home)/[A-Za-z0-9_.-]+/", re.IGNORECASE),
        re.compile(r"[A-Za-z0-9._%+-]+@(?:gmail|yahoo|outlook|hotmail|icloud)\.com", re.IGNORECASE),
    ]
    scan_exts = {".py", ".md", ".json", ".html", ".css", ".toml", ".yml"}
    ignored_dirs = {".git", "__pycache__", ".pytest_cache", "site-packages", "node_modules", "dist", "build"}
    for path in REPO_ROOT.rglob("*"):
        if any(
            part in ignored_dirs or part.startswith((".venv", "venv"))
            for part in path.parts
        ):
            continue
        if any((parent / "pyvenv.cfg").exists() for parent in path.parents if REPO_ROOT in parent.parents or parent == REPO_ROOT):
            continue
        if path.is_file() and path.suffix.lower() in scan_exts:
            if path.name == "test_dashboard_hosting_and_mcp.py":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            assert "\u2014" not in text, f"Forbidden em dash (U+2014) found in {path}"
            for pat in forbidden_patterns:
                assert not pat.search(text), f"Forbidden PII/path pattern {pat.pattern!r} found in {path}"
