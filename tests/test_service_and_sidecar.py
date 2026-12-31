"""Tests for dry-run safety guardrails, CLI-locked privacy policy, and Google Calendar due-date sidecar."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from gtasks_mcp.auth import AuthManager
from gtasks_mcp.calendar_sidecar import build_calendar_sidecar_report, compute_free_slots
from gtasks_mcp.policy import (
    PolicyLockedError,
    PolicyViolationError,
    load_policy,
    lock_policy,
    redact_text,
    save_policy,
    unlock_policy,
)
from gtasks_mcp.service import TasksService
from gtasks_mcp.vault import TasksVault


def _make_local_service(tmp_path: Path) -> TasksService:
    sdir = tmp_path / "state"
    auth = AuthManager(state_dir=sdir)
    auth.register_account(email="local@offline.local", label="Local", mode="local", set_default=True)
    vault = TasksVault(db_path=tmp_path / "vault" / "tasks.db")
    return TasksService(state_dir=sdir, vault=vault, auth=auth)


def test_strict_dry_run_guardrails_on_all_mutations(tmp_path: Path) -> None:
    svc = _make_local_service(tmp_path)

    # 1. TaskList create dry-run vs confirm
    tl_dry = svc.create_tasklist(title="Errands")
    assert tl_dry["dry_run"] is True
    assert svc.list_tasklists()["count"] == 0

    tl_ok = svc.create_tasklist(title="Errands", dry_run=False, confirm=True)
    assert tl_ok["dry_run"] is False
    tl_id = tl_ok["tasklist"]["tasklist_id"]

    # 2. Task create dry-run vs confirm + subtask
    t_dry = svc.create_task(title="Renew passport", tasklist_id=tl_id, due_date="2026-12-28")
    assert t_dry["dry_run"] is True
    assert svc.list_tasks()["count"] == 0

    t_ok = svc.create_task(title="Renew passport", tasklist_id=tl_id, due_date="2026-12-28", dry_run=False, confirm=True)
    tid = t_ok["task"]["task_id"]

    sub_ok = svc.create_task(title="Take passport photo", tasklist_id=tl_id, parent_task_id=tid, dry_run=False, confirm=True)
    sub_id = sub_ok["task"]["task_id"]

    # 3. Update dry-run vs confirm
    u_dry = svc.update_task(tasklist_id=tl_id, task_id=tid, notes="Bring birth certificate")
    assert u_dry["dry_run"] is True
    u_ok = svc.update_task(tasklist_id=tl_id, task_id=tid, notes="Bring birth certificate", dry_run=False, confirm=True)
    assert u_ok["task"]["notes"] == "Bring birth certificate"

    # 4. Complete with cascade subtasks (dry-run first, then confirmed)
    c_dry = svc.complete_task(tasklist_id=tl_id, task_id=tid, cascade_subtasks=True)
    assert c_dry["dry_run"] is True
    assert sub_id in c_dry["preview"]["cascade_subtask_ids"]

    c_ok = svc.complete_task(tasklist_id=tl_id, task_id=tid, cascade_subtasks=True, dry_run=False, confirm=True)
    assert c_ok["task"]["status"] == "completed"
    assert len(c_ok["cascaded_subtasks"]) == 1
    assert c_ok["cascaded_subtasks"][0]["status"] == "completed"

    # 5. Clear completed dry-run vs confirm
    cc_dry = svc.clear_completed(tasklist_id=tl_id)
    assert cc_dry["dry_run"] is True
    assert cc_dry["preview"]["completed_count"] == 2

    cc_ok = svc.clear_completed(tasklist_id=tl_id, dry_run=False, confirm=True)
    assert cc_ok["cleared_count"] == 2
    assert cc_ok["vault_history_preserved"] is True


def test_privacy_policy_lock_and_redaction(tmp_path: Path) -> None:
    svc = _make_local_service(tmp_path)
    sdir = svc.state_dir

    # Redaction defaults
    sample = "Call regarding SSN 123-45-6789 with token ya29.a0AfH6SMExampleSecretToken12345"
    redacted = redact_text(sample, state_dir=sdir)
    assert "123-45-6789" not in redacted
    assert "ya29.a0AfH6SM" not in redacted
    assert "[REDACTED-SSN]" in redacted
    assert "[REDACTED-TOKEN]" in redacted

    # Ignore a list by title and lock policy
    pol = load_policy(sdir)
    pol["ignored_tasklist_titles"] = ["Private Medical"]
    save_policy(pol, sdir)

    with pytest.raises(PolicyViolationError):
        svc.create_tasklist(title="Private Medical Notes", dry_run=False, confirm=True)

    lock_policy("zen-pass-123", sdir)
    with pytest.raises(PolicyLockedError):
        save_policy({"ignored_tasklist_titles": []}, sdir)

    with pytest.raises(PolicyLockedError):
        unlock_policy("wrong-pass", sdir)

    unlock_policy("zen-pass-123", sdir)
    save_policy({"ignored_tasklist_titles": []}, sdir)


def test_calendar_due_date_sidecar_slots_and_dry_run_proposals(tmp_path: Path) -> None:
    svc = _make_local_service(tmp_path)
    tl = svc.create_tasklist(title="Daily Focus", dry_run=False, confirm=True)["tasklist"]["tasklist_id"]

    target_day = dt.date(2026, 12, 28)
    svc.create_task(title="Overdue invoice review", tasklist_id=tl, due_date="2026-12-26", dry_run=False, confirm=True)
    svc.create_task(title="Today standup notes", tasklist_id=tl, due_date="2026-12-28", dry_run=False, confirm=True)
    svc.create_task(title="Tomorrow sprint demo", tasklist_id=tl, due_date="2026-12-29", dry_run=False, confirm=True)

    # Busy calendar blocks: 09:00-10:30 and 13:00-15:00; transparent event 11:00-12:00 should NOT block
    fake_events = [
        {"summary": "Morning Sync", "start": {"dateTime": "2026-12-28T09:00:00"}, "end": {"dateTime": "2026-12-28T10:30:00"}},
        {"summary": "Optional FYI", "transparency": "transparent", "start": {"dateTime": "2026-12-28T11:00:00"}, "end": {"dateTime": "2026-12-28T12:00:00"}},
        {"summary": "Design Workshop", "start": {"dateTime": "2026-12-28T13:00:00"}, "end": {"dateTime": "2026-12-28T15:00:00"}},
    ]
    slots = compute_free_slots(fake_events, target_day, work_start="09:00", work_end="17:00", min_slot_minutes=30)
    assert len(slots) == 2
    assert slots[0]["start"] == "2026-12-28T10:30" and slots[0]["end"] == "2026-12-28T13:00"
    assert slots[1]["start"] == "2026-12-28T15:00" and slots[1]["end"] == "2026-12-28T17:00"

    report = build_calendar_sidecar_report(
        svc.vault,
        svc.auth,
        target_date=target_day,
        calendar_events_override=fake_events,
        block_minutes=30,
    )
    assert report["ok"] is True
    assert report["dry_run_only"] is True
    assert report["counts"]["overdue"] == 1
    assert report["counts"]["due_today"] == 1
    assert report["counts"]["upcoming_48h"] == 1
    assert len(report["proposed_focus_blocks"]) == 2
    # Overdue task scheduled first in 10:30-11:00, due-today second in 11:00-11:30
    assert report["proposed_focus_blocks"][0]["bucket"] == "overdue"
    assert report["proposed_focus_blocks"][0]["start"] == "2026-12-28T10:30"
    assert report["proposed_focus_blocks"][1]["bucket"] == "today"
    assert report["proposed_focus_blocks"][1]["start"] == "2026-12-28T11:00"
    assert all(p["dry_run"] is True for p in report["proposed_focus_blocks"])
