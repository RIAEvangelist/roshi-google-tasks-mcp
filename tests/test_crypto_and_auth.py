"""Tests for DPAPI / PBKDF2 secret encryption and multi-account Google Tasks OAuth 2.0 PKCE."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from gtasks_mcp.auth import AuthManager, OAuthError, generate_pkce_pair, slugify_account
from gtasks_mcp.crypto import SecretCryptoError, read_encrypted_json, write_encrypted_json


def test_crypto_roundtrip_default_and_portable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_dir = tmp_path / "state"
    secret_file = state_dir / "tokens" / "sample.enc.json"
    payload = {"access_token": "ya29.test_access_val", "refresh_token": "1//test_refresh_val"}

    # Native backend (DPAPI on Windows, PBKDF2-HMAC on POSIX)
    write_encrypted_json(secret_file, payload, state_dir=state_dir)
    raw_disk = secret_file.read_text(encoding="utf-8")
    assert "ya29.test_access_val" not in raw_disk
    assert "1//test_refresh_val" not in raw_disk
    assert read_encrypted_json(secret_file, state_dir=state_dir) == payload

    # Portable PBKDF2-HMAC backend + tamper detection
    monkeypatch.setenv("ROSHI_FORCE_PORTABLE_CRYPTO", "1")
    p2 = state_dir / "tokens" / "portable.enc.json"
    write_encrypted_json(p2, payload, state_dir=state_dir)
    assert "ya29.test_access_val" not in p2.read_text(encoding="utf-8")
    assert read_encrypted_json(p2, state_dir=state_dir) == payload

    tampered = json.loads(p2.read_text(encoding="utf-8"))
    tampered["tag"] = "AAAA" + tampered["tag"][4:]
    p2.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(SecretCryptoError):
        read_encrypted_json(p2, state_dir=state_dir)


def test_multi_account_oauth_setup_and_resolution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_dir = tmp_path / "state"
    auth = AuthManager(state_dir=state_dir)
    assert auth.oauth_client_status()["configured"] is False

    # Import Google Cloud Desktop OAuth JSON
    client_json = tmp_path / "client_secret.json"
    client_json.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "1234567890-abcdefg.apps.googleusercontent.com",
                    "client_secret": "GOCSPX-super-secret-example-value",
                    "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                }
            }
        ),
        encoding="utf-8",
    )
    st = auth.save_oauth_client(client_json_path=client_json)
    assert st["configured"] is True
    assert st["has_client_secret"] is True
    assert "GOCSPX-super-secret-example-value" not in json.dumps(st)

    # PKCE + authorization URL
    verifier, challenge = generate_pkce_pair()
    assert len(verifier) >= 40 and challenge != verifier
    url = auth.build_authorization_url(
        redirect_uri="http://127.0.0.1:45678/oauth2/callback",
        state="st-xyz",
        code_challenge=challenge,
        login_hint="alice@example.com",
    )
    assert "code_challenge_method=S256" in url
    assert "login_hint=alice%40example.com" in url
    assert "access_type=offline" in url

    # Register multiple accounts simultaneously
    a1 = auth.register_account(
        email="alice@example.com",
        label="Alice Personal",
        token_payload={"access_token": "tok_alice", "refresh_token": "ref_alice", "expires_at": 9999999999.0},
        set_default=True,
    )
    a2 = auth.register_account(
        email="bob@example.com",
        label="Bob Work",
        token_payload={"access_token": "tok_bob", "refresh_token": "ref_bob", "expires_at": 9999999999.0},
    )
    assert a1["account_id"] == slugify_account("alice@example.com")
    assert a2["account_id"] == slugify_account("bob@example.com")

    listed = auth.list_accounts()
    assert len(listed) == 2
    assert "tok_alice" not in json.dumps(listed)
    assert "ref_bob" not in json.dumps(listed)

    # Resolution by default, email, label, and env override
    assert auth.resolve_account_id() == a1["account_id"]
    assert auth.resolve_account_id("bob@example.com") == a2["account_id"]
    assert auth.resolve_account_id("Bob Work") == a2["account_id"]

    monkeypatch.setenv("AGY_ACCOUNT", "bob@example.com")
    assert auth.resolve_account_id() == a2["account_id"]
    monkeypatch.delenv("AGY_ACCOUNT")

    auth.set_default_account("bob@example.com")
    assert auth.resolve_account_id() == a2["account_id"]


def test_expired_token_auto_refresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state_dir = tmp_path / "state"
    auth = AuthManager(state_dir=state_dir)
    auth.save_oauth_client(client_id="cid-123", client_secret="csec-456")
    auth.register_account(
        email="refresh@example.com",
        token_payload={"access_token": "expired_tok", "refresh_token": "ref_123", "expires_at": 1.0},
        set_default=True,
    )

    class _Resp:
        status_code = 200

        def json(self) -> dict[str, object]:
            return {"access_token": "fresh_tok_789", "expires_in": 3600}

    called = {"count": 0}

    def _fake_post(url: str, data: dict[str, str], timeout: float) -> _Resp:
        called["count"] += 1
        assert data["grant_type"] == "refresh_token"
        assert data["refresh_token"] == "ref_123"
        return _Resp()

    monkeypatch.setattr(httpx, "post", _fake_post)
    aid, tok = auth.get_access_token("refresh@example.com")
    assert aid == "refresh_example.com"
    assert tok == "fresh_tok_789"
    assert called["count"] == 1

    # Second call uses cached refreshed token without hitting network again
    _, tok2 = auth.get_access_token("refresh@example.com")
    assert tok2 == "fresh_tok_789"
    assert called["count"] == 1

    # Unknown account raises cleanly
    with pytest.raises(OAuthError):
        auth.resolve_account_id("missing@example.com")
