"""Google Calendar Due-Date Sidecar Helper for Roshi's Google Tasks MCP.

Bridges overdue & today's Google Tasks with Google Calendar schedule awareness:
1. Gathers overdue, due-today, and upcoming-24h tasks from the local SQLite FTS5 vault.
2. Optionally reads the user's Calendar events for the target date via:
   - Local `gcalendar` CLI (`gcalendar readonly events --date YYYY-MM-DD --max 50 --json`,
     honoring `AGY_ACCOUNT=<email>`), OR
   - Google Calendar REST API v3 read-only when the OAuth token carries `calendar.readonly`, OR
   - Graceful Tasks-only mode if neither Calendar source is connected.
3. Computes open focus windows inside working hours (never double-booking existing events!)
   and returns **strictly dry-run** time-block proposals + a clean daily briefing digest.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
from typing import Any

import httpx

from .auth import AuthManager, CALENDAR_READONLY_SCOPE
from .config import load_config
from .vault import TasksVault, parse_due_date

GOOGLE_CALENDAR_API = "https://www.googleapis.com/calendar/v3"


def _parse_hhmm(hhmm: str, base_date: dt.date) -> dt.datetime:
    parts = (hhmm or "09:00").strip().split(":")
    h = max(0, min(23, int(parts[0])))
    m = max(0, min(59, int(parts[1]) if len(parts) > 1 else 0))
    return dt.datetime(base_date.year, base_date.month, base_date.day, h, m)


def _parse_event_bounds(ev: dict[str, Any], target_date: dt.date) -> tuple[dt.datetime, dt.datetime] | None:
    start_obj = ev.get("start") or {}
    end_obj = ev.get("end") or {}
    s_raw = str(start_obj.get("dateTime") or ev.get("start_time") or "").strip()
    e_raw = str(end_obj.get("dateTime") or ev.get("end_time") or "").strip()
    if not s_raw or not e_raw:
        return None
    try:
        sdt = dt.datetime.fromisoformat(s_raw.replace("Z", "+00:00"))
        edt = dt.datetime.fromisoformat(e_raw.replace("Z", "+00:00"))
        # Normalize to naive local wall-clock for clean working-hours comparison
        if sdt.tzinfo is not None:
            sdt = sdt.astimezone().replace(tzinfo=None)
        if edt.tzinfo is not None:
            edt = edt.astimezone().replace(tzinfo=None)
        if edt <= sdt:
            return None
        day_start = dt.datetime(target_date.year, target_date.month, target_date.day, 0, 0)
        day_end = day_start + dt.timedelta(days=1)
        if edt <= day_start or sdt >= day_end:
            return None
        return (max(sdt, day_start), min(edt, day_end))
    except Exception:
        return None


def fetch_calendar_events_via_cli(target_date: dt.date, *, account_email: str = "") -> dict[str, Any]:
    """Read-only probe of local `gcalendar` CLI (`readonly events --date YYYY-MM-DD --json`)."""
    exe = shutil.which("gcalendar")
    if not exe:
        return {"available": False, "source": "gcalendar_cli", "events": [], "note": "gcalendar CLI not found on PATH"}
    env = dict(os.environ)
    if account_email.strip():
        env["AGY_ACCOUNT"] = account_email.strip()
    try:
        proc = subprocess.run(
            [exe, "readonly", "events", "--date", target_date.isoformat(), "--max", "50", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
        )
        if proc.returncode != 0:
            return {
                "available": False,
                "source": "gcalendar_cli",
                "events": [],
                "note": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:220],
            }
        raw = json.loads(proc.stdout or "{}")
        events = raw if isinstance(raw, list) else (raw.get("items") or raw.get("events") or [])
        return {"available": True, "source": "gcalendar_cli", "events": list(events)}
    except Exception as exc:
        return {"available": False, "source": "gcalendar_cli", "events": [], "note": str(exc)[:220]}


def fetch_calendar_events_via_api(
    auth: AuthManager,
    account_id: str,
    target_date: dt.date,
) -> dict[str, Any]:
    """Read-only Google Calendar API v3 fallback when the OAuth token includes `calendar.readonly`."""
    meta = auth.get_account_meta(account_id)
    if not meta or CALENDAR_READONLY_SCOPE not in (meta.get("scopes") or []):
        return {"available": False, "source": "calendar_api_v3", "events": [], "note": "calendar.readonly scope not granted"}
    try:
        _, tok = auth.get_access_token(account_id)
        t_min = f"{target_date.isoformat()}T00:00:00Z"
        t_max = f"{(target_date + dt.timedelta(days=1)).isoformat()}T00:00:00Z"
        resp = httpx.get(
            f"{GOOGLE_CALENDAR_API}/calendars/primary/events",
            headers={"Authorization": f"Bearer {tok}"},
            params={"timeMin": t_min, "timeMax": t_max, "singleEvents": "true", "orderBy": "startTime", "maxResults": 50},
            timeout=12.0,
        )
        if resp.status_code != 200:
            return {"available": False, "source": "calendar_api_v3", "events": [], "note": f"HTTP {resp.status_code}"}
        return {"available": True, "source": "calendar_api_v3", "events": list(resp.json().get("items") or [])}
    except Exception as exc:
        return {"available": False, "source": "calendar_api_v3", "events": [], "note": str(exc)[:220]}


def compute_free_slots(
    events: list[dict[str, Any]],
    target_date: dt.date,
    *,
    work_start: str = "09:00",
    work_end: str = "17:00",
    min_slot_minutes: int = 30,
) -> list[dict[str, Any]]:
    """Compute conflict-free focus slots between `work_start` and `work_end`."""
    day_start = _parse_hhmm(work_start, target_date)
    day_end = _parse_hhmm(work_end, target_date)
    if day_end <= day_start:
        return []

    busy: list[tuple[dt.datetime, dt.datetime]] = []
    for ev in events:
        if str(ev.get("transparency") or "").lower() == "transparent":
            continue
        if str(ev.get("status") or "").lower() == "cancelled":
            continue
        bounds = _parse_event_bounds(ev, target_date)
        if bounds:
            s, e = max(bounds[0], day_start), min(bounds[1], day_end)
            if e > s:
                busy.append((s, e))

    busy.sort(key=lambda pair: pair[0])
    merged: list[tuple[dt.datetime, dt.datetime]] = []
    for s, e in busy:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))

    slots: list[dict[str, Any]] = []
    cursor = day_start
    for bs, be in merged:
        if (bs - cursor).total_seconds() >= min_slot_minutes * 60:
            slots.append(
                {
                    "start": cursor.isoformat(timespec="minutes"),
                    "end": bs.isoformat(timespec="minutes"),
                    "minutes": int((bs - cursor).total_seconds() // 60),
                }
            )
        cursor = max(cursor, be)
    if (day_end - cursor).total_seconds() >= min_slot_minutes * 60:
        slots.append(
            {
                "start": cursor.isoformat(timespec="minutes"),
                "end": day_end.isoformat(timespec="minutes"),
                "minutes": int((day_end - cursor).total_seconds() // 60),
            }
        )
    return slots


def build_calendar_sidecar_report(
    vault: TasksVault,
    auth: AuthManager,
    *,
    account_id: str = "",
    target_date: dt.date | None = None,
    include_calendar_events: bool = True,
    calendar_events_override: list[dict[str, Any]] | None = None,
    block_minutes: int | None = None,
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate the Overdue + Today Tasks & Google Calendar Sidecar briefing (read-only / dry-run proposals)."""
    day = target_date or dt.date.today()
    cfg = load_config(auth.state_dir)
    work_start = str(cfg.get("working_hours_start") or "09:00")
    work_end = str(cfg.get("working_hours_end") or "17:00")
    slot_len = max(15, int(block_minutes or cfg.get("default_focus_block_minutes") or 30))

    all_open = vault.list_tasks(
        account_id=account_id,
        status="needsAction",
        include_deleted=False,
        today=day,
        limit=1000,
        policy=policy,
    )
    overdue: list[dict[str, Any]] = []
    due_today: list[dict[str, Any]] = []
    upcoming_48h: list[dict[str, Any]] = []
    cutoff_48h = day + dt.timedelta(days=2)

    for t in all_open:
        b = t["due_bucket"]
        if b == "overdue":
            overdue.append(t)
        elif b == "today":
            due_today.append(t)
        elif b == "upcoming":
            d = parse_due_date(t.get("due"))
            if d and d <= cutoff_48h:
                upcoming_48h.append(t)

    cal_info: dict[str, Any] = {"available": False, "source": "disabled", "events": []}
    if calendar_events_override is not None:
        cal_info = {"available": True, "source": "override", "events": list(calendar_events_override)}
    elif include_calendar_events and cfg.get("calendar_sidecar_enabled", True):
        meta = auth.get_account_meta(account_id) if account_id else auth.get_account_meta()
        email = str((meta or {}).get("email") or "")
        cal_info = fetch_calendar_events_via_cli(day, account_email=email)
        if not cal_info.get("available") and meta:
            api_try = fetch_calendar_events_via_api(auth, meta["account_id"], day)
            if api_try.get("available"):
                cal_info = api_try

    free_slots = compute_free_slots(
        cal_info.get("events") or [],
        day,
        work_start=work_start,
        work_end=work_end,
        min_slot_minutes=slot_len,
    )

    # Build dry-run focus block proposals for overdue tasks first, then due-today tasks
    priority_queue = overdue + due_today
    proposals: list[dict[str, Any]] = []
    slot_idx = 0
    cursor_dt: dt.datetime | None = None
    slot_end_dt: dt.datetime | None = None

    for task in priority_queue:
        while slot_idx < len(free_slots):
            if cursor_dt is None:
                cursor_dt = dt.datetime.fromisoformat(free_slots[slot_idx]["start"])
                slot_end_dt = dt.datetime.fromisoformat(free_slots[slot_idx]["end"])
            assert slot_end_dt is not None
            block_end = cursor_dt + dt.timedelta(minutes=slot_len)
            if block_end <= slot_end_dt:
                proposals.append(
                    {
                        "dry_run": True,
                        "task_id": task["task_id"],
                        "tasklist_id": task["tasklist_id"],
                        "account_id": task["account_id"],
                        "bucket": task["due_bucket"],
                        "suggested_event_title": f"[Task] {task['title']}",
                        "start": cursor_dt.isoformat(timespec="minutes"),
                        "end": block_end.isoformat(timespec="minutes"),
                        "duration_minutes": slot_len,
                        "gcalendar_cli_preview": (
                            f'gcalendar mutate create --summary "[Task] {task["title"]}" '
                            f'--start "{cursor_dt.isoformat(timespec="minutes")}" '
                            f'--end "{block_end.isoformat(timespec="minutes")}"'
                        ),
                    }
                )
                cursor_dt = block_end
                break
            slot_idx += 1
            cursor_dt = None
            slot_end_dt = None

    summary_lines = [
        f"Tasks & Calendar Sidecar ({day.isoformat()})",
        f"- Overdue: {len(overdue)} | Due Today: {len(due_today)} | Next 48h: {len(upcoming_48h)}",
        f"- Calendar Source: {cal_info.get('source')} (events={len(cal_info.get('events') or [])}, free_slots={len(free_slots)})",
    ]

    return {
        "ok": True,
        "date": day.isoformat(),
        "account_filter": account_id or "all",
        "working_hours": {"start": work_start, "end": work_end, "block_minutes": slot_len},
        "counts": {
            "overdue": len(overdue),
            "due_today": len(due_today),
            "upcoming_48h": len(upcoming_48h),
            "calendar_events": len(cal_info.get("events") or []),
            "free_slots": len(free_slots),
            "proposed_focus_blocks": len(proposals),
        },
        "overdue_tasks": overdue,
        "today_tasks": due_today,
        "upcoming_48h_tasks": upcoming_48h,
        "calendar": {
            "available": bool(cal_info.get("available")),
            "source": cal_info.get("source"),
            "note": cal_info.get("note") or "",
            "events": cal_info.get("events") or [],
        },
        "free_slots": free_slots,
        "proposed_focus_blocks": proposals,
        "dry_run_only": True,
        "digest_markdown": "\n".join(summary_lines),
    }
