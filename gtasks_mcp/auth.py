"""Multi-account Google Tasks API v1 OAuth 2.0 (PKCE + loopback) manager.

SECURITY CONTRACT:
- Never return OAuth access tokens, refresh tokens, or client secrets in tool outputs,
  CLI stdout, exception messages, or logs.
- All secrets live encrypted via `crypto.py` (Windows DPAPI or PBKDF2-HMAC-SHA256) under
  `<storage_root>/state/tokens/`.
- Supports any number of Google accounts simultaneously, with default-account selection
  and `ROSHI_ACCOUNT` / `AGY_ACCOUNT` / `GTASKS_ACCESS_TOKEN` environment overrides.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import http.server
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any

import httpx

from .config import atomic_write_json, get_state_dir, get_tokens_dir, load_config, save_config
from .crypto import active_crypto_backend, read_encrypted_json, write_encrypted_json

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

TASKS_READWRITE_SCOPE = "https://www.googleapis.com/auth/tasks"
TASKS_READONLY_SCOPE = "https://www.googleapis.com/auth/tasks.readonly"
USERINFO_EMAIL_SCOPE = "https://www.googleapis.com/auth/userinfo.email"
CALENDAR_READONLY_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"

DEFAULT_SCOPES: list[str] = [
    TASKS_READWRITE_SCOPE,
    USERINFO_EMAIL_SCOPE,
]

OAUTH_CLIENT_FILENAME = "oauth_client.enc.json"
ACCOUNTS_INDEX_FILENAME = "accounts.json"


class OAuthError(RuntimeError):
    """Raised when Google Tasks OAuth setup, login, or token refresh fails."""


def slugify_account(identifier: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", (identifier or "").strip().lower()).strip("_.")
    return slug or "default"


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def generate_pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(32))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def get_active_env_account() -> str:
    return (os.environ.get("ROSHI_ACCOUNT") or os.environ.get("AGY_ACCOUNT") or "").strip()


def get_env_access_token() -> str:
    return (os.environ.get("GTASKS_ACCESS_TOKEN") or "").strip()


class AuthManager:
    """Encrypted multi-account OAuth 2.0 credential and account registry."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self.state_dir = state_dir or get_state_dir()
        self.tokens_dir = get_tokens_dir(self.state_dir)
        self._lock = threading.Lock()

    # ── OAuth Client Credentials ───────────────────────────────────────────────

    def _client_path(self) -> Path:
        return self.tokens_dir / OAUTH_CLIENT_FILENAME

    def save_oauth_client(
        self,
        *,
        client_id: str = "",
        client_secret: str = "",
        client_json_path: str | Path | None = None,
        client_json_dict: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Store Google Cloud Desktop OAuth client credentials encrypted on disk."""
        parsed_id = (client_id or "").strip()
        parsed_secret = (client_secret or "").strip()
        auth_uri = GOOGLE_AUTH_URL
        token_uri = GOOGLE_TOKEN_URL

        raw_obj: dict[str, Any] | None = None
        if client_json_path:
            p = Path(client_json_path).expanduser().resolve()
            if not p.is_file():
                raise OAuthError(f"OAuth client JSON file not found: {p}")
            raw_obj = json.loads(p.read_text(encoding="utf-8"))
        elif client_json_dict:
            raw_obj = client_json_dict

        if isinstance(raw_obj, dict):
            inner = raw_obj.get("installed") or raw_obj.get("web") or raw_obj
            if isinstance(inner, dict):
                parsed_id = str(inner.get("client_id") or parsed_id).strip()
                parsed_secret = str(inner.get("client_secret") or parsed_secret).strip()
                auth_uri = str(inner.get("auth_uri") or auth_uri).strip()
                token_uri = str(inner.get("token_uri") or token_uri).strip()

        if not parsed_id:
            raise OAuthError("Missing Google OAuth `client_id`. Provide a Google Cloud Desktop OAuth JSON or `client_id`.")

        payload = {
            "client_id": parsed_id,
            "client_secret": parsed_secret,
            "auth_uri": auth_uri,
            "token_uri": token_uri,
            "updated_at": _now_iso(),
        }
        write_encrypted_json(self._client_path(), payload, state_dir=self.state_dir)
        return self.oauth_client_status()

    def _load_oauth_client(self) -> dict[str, Any] | None:
        env_id = os.environ.get("GTASKS_CLIENT_ID", "").strip()
        env_secret = os.environ.get("GTASKS_CLIENT_SECRET", "").strip()
        if env_id:
            return {
                "client_id": env_id,
                "client_secret": env_secret,
                "auth_uri": GOOGLE_AUTH_URL,
                "token_uri": GOOGLE_TOKEN_URL,
                "source": "env",
            }
        stored = read_encrypted_json(self._client_path(), state_dir=self.state_dir)
        if isinstance(stored, dict) and stored.get("client_id"):
            stored["source"] = "encrypted_store"
            return stored
        return None

    def oauth_client_status(self) -> dict[str, Any]:
        c = self._load_oauth_client()
        if not c:
            return {
                "configured": False,
                "crypto_backend": active_crypto_backend(),
                "source": None,
                "client_id_preview": "",
                "has_client_secret": False,
            }
        cid = str(c.get("client_id") or "")
        preview = f"{cid[:8]}...{cid[-12:]}" if len(cid) > 22 else f"{cid[:6]}..."
        return {
            "configured": True,
            "crypto_backend": active_crypto_backend(),
            "source": c.get("source") or "encrypted_store",
            "client_id_preview": preview,
            "has_client_secret": bool(c.get("client_secret")),
            "updated_at": c.get("updated_at") or "",
        }

    # ── Account Registry (zero secrets in accounts.json) ───────────────────────

    def _accounts_path(self) -> Path:
        return self.state_dir / ACCOUNTS_INDEX_FILENAME

    def _load_accounts_map(self) -> dict[str, dict[str, Any]]:
        p = self._accounts_path()
        if not p.is_file():
            return {}
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
        except Exception:
            pass
        return {}

    def _save_accounts_map(self, accounts: dict[str, dict[str, Any]]) -> None:
        atomic_write_json(self._accounts_path(), accounts, mode=0o600)

    def _token_path(self, account_id: str) -> Path:
        return self.tokens_dir / f"tok_{slugify_account(account_id)}.enc.json"

    def list_accounts(self) -> list[dict[str, Any]]:
        accounts = self._load_accounts_map()
        cfg = load_config(self.state_dir)
        default_acc = str(cfg.get("default_account") or "")
        env_acc = get_active_env_account()
        out: list[dict[str, Any]] = []
        for aid, meta in sorted(accounts.items()):
            tok_exists = self._token_path(aid).is_file()
            item = {
                "account_id": aid,
                "email": str(meta.get("email") or ""),
                "label": str(meta.get("label") or meta.get("email") or aid),
                "mode": str(meta.get("mode") or "oauth"),
                "scopes": list(meta.get("scopes") or []),
                "has_token": tok_exists or meta.get("mode") == "local",
                "is_default": (aid == default_acc),
                "is_env_selected": bool(env_acc and env_acc.lower() in (aid.lower(), str(meta.get("email") or "").lower())),
                "connected_at": str(meta.get("connected_at") or ""),
                "last_sync_at": str(meta.get("last_sync_at") or ""),
            }
            out.append(item)
        return out

    def register_account(
        self,
        *,
        email: str,
        label: str = "",
        mode: str = "oauth",
        scopes: list[str] | None = None,
        token_payload: dict[str, Any] | None = None,
        set_default: bool = False,
    ) -> dict[str, Any]:
        clean_email = (email or "").strip().lower()
        aid = slugify_account(clean_email or label or "default")
        with self._lock:
            accounts = self._load_accounts_map()
            existing = accounts.get(aid) or {}
            accounts[aid] = {
                "account_id": aid,
                "email": clean_email or existing.get("email") or "",
                "label": (label or existing.get("label") or clean_email or aid).strip(),
                "mode": mode,
                "scopes": list(scopes or existing.get("scopes") or DEFAULT_SCOPES),
                "connected_at": existing.get("connected_at") or _now_iso(),
                "last_sync_at": existing.get("last_sync_at") or "",
            }
            self._save_accounts_map(accounts)
            if token_payload is not None:
                write_encrypted_json(self._token_path(aid), token_payload, state_dir=self.state_dir)
            cfg = load_config(self.state_dir)
            if set_default or not cfg.get("default_account"):
                save_config({"default_account": aid}, self.state_dir)
        return self.get_account_meta(aid) or {"account_id": aid, "email": clean_email}

    def get_account_meta(self, account_ref: str = "") -> dict[str, Any] | None:
        aid = self.resolve_account_id(account_ref, required=False)
        if not aid:
            return None
        for item in self.list_accounts():
            if item["account_id"] == aid:
                return item
        return None

    def resolve_account_id(self, account_ref: str = "", *, required: bool = True) -> str:
        accounts = self._load_accounts_map()
        ref = (account_ref or "").strip()
        if not ref:
            ref = get_active_env_account()
        if not ref:
            ref = str(load_config(self.state_dir).get("default_account") or "").strip()

        if ref:
            if ref in accounts:
                return ref
            low = ref.lower()
            slug = slugify_account(ref)
            if slug in accounts:
                return slug
            for aid, meta in accounts.items():
                if str(meta.get("email") or "").lower() == low or str(meta.get("label") or "").lower() == low:
                    return aid
            if not required:
                return slug
            raise OAuthError(f"Unknown account '{ref}'. Connected accounts: {', '.join(sorted(accounts.keys())) or 'none'}.")

        if accounts:
            return sorted(accounts.keys())[0]
        if get_env_access_token():
            return "env_default"
        if not required:
            return "local"
        raise OAuthError("No Google Tasks accounts connected yet. Run `setup_oauth` and `connect_account`, or create a local draft list.")

    def set_default_account(self, account_ref: str) -> dict[str, Any]:
        aid = self.resolve_account_id(account_ref, required=True)
        save_config({"default_account": aid}, self.state_dir)
        return {"ok": True, "default_account": aid, "account": self.get_account_meta(aid)}

    def update_account_label(self, account_ref: str, label: str) -> dict[str, Any]:
        aid = self.resolve_account_id(account_ref, required=True)
        with self._lock:
            accounts = self._load_accounts_map()
            if aid not in accounts:
                raise OAuthError(f"Account '{account_ref}' not found.")
            accounts[aid]["label"] = label.strip()
            self._save_accounts_map(accounts)
        return {"ok": True, "account": self.get_account_meta(aid)}

    def mark_account_synced(self, account_id: str) -> None:
        with self._lock:
            accounts = self._load_accounts_map()
            if account_id in accounts:
                accounts[account_id]["last_sync_at"] = _now_iso()
                self._save_accounts_map(accounts)

    def remove_account(self, account_ref: str) -> dict[str, Any]:
        aid = self.resolve_account_id(account_ref, required=True)
        with self._lock:
            accounts = self._load_accounts_map()
            removed = accounts.pop(aid, None)
            self._save_accounts_map(accounts)
            tok = self._token_path(aid)
            if tok.exists():
                tok.unlink(missing_ok=True)
            cfg = load_config(self.state_dir)
            if cfg.get("default_account") == aid:
                next_default = sorted(accounts.keys())[0] if accounts else ""
                save_config({"default_account": next_default}, self.state_dir)
        return {"ok": True, "removed_account_id": aid, "had_entry": bool(removed)}

    # ── Token Retrieval & Refresh ──────────────────────────────────────────────

    def get_access_token(self, account_ref: str = "", *, force_refresh: bool = False) -> tuple[str, str]:
        """Return `(account_id, access_token)` refreshing transparently if expired."""
        env_tok = get_env_access_token()
        if env_tok and not account_ref:
            return ("env_default", env_tok)

        aid = self.resolve_account_id(account_ref, required=True)
        if aid == "env_default" and env_tok:
            return (aid, env_tok)

        tok_data = read_encrypted_json(self._token_path(aid), state_dir=self.state_dir)
        if not isinstance(tok_data, dict):
            raise OAuthError(f"No OAuth token stored for account '{aid}'. Run `connect_account` to authenticate.")

        access_token = str(tok_data.get("access_token") or "").strip()
        expires_at = float(tok_data.get("expires_at") or 0.0)
        if access_token and not force_refresh and (expires_at == 0.0 or time.time() < expires_at - 90.0):
            return (aid, access_token)

        refresh_token = str(tok_data.get("refresh_token") or "").strip()
        if not refresh_token:
            raise OAuthError(f"OAuth token for account '{aid}' expired and has no refresh_token. Re-run `connect_account`.")

        client = self._load_oauth_client()
        if not client:
            raise OAuthError("Cannot refresh OAuth token: Google OAuth client credentials are not configured.")

        form = {
            "client_id": client["client_id"],
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }
        if client.get("client_secret"):
            form["client_secret"] = client["client_secret"]

        resp = httpx.post(client.get("token_uri") or GOOGLE_TOKEN_URL, data=form, timeout=15.0)
        if resp.status_code >= 400:
            raise OAuthError(f"Google OAuth token refresh failed (HTTP {resp.status_code}). Re-authenticate account '{aid}'.")

        refreshed = resp.json()
        new_access = str(refreshed.get("access_token") or "").strip()
        if not new_access:
            raise OAuthError("Google OAuth refresh response did not contain an access token.")

        tok_data["access_token"] = new_access
        if refreshed.get("refresh_token"):
            tok_data["refresh_token"] = str(refreshed["refresh_token"])
        expires_in = int(refreshed.get("expires_in") or 3600)
        tok_data["expires_at"] = time.time() + expires_in
        tok_data["refreshed_at"] = _now_iso()
        write_encrypted_json(self._token_path(aid), tok_data, state_dir=self.state_dir)
        return (aid, new_access)

    # ── Interactive PKCE Loopback OAuth Flow ───────────────────────────────────

    def build_authorization_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        code_challenge: str,
        scopes: list[str] | None = None,
        login_hint: str = "",
    ) -> str:
        client = self._load_oauth_client()
        if not client:
            raise OAuthError("Google OAuth client not configured. Call `setup_oauth` with your Google Cloud Desktop OAuth JSON first.")
        use_scopes = scopes or list(DEFAULT_SCOPES)
        params: dict[str, str] = {
            "client_id": client["client_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(use_scopes),
            "access_type": "offline",
            "prompt": "consent select_account",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        if login_hint.strip():
            params["login_hint"] = login_hint.strip()
        return f"{client.get('auth_uri') or GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}"

    def exchange_auth_code(
        self,
        *,
        code: str,
        redirect_uri: str,
        code_verifier: str,
        scopes: list[str] | None = None,
        label: str = "",
        login_hint: str = "",
        set_default: bool = False,
    ) -> dict[str, Any]:
        client = self._load_oauth_client()
        if not client:
            raise OAuthError("Google OAuth client not configured.")
        form = {
            "client_id": client["client_id"],
            "code": code,
            "code_verifier": code_verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }
        if client.get("client_secret"):
            form["client_secret"] = client["client_secret"]

        resp = httpx.post(client.get("token_uri") or GOOGLE_TOKEN_URL, data=form, timeout=20.0)
        if resp.status_code >= 400:
            raise OAuthError(f"OAuth code exchange failed (HTTP {resp.status_code}).")

        data = resp.json()
        access_token = str(data.get("access_token") or "").strip()
        if not access_token:
            raise OAuthError("OAuth token endpoint returned no access token.")

        expires_in = int(data.get("expires_in") or 3600)
        tok_payload = {
            "access_token": access_token,
            "refresh_token": str(data.get("refresh_token") or ""),
            "token_type": str(data.get("token_type") or "Bearer"),
            "scope": str(data.get("scope") or " ".join(scopes or DEFAULT_SCOPES)),
            "expires_at": time.time() + expires_in,
            "obtained_at": _now_iso(),
        }

        email = login_hint.strip().lower()
        try:
            u_resp = httpx.get(
                GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=10.0,
            )
            if u_resp.status_code == 200:
                u_json = u_resp.json()
                if u_json.get("email"):
                    email = str(u_json["email"]).strip().lower()
        except Exception:
            pass

        granted_scopes = tok_payload["scope"].split() if tok_payload["scope"] else list(scopes or DEFAULT_SCOPES)
        meta = self.register_account(
            email=email or slugify_account(label or "google_account"),
            label=label or email,
            mode="oauth",
            scopes=granted_scopes,
            token_payload=tok_payload,
            set_default=set_default,
        )
        return {"ok": True, "account": meta}

    def run_loopback_oauth(
        self,
        *,
        login_hint: str = "",
        label: str = "",
        include_calendar_readonly: bool = False,
        readonly_tasks: bool = False,
        set_default: bool = False,
        open_browser: bool = True,
        timeout_seconds: int = 180,
    ) -> dict[str, Any]:
        """Run a standard RFC 8252 loopback OAuth 2.0 PKCE flow on an ephemeral `127.0.0.1` port."""
        scopes = [TASKS_READONLY_SCOPE if readonly_tasks else TASKS_READWRITE_SCOPE, USERINFO_EMAIL_SCOPE]
        if include_calendar_readonly:
            scopes.append(CALENDAR_READONLY_SCOPE)

        verifier, challenge = generate_pkce_pair()
        expected_state = secrets.token_urlsafe(24)
        result_box: dict[str, Any] = {}
        done_event = threading.Event()

        class _CallbackHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if qs.get("error"):
                    result_box["error"] = str(qs["error"][0])
                elif qs.get("state", [""])[0] != expected_state:
                    result_box["error"] = "state_mismatch"
                elif qs.get("code"):
                    result_box["code"] = str(qs["code"][0])
                else:
                    result_box["error"] = "missing_code"

                ok = "code" in result_box
                html_doc = (
                    "<!doctype html><html><body style='background:#08101c;color:#e6edf7;font-family:system-ui;padding:40px;text-align:center'>"
                    f"<h2 style='color:{'#d4a853' if ok else '#f87171'}'>{'Roshi Google Tasks Connected' if ok else 'Authorization Failed'}</h2>"
                    "<p>You may close this tab and return to Roshi's Google Tasks Studio.</p></body></html>"
                )
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html_doc.encode("utf-8"))
                done_event.set()

        srv = http.server.HTTPServer(("127.0.0.1", 0), _CallbackHandler)
        cb_port = int(srv.server_address[1])
        redirect_uri = f"http://127.0.0.1:{cb_port}/oauth2/callback"
        auth_url = self.build_authorization_url(
            redirect_uri=redirect_uri,
            state=expected_state,
            code_challenge=challenge,
            scopes=scopes,
            login_hint=login_hint,
        )

        th = threading.Thread(target=srv.handle_request, daemon=True)
        th.start()
        if open_browser:
            try:
                webbrowser.open(auth_url)
            except Exception:
                pass

        finished = done_event.wait(timeout=max(10, int(timeout_seconds)))
        try:
            srv.server_close()
        except Exception:
            pass

        if not finished:
            return {
                "ok": False,
                "status": "timeout",
                "authorization_url": auth_url,
                "message": "Timed out waiting for Google OAuth sign-in callback.",
            }
        if result_box.get("error"):
            raise OAuthError(f"Google OAuth authorization failed: {result_box['error']}")

        return self.exchange_auth_code(
            code=str(result_box["code"]),
            redirect_uri=redirect_uri,
            code_verifier=verifier,
            scopes=scopes,
            label=label,
            login_hint=login_hint,
            set_default=set_default,
        )
