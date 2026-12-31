"""Google Tasks API v1 REST client (`https://tasks.googleapis.com/tasks/v1`).

Supports:
- Full TaskList CRUD (`list`, `get`, `create`, `update`, `delete`)
- Full Task CRUD (`list` with pagination, `get`, `insert` with `parent`/`previous`,
  `patch`/`update`, `delete`, `move` including reparenting & cross-list transfer, `clear_completed`)
- Automatic RFC 3339 due-date normalization (`YYYY-MM-DD` -> `YYYY-MM-DDT00:00:00.000Z`)
- Structured reminder metadata encoding/decoding inside task notes (preserving user notes
  since Google Tasks API v1 stores date-only `due` fields natively)
- Transparent 401 OAuth refresh retry and 429/5xx exponential backoff.
"""

from __future__ import annotations

import datetime as dt
import re
import time
from typing import Any

import httpx

from .auth import AuthManager, OAuthError

TASKS_API_BASE = "https://tasks.googleapis.com/tasks/v1"
_REMINDER_TAG_RE = re.compile(r"(?m)^\[roshi-reminder:\s*([^\]]+)\]\s*$")


class GoogleTasksAPIError(RuntimeError):
    """Raised when Google Tasks API v1 returns an HTTP error."""

    def __init__(self, status_code: int, message: str, payload: Any = None) -> None:
        super().__init__(f"Google Tasks API HTTP {status_code}: {message}")
        self.status_code = status_code
        self.payload = payload


def normalize_due_rfc3339(due: str | None) -> str | None:
    """Normalize `YYYY-MM-DD` or ISO datetime strings to RFC 3339 UTC expected by Google Tasks API v1."""
    if due is None:
        return None
    raw = str(due).strip()
    if not raw:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return f"{raw}T00:00:00.000Z"
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    except ValueError as exc:
        raise ValueError(f"Invalid due date '{raw}'. Use YYYY-MM-DD or ISO-8601 RFC 3339 format.") from exc


def extract_reminder_from_notes(notes: str | None) -> tuple[str, str]:
    """Return `(reminder_iso_or_empty, clean_notes)` from structured `[roshi-reminder: ...]` footer."""
    text = str(notes or "")
    m = _REMINDER_TAG_RE.search(text)
    if not m:
        return "", text
    reminder = m.group(1).strip()
    cleaned = _REMINDER_TAG_RE.sub("", text).strip()
    return reminder, cleaned


def embed_reminder_in_notes(notes: str | None, reminder_at: str | None) -> str:
    """Attach or replace a structured `[roshi-reminder: <ISO>]` footer line cleanly in task notes."""
    _, clean = extract_reminder_from_notes(notes)
    rem = (reminder_at or "").strip()
    if not rem:
        return clean
    tag = f"[roshi-reminder: {rem}]"
    return f"{clean}\n\n{tag}".strip() if clean else tag


class GoogleTasksClient:
    """Synchronous HTTPX client for Google Tasks API v1 backed by `AuthManager`."""

    def __init__(
        self,
        auth: AuthManager,
        *,
        base_url: str = TASKS_API_BASE,
        http_client: httpx.Client | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.auth = auth
        self.base_url = base_url.rstrip("/")
        self._http = http_client
        self._timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        *,
        account_ref: str = "",
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        clean_params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        url = f"{self.base_url}{path}"
        last_exc: Exception | None = None

        for attempt in range(3):
            force_refresh = attempt == 1 and isinstance(last_exc, GoogleTasksAPIError) and last_exc.status_code == 401
            _, token = self.auth.get_access_token(account_ref, force_refresh=force_refresh)
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            if json_body is not None:
                headers["Content-Type"] = "application/json"

            client = self._http or httpx.Client(timeout=self._timeout)
            should_close = self._http is None
            try:
                resp = client.request(method, url, params=clean_params, json=json_body, headers=headers)
            finally:
                if should_close:
                    client.close()

            if resp.status_code == 204 or not resp.content:
                if 200 <= resp.status_code < 300:
                    return {}
            if 200 <= resp.status_code < 300:
                return resp.json()

            try:
                err_payload = resp.json()
                err_msg = str((err_payload.get("error") or {}).get("message") or resp.text[:240])
            except Exception:
                err_payload = None
                err_msg = resp.text[:240]

            api_err = GoogleTasksAPIError(resp.status_code, err_msg, err_payload)
            last_exc = api_err
            if resp.status_code == 401 and attempt == 0:
                continue
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(0.35 * (attempt + 1))
                continue
            raise api_err

        raise last_exc or OAuthError("Google Tasks API request failed")

    # ── Task Lists ─────────────────────────────────────────────────────────────

    def list_tasklists(self, account_ref: str = "", *, max_results: int = 100) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            data = self._request(
                "GET",
                "/users/@me/lists",
                account_ref=account_ref,
                params={"maxResults": max(1, min(100, int(max_results))), "pageToken": page_token},
            )
            items.extend(data.get("items") or [])
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return items

    def get_tasklist(self, tasklist_id: str, account_ref: str = "") -> dict[str, Any]:
        return self._request("GET", f"/users/@me/lists/{tasklist_id}", account_ref=account_ref)

    def create_tasklist(self, title: str, account_ref: str = "") -> dict[str, Any]:
        return self._request("POST", "/users/@me/lists", account_ref=account_ref, json_body={"title": title.strip()})

    def update_tasklist(self, tasklist_id: str, title: str, account_ref: str = "") -> dict[str, Any]:
        return self._request(
            "PATCH",
            f"/users/@me/lists/{tasklist_id}",
            account_ref=account_ref,
            json_body={"id": tasklist_id, "title": title.strip()},
        )

    def delete_tasklist(self, tasklist_id: str, account_ref: str = "") -> dict[str, Any]:
        return self._request("DELETE", f"/users/@me/lists/{tasklist_id}", account_ref=account_ref)

    # ── Tasks ──────────────────────────────────────────────────────────────────

    def list_tasks(
        self,
        tasklist_id: str = "@default",
        account_ref: str = "",
        *,
        show_completed: bool = True,
        show_hidden: bool = True,
        show_deleted: bool = False,
        due_min: str | None = None,
        due_max: str | None = None,
        updated_min: str | None = None,
        max_results: int = 100,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            data = self._request(
                "GET",
                f"/lists/{tasklist_id}/tasks",
                account_ref=account_ref,
                params={
                    "maxResults": max(1, min(100, int(max_results))),
                    "showCompleted": "true" if show_completed else "false",
                    "showHidden": "true" if show_hidden else "false",
                    "showDeleted": "true" if show_deleted else "false",
                    "dueMin": normalize_due_rfc3339(due_min) if due_min else None,
                    "dueMax": normalize_due_rfc3339(due_max) if due_max else None,
                    "updatedMin": updated_min,
                    "pageToken": page_token,
                },
            )
            items.extend(data.get("items") or [])
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return items

    def get_task(self, tasklist_id: str, task_id: str, account_ref: str = "") -> dict[str, Any]:
        return self._request("GET", f"/lists/{tasklist_id}/tasks/{task_id}", account_ref=account_ref)

    def insert_task(
        self,
        tasklist_id: str,
        *,
        title: str,
        notes: str = "",
        due: str | None = None,
        reminder_at: str | None = None,
        status: str = "needsAction",
        parent: str | None = None,
        previous: str | None = None,
        account_ref: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"title": title.strip(), "status": status}
        final_notes = embed_reminder_in_notes(notes, reminder_at) if reminder_at else (notes or "")
        if final_notes:
            body["notes"] = final_notes
        norm_due = normalize_due_rfc3339(due)
        if norm_due:
            body["due"] = norm_due
        return self._request(
            "POST",
            f"/lists/{tasklist_id}/tasks",
            account_ref=account_ref,
            params={"parent": parent or None, "previous": previous or None},
            json_body=body,
        )

    def patch_task(
        self,
        tasklist_id: str,
        task_id: str,
        *,
        title: str | None = None,
        notes: str | None = None,
        due: str | None = None,
        clear_due: bool = False,
        reminder_at: str | None = None,
        status: str | None = None,
        completed: str | None = None,
        account_ref: str = "",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if title is not None:
            body["title"] = title.strip()
        if notes is not None or reminder_at is not None:
            body["notes"] = embed_reminder_in_notes(notes or "", reminder_at) if reminder_at is not None else notes
        if clear_due:
            body["due"] = None
        elif due is not None:
            body["due"] = normalize_due_rfc3339(due)
        if status is not None:
            body["status"] = status
            if status == "needsAction":
                body["completed"] = None
        if completed is not None:
            body["completed"] = completed
        return self._request("PATCH", f"/lists/{tasklist_id}/tasks/{task_id}", account_ref=account_ref, json_body=body)

    def move_task(
        self,
        tasklist_id: str,
        task_id: str,
        *,
        parent: str | None = None,
        previous: str | None = None,
        destination_tasklist: str | None = None,
        account_ref: str = "",
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/lists/{tasklist_id}/tasks/{task_id}/move",
            account_ref=account_ref,
            params={
                "parent": parent if parent else None,
                "previous": previous if previous else None,
                "destinationTasklist": destination_tasklist if destination_tasklist else None,
            },
        )

    def delete_task(self, tasklist_id: str, task_id: str, account_ref: str = "") -> dict[str, Any]:
        return self._request("DELETE", f"/lists/{tasklist_id}/tasks/{task_id}", account_ref=account_ref)

    def clear_completed(self, tasklist_id: str, account_ref: str = "") -> dict[str, Any]:
        return self._request("POST", f"/lists/{tasklist_id}/clear", account_ref=account_ref)
