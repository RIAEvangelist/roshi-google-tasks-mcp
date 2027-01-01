"""FastMCP server for Roshi's Google Tasks MCP (`roshi-google-tasks-mcp`).

100% local-first multi-account Google Tasks API v1 MCP server (`https://roshi.tasks.local/`,
port 8828, `auto_start=False`, Zero-PII-in-code, SQLite FTS5 vault under OS-native
`TWiN/Roshi-MCP/tasks/`, strict `dry_run=True` guardrails, and Google Calendar due-date sidecar).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from mcp.server.mcpserver import MCPServer as _FastMCP  # mcp >= 2.x
except ImportError:
    try:
        from mcp.server.fastmcp import FastMCP as _FastMCP  # mcp 1.x
    except ImportError:
        from fastmcp import FastMCP as _FastMCP  # standalone fastmcp

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, __version__
from .config import get_public_config, get_state_dir, get_storage_root
from .desktop_app import open_dashboard_window
from .hosting import disable_intranet, enable_intranet, get_hosting_status, rotate_token
from .policy import load_policy, public_policy_summary, redact_text, save_policy
from .process_identity import apply_current_process_identity
from .roshi_ecosystem import (
    ensure_service_started_via_server_manager,
    get_ecosystem_status,
    register_with_server_manager,
)
from .service import TasksService

mcp = _FastMCP(
    SERVICE_ID,
    instructions=(
        "100% local-first multi-account Google Tasks API v1 MCP (Roshi's Google Tasks MCP). "
        "Provides DPAPI/PBKDF2-encrypted multi-account OAuth 2.0 PKCE, non-destructive SHA-256 "
        "SQLite FTS5 vault, full TaskList/Task/Subtask/Due-Date/Note/Completion/Reminder CRUD "
        "with strict dry_run=True guardrails, a read-only Google Calendar overdue/today sidecar, "
        "lockable privacy policy, CLI parity, and Studio Dashboard at https://roshi.tasks.local/."
    ),
)

_SERVICE: TasksService | None = None


def get_service() -> TasksService:
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = TasksService()
    return _SERVICE


def _j(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False)


@mcp.tool()
def tasks_doctor() -> str:
    """Inspect Roshi's Google Tasks MCP health: OAuth client status (zero secrets), connected accounts,
    SQLite FTS5 vault stats, privacy policy lock state, hosting mode, and Roshi ecosystem services."""
    svc = get_service()
    pol = load_policy(svc.state_dir)
    return _j(
        {
            "service_id": SERVICE_ID,
            "service_name": SERVICE_NAME,
            "version": __version__,
            "canonical_url": f"{CANONICAL_URL}/",
            "hostname": CANONICAL_HOSTNAME,
            "port": DEFAULT_DASHBOARD_PORT,
            "auto_start": False,
            "storage_root": str(get_storage_root()),
            "oauth_client": svc.auth.oauth_client_status(),
            "accounts": svc.auth.list_accounts(),
            "vault": svc.vault.stats(policy=pol),
            "privacy_policy": public_policy_summary(svc.state_dir),
            "config": get_public_config(svc.state_dir),
            "hosting": get_hosting_status(svc.state_dir),
            "ecosystem": get_ecosystem_status(),
        }
    )


@mcp.tool()
def setup_oauth(
    client_json_path: str = "",
    client_id: str = "",
    client_secret: str = "",
) -> str:
    """Configure Google Cloud Desktop OAuth 2.0 client credentials (stored encrypted via DPAPI / PBKDF2).
    Never echoes client_secret or tokens."""
    svc = get_service()
    status = svc.auth.save_oauth_client(
        client_id=client_id,
        client_secret=client_secret,
        client_json_path=client_json_path or None,
    )
    return _j({"ok": True, "oauth_client": status})


@mcp.tool()
def connect_account(
    login_hint: str = "",
    label: str = "",
    include_calendar_readonly: bool = False,
    readonly_tasks: bool = False,
    set_default: bool = False,
    open_browser: bool = True,
    timeout_seconds: int = 180,
) -> str:
    """Authenticate and link a Google account via RFC 8252 loopback OAuth 2.0 PKCE.
    Supports connecting multiple Google accounts simultaneously."""
    svc = get_service()
    res = svc.auth.run_loopback_oauth(
        login_hint=login_hint,
        label=label,
        include_calendar_readonly=include_calendar_readonly,
        readonly_tasks=readonly_tasks,
        set_default=set_default,
        open_browser=open_browser,
        timeout_seconds=timeout_seconds,
    )
    return _j(res)


@mcp.tool()
def list_accounts() -> str:
    """List all connected Google Tasks accounts (zero tokens/secrets exposed)."""
    svc = get_service()
    return _j({"ok": True, "accounts": svc.auth.list_accounts(), "oauth_client": svc.auth.oauth_client_status()})


@mcp.tool()
def manage_accounts(
    action: str = "list",
    account: str = "",
    label: str = "",
    email: str = "",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Manage connected accounts: `list`, `set_default`, `rename`, `add_local` (offline local profile), or `remove` (dry_run=True default)."""
    svc = get_service()
    act = (action or "list").strip().lower()
    if act == "list":
        return _j({"ok": True, "accounts": svc.auth.list_accounts()})
    if act == "set_default":
        return _j(svc.auth.set_default_account(account))
    if act == "rename":
        return _j(svc.auth.update_account_label(account, label))
    if act == "add_local":
        meta = svc.auth.register_account(
            email=email or account or "local@offline.local",
            label=label or account or "Local Offline Tasks",
            mode="local",
            set_default=False,
        )
        return _j({"ok": True, "account": meta})
    if act == "remove":
        if dry_run or not confirm:
            return _j(
                {
                    "ok": True,
                    "dry_run": True,
                    "requires_confirmation": True,
                    "target_account": account,
                    "message": "Dry-run preview. Pass `dry_run=False, confirm=True` to remove this account's OAuth token.",
                }
            )
        return _j(svc.auth.remove_account(account))
    return _j({"ok": False, "error": f"Unknown action '{action}'. Use list|set_default|rename|add_local|remove."})


@mcp.tool()
def sync_tasks(account: str = "", all_accounts: bool = False, include_completed: bool = True) -> str:
    """Sync Google Tasks lists and tasks into the local SHA-256 SQLite FTS5 vault."""
    svc = get_service()
    if all_accounts:
        return _j(svc.sync_all_accounts(include_completed=include_completed))
    return _j(svc.sync_account(account, include_completed=include_completed))


@mcp.tool()
def list_tasklists(account: str = "") -> str:
    """List synced task lists (optionally filtered to one account), with open & completed task counts."""
    return _j(get_service().list_tasklists(account_ref=account))


@mcp.tool()
def manage_tasklist(
    action: str,
    title: str = "",
    tasklist_id: str = "",
    account: str = "",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Create, rename (`update`), or delete a Google Task List. Defaults to `dry_run=True` preview."""
    svc = get_service()
    act = (action or "").strip().lower()
    if act == "create":
        return _j(svc.create_tasklist(title=title, account_ref=account, dry_run=dry_run, confirm=confirm))
    if act in ("update", "rename"):
        return _j(svc.update_tasklist(tasklist_id=tasklist_id, title=title, account_ref=account, dry_run=dry_run, confirm=confirm))
    if act == "delete":
        return _j(svc.delete_tasklist(tasklist_id=tasklist_id, account_ref=account, dry_run=dry_run, confirm=confirm))
    return _j({"ok": False, "error": f"Unknown action '{action}'. Use create|update|delete."})


@mcp.tool()
def list_tasks(
    account: str = "",
    tasklist_id: str = "",
    status: str = "",
    due_bucket: str = "all",
    as_tree: bool = True,
    include_deleted: bool = False,
    limit: int = 300,
) -> str:
    """List tasks from the local SQLite vault filtered by account, list, status (`needsAction`|`completed`),
    or due bucket (`overdue`|`today`|`upcoming`|`no_due_date`|`completed`|`all`). Assembles subtask trees by default."""
    return _j(
        get_service().list_tasks(
            account_ref=account,
            tasklist_id=tasklist_id,
            status=status,
            due_bucket=due_bucket,
            as_tree=as_tree,
            include_deleted=include_deleted,
            limit=limit,
        )
    )


@mcp.tool()
def get_task(tasklist_id: str, task_id: str, account: str = "") -> str:
    """Fetch full details, subtasks, SHA-256 digest, and non-destructive edit history for a single task."""
    return _j(get_service().get_task(tasklist_id=tasklist_id, task_id=task_id, account_ref=account))


@mcp.tool()
def search_tasks(
    query: str,
    account: str = "",
    tasklist_id: str = "",
    status: str = "",
    limit: int = 50,
) -> str:
    """Full-text SQLite FTS5 search across titles, notes, task lists, due dates, and reminders across all accounts."""
    return _j(
        get_service().search_tasks(
            query=query,
            account_ref=account,
            tasklist_id=tasklist_id,
            status=status,
            limit=limit,
        )
    )


@mcp.tool()
def create_task(
    title: str,
    tasklist_id: str = "@default",
    notes: str = "",
    due_date: str = "",
    reminder_at: str = "",
    parent_task_id: str = "",
    previous_task_id: str = "",
    account: str = "",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Create a task or subtask (`parent_task_id`) with optional due date (`YYYY-MM-DD` or RFC3339),
    notes, and structured reminder timestamp. Defaults strictly to `dry_run=True` preview."""
    return _j(
        get_service().create_task(
            title=title,
            tasklist_id=tasklist_id,
            notes=notes,
            due_date=due_date or None,
            reminder_at=reminder_at or None,
            parent_task_id=parent_task_id or None,
            previous_task_id=previous_task_id or None,
            account_ref=account,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


@mcp.tool()
def update_task(
    tasklist_id: str,
    task_id: str,
    title: str | None = None,
    notes: str | None = None,
    due_date: str | None = None,
    clear_due: bool = False,
    reminder_at: str | None = None,
    status: str | None = None,
    account: str = "",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Update a task's title, notes, due date, reminder, or status. Defaults strictly to `dry_run=True` preview."""
    return _j(
        get_service().update_task(
            tasklist_id=tasklist_id,
            task_id=task_id,
            title=title,
            notes=notes,
            due_date=due_date,
            clear_due=clear_due,
            reminder_at=reminder_at,
            status=status,
            account_ref=account,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


@mcp.tool()
def complete_task(
    tasklist_id: str,
    task_id: str,
    completed: bool = True,
    cascade_subtasks: bool = False,
    account: str = "",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Mark a task completed (or reopen with `completed=False`), optionally cascading to subtasks. Defaults to `dry_run=True`."""
    return _j(
        get_service().complete_task(
            tasklist_id=tasklist_id,
            task_id=task_id,
            completed=completed,
            cascade_subtasks=cascade_subtasks,
            account_ref=account,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


@mcp.tool()
def move_task(
    tasklist_id: str,
    task_id: str,
    parent_task_id: str = "",
    previous_task_id: str = "",
    destination_tasklist_id: str = "",
    account: str = "",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Reparent a task as a subtask, promote to top-level, reorder (`previous_task_id`), or move across task lists. Defaults to `dry_run=True`."""
    return _j(
        get_service().move_task(
            tasklist_id=tasklist_id,
            task_id=task_id,
            parent_task_id=parent_task_id or None,
            previous_task_id=previous_task_id or None,
            destination_tasklist_id=destination_tasklist_id or None,
            account_ref=account,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


@mcp.tool()
def delete_task(
    tasklist_id: str,
    task_id: str,
    account: str = "",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Delete a task remotely while preserving its chain-of-custody history in the local vault. Defaults to `dry_run=True`."""
    return _j(
        get_service().delete_task(
            tasklist_id=tasklist_id,
            task_id=task_id,
            account_ref=account,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


@mcp.tool()
def clear_completed(
    tasklist_id: str,
    account: str = "",
    dry_run: bool = True,
    confirm: bool = False,
) -> str:
    """Clear completed tasks from a task list (preserving local vault history). Defaults to `dry_run=True`."""
    return _j(
        get_service().clear_completed(
            tasklist_id=tasklist_id,
            account_ref=account,
            dry_run=dry_run,
            confirm=confirm,
        )
    )


@mcp.tool()
def calendar_due_sidecar(
    account: str = "",
    date: str = "",
    include_calendar_events: bool = True,
    block_minutes: int = 30,
) -> str:
    """Google Calendar Due-Date Sidecar: surfaces overdue & today's Tasks alongside Google Calendar events
    (via `gcalendar` CLI or read-only Calendar API) and proposes conflict-free dry-run focus blocks."""
    return _j(
        get_service().calendar_sidecar(
            account_ref=account,
            date_str=date,
            include_calendar_events=include_calendar_events,
            block_minutes=block_minutes,
        )
    )


@mcp.tool()
def export_tasks(
    format: str = "json",
    account: str = "",
    tasklist_id: str = "",
    include_completed: bool = True,
    output_path: str = "",
) -> str:
    """Export vaulted tasks into a SHA-256 verified JSON, Markdown, or CSV archive under `<storage_root>/exports/`."""
    return _j(
        get_service().export_tasks(
            fmt=format,
            account_ref=account,
            tasklist_id=tasklist_id,
            include_completed=include_completed,
            output_path=output_path or None,
        )
    )


@mcp.tool()
def manage_privacy_policy(
    action: str = "status",
    sample_text: str = "",
    ignored_accounts: list[str] | None = None,
    ignored_tasklist_titles: list[str] | None = None,
) -> str:
    """Inspect privacy policy (`status`), preview redaction (`test_redaction`), or update ignore rules when unlocked (`update`).
    Respects CLI locks (`PolicyLockedError`)."""
    sdir = get_state_dir()
    act = (action or "status").strip().lower()
    if act == "status":
        return _j({"ok": True, "policy": public_policy_summary(sdir)})
    if act == "test_redaction":
        return _j({"ok": True, "redacted": redact_text(sample_text, state_dir=sdir)})
    if act == "update":
        pol = load_policy(sdir)
        if ignored_accounts is not None:
            pol["ignored_accounts"] = list(ignored_accounts)
        if ignored_tasklist_titles is not None:
            pol["ignored_tasklist_titles"] = list(ignored_tasklist_titles)
        save_policy(pol, sdir)
        return _j({"ok": True, "policy": public_policy_summary(sdir)})
    return _j({"ok": False, "error": f"Unknown action '{action}'. Use status|test_redaction|update."})


@mcp.tool()
def manage_hosting(
    action: str = "status",
    port: int = DEFAULT_DASHBOARD_PORT,
) -> str:
    """Manage Local-Only vs opt-in Intranet (LAN) hosting and Server Manager registration:
    `status`, `enable_intranet`, `disable_intranet`, `rotate_token`, `start`, `register`."""
    sdir = get_state_dir()
    act = (action or "status").strip().lower()
    if act == "enable_intranet":
        return _j({"ok": True, "hosting": enable_intranet(sdir, port=port)})
    if act == "disable_intranet":
        return _j({"ok": True, "hosting": disable_intranet(sdir, port=port)})
    if act == "rotate_token":
        return _j({"ok": True, "hosting": rotate_token(sdir, port=port)})
    if act == "register":
        return _j({"ok": True, "registration": register_with_server_manager(port=port, auto_start=False)})
    if act == "start":
        reg = register_with_server_manager(port=port, auto_start=False)
        started = ensure_service_started_via_server_manager(port=port)
        return _j({"ok": True, "registration": reg, "start": started, "canonical_url": f"{CANONICAL_URL}/"})
    return _j({"ok": True, "hosting": get_hosting_status(sdir, port=port)})


@mcp.tool()
def open_dashboard(url_path: str = "/") -> str:
    """Open Roshi's Google Tasks Studio (`https://roshi.tasks.local/`) as a chromeless desktop app."""
    return _j(open_dashboard_window(port=DEFAULT_DASHBOARD_PORT, url_path=url_path))


def main() -> None:
    apply_current_process_identity(SERVICE_ID, SERVICE_NAME)
    mcp.run()


if __name__ == "__main__":
    main()
