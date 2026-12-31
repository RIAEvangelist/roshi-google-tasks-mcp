"""Tests for Google Tasks API v1 REST client and non-destructive SHA-256 SQLite FTS5 vault."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from gtasks_mcp.auth import AuthManager
from gtasks_mcp.client import (
    GoogleTasksClient,
    embed_reminder_in_notes,
    extract_reminder_from_notes,
    normalize_due_rfc3339,
)
from gtasks_mcp.vault import TasksVault, build_subtask_tree, classify_due_bucket


def test_due_date_and_reminder_helpers() -> None:
    assert normalize_due_rfc3339("2026-12-28") == "2026-12-28T00:00:00.000Z"
    assert normalize_due_rfc3339("2026-12-28T15:30:00Z") == "2026-12-28T15:30:00.000Z"
    assert normalize_due_rfc3339("") is None
    with pytest.raises(ValueError):
        normalize_due_rfc3339("not-a-date")

    combined = embed_reminder_in_notes("Call dentist about appointment", "2026-12-29T09:00")
    rem, clean = extract_reminder_from_notes(combined)
    assert rem == "2026-12-29T09:00"
    assert clean == "Call dentist about appointment"

    today = dt.date(2026, 12, 28)
    assert classify_due_bucket("needsAction", "2026-12-27T00:00:00.000Z", today=today) == "overdue"
    assert classify_due_bucket("needsAction", "2026-12-28T00:00:00.000Z", today=today) == "today"
    assert classify_due_bucket("needsAction", "2026-12-30T00:00:00.000Z", today=today) == "upcoming"
    assert classify_due_bucket("needsAction", "", today=today) == "no_due_date"
    assert classify_due_bucket("completed", "2026-12-20T00:00:00.000Z", today=today) == "completed"


def test_google_tasks_client_pagination_and_crud(tmp_path: Path) -> None:
    auth = AuthManager(state_dir=tmp_path / "state")
    auth.register_account(
        email="tester@example.com",
        token_payload={"access_token": "tok_ok", "refresh_token": "ref_ok", "expires_at": 9999999999.0},
        set_default=True,
    )

    calls: list[tuple[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        assert request.headers["Authorization"] == "Bearer tok_ok"
        if request.method == "GET" and request.url.path.endswith("/users/@me/lists"):
            return httpx.Response(200, json={"items": [{"id": "list1", "title": "Sprint Board"}]})
        if request.method == "GET" and request.url.path.endswith("/lists/list1/tasks"):
            if request.url.params.get("pageToken") == "p2":
                return httpx.Response(200, json={"items": [{"id": "t2", "title": "Child step", "parent": "t1", "status": "needsAction"}]})
            return httpx.Response(
                200,
                json={"items": [{"id": "t1", "title": "Ship release", "status": "needsAction"}], "nextPageToken": "p2"},
            )
        if request.method == "POST" and request.url.path.endswith("/lists/list1/tasks"):
            body = json.loads(request.content.decode("utf-8"))
            assert body["due"] == "2026-12-31T00:00:00.000Z"
            assert "[roshi-reminder: 2026-12-31T08:30]" in body["notes"]
            return httpx.Response(200, json={"id": "t3", **body, "parent": request.url.params.get("parent", "")})
        if request.method == "POST" and request.url.path.endswith("/tasks/t3/move"):
            return httpx.Response(200, json={"id": "t3", "title": "Moved", "parent": request.url.params.get("parent", "")})
        return httpx.Response(204)

    mock_http = httpx.Client(transport=httpx.MockTransport(_handler))
    client = GoogleTasksClient(auth, http_client=mock_http)

    lists = client.list_tasklists()
    assert len(lists) == 1 and lists[0]["id"] == "list1"

    tasks = client.list_tasks("list1")
    assert [t["id"] for t in tasks] == ["t1", "t2"]

    created = client.insert_task(
        "list1",
        title="Verify QA",
        notes="Run pytest",
        due="2026-12-31",
        reminder_at="2026-12-31T08:30",
        parent="t1",
    )
    assert created["id"] == "t3"
    assert created["parent"] == "t1"

    moved = client.move_task("list1", "t3", parent="t1")
    assert moved["id"] == "t3"
    client.delete_task("list1", "t3")
    mock_http.close()


def test_vault_non_destructive_history_fts5_tree_and_exports(tmp_path: Path) -> None:
    vault = TasksVault(db_path=tmp_path / "vault" / "tasks.db")
    vault.upsert_tasklist("alice_example.com", {"id": "L1", "title": "Work Roadmap"})

    t_parent = vault.upsert_task(
        "alice_example.com",
        "L1",
        {
            "id": "P1",
            "title": "Draft Q1 Proposal",
            "notes": "Include budget table\n\n[roshi-reminder: 2026-12-28T10:00]",
            "due": "2026-12-28T00:00:00.000Z",
            "status": "needsAction",
        },
    )
    assert t_parent["reminder_at"] == "2026-12-28T10:00"
    assert t_parent["notes"] == "Include budget table"

    # Update preserves original_title and records edit_history
    t_parent_v2 = vault.upsert_task(
        "alice_example.com",
        "L1",
        {
            "id": "P1",
            "title": "Finalize Q1 Proposal",
            "notes": "Include updated budget table",
            "due": "2026-12-28T00:00:00.000Z",
            "status": "needsAction",
        },
    )
    assert t_parent_v2["original_title"] == "Draft Q1 Proposal"
    assert len(t_parent_v2["edit_history"]) == 1

    # Add subtask & verify tree
    vault.upsert_task(
        "alice_example.com",
        "L1",
        {"id": "C1", "parent": "P1", "title": "Verify spreadsheet formulas", "status": "needsAction"},
    )
    tree = vault.list_tasks(account_id="alice_example.com", as_tree=True)
    assert len(tree) == 1
    assert len(tree[0]["subtasks"]) == 1
    assert tree[0]["subtasks"][0]["task_id"] == "C1"

    # FTS5 search matches title, notes, and tasklist_title
    hits = vault.search_fts("spreadsheet")
    assert len(hits) == 1 and hits[0]["task_id"] == "C1"
    hits_notes = vault.search_fts("budget")
    assert len(hits_notes) == 1 and hits_notes[0]["task_id"] == "P1"

    # Non-destructive soft delete preserves row when include_deleted=True
    assert vault.mark_task_deleted("alice_example.com", "L1", "C1") is True
    assert len(vault.list_tasks(account_id="alice_example.com", as_tree=False)) == 1
    all_inc = vault.list_tasks(account_id="alice_example.com", as_tree=False, include_deleted=True)
    assert len(all_inc) == 2

    # SHA-256 verified JSON, Markdown, and CSV exports
    for fmt in ("json", "markdown", "csv"):
        exp = vault.export_vault(fmt=fmt, output_path=tmp_path / f"out.{fmt}")
        assert exp["ok"] is True
        actual_sha = hashlib.sha256(Path(exp["path"]).read_bytes()).hexdigest()
        assert exp["sha256"] == actual_sha
        assert exp["task_count"] == 1
