"""Standalone CLI for Roshi's Google Tasks MCP (`roshi-tasks-cli`)."""

from __future__ import annotations

import argparse
import json
from typing import Any

from . import CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, __version__
from .config import get_public_config, get_state_dir, get_storage_root
from .dashboard import serve_dashboard
from .desktop_app import open_dashboard_window
from .hosting import disable_intranet, enable_intranet, get_hosting_status, rotate_token
from .policy import lock_policy, public_policy_summary, redact_text, unlock_policy
from .process_identity import apply_current_process_identity
from .roshi_ecosystem import get_ecosystem_status, register_with_server_manager
from .service import TasksService


def _p(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    apply_current_process_identity(SERVICE_ID, SERVICE_NAME)
    parser = argparse.ArgumentParser(prog="roshi-tasks-cli", description="Roshi's Google Tasks MCP CLI")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("doctor", help="Inspect OAuth setup, accounts, vault stats, privacy lock, and ecosystem")

    p_oauth = sub.add_parser("oauth", help="Configure Google Cloud OAuth 2.0 client or connect an account")
    osub = p_oauth.add_subparsers(dest="oauth_cmd")
    osub.add_parser("status")
    p_oset = osub.add_parser("setup")
    p_oset.add_argument("--client-json", default="")
    p_oset.add_argument("--client-id", default="")
    p_oset.add_argument("--client-secret", default="")
    p_ocon = osub.add_parser("connect")
    p_ocon.add_argument("--login-hint", default="")
    p_ocon.add_argument("--label", default="")
    p_ocon.add_argument("--calendar-readonly", action="store_true")
    p_ocon.add_argument("--readonly", action="store_true")
    p_ocon.add_argument("--set-default", action="store_true")
    p_ocon.add_argument("--no-browser", action="store_true")

    p_acc = sub.add_parser("accounts", help="List or manage connected Google accounts")
    asub = p_acc.add_subparsers(dest="acc_cmd")
    asub.add_parser("list")
    p_adef = asub.add_parser("set-default")
    p_adef.add_argument("account")
    p_aloc = asub.add_parser("add-local")
    p_aloc.add_argument("--email", default="local@offline.local")
    p_aloc.add_argument("--label", default="Local Offline Tasks")
    p_arem = asub.add_parser("remove")
    p_arem.add_argument("account")
    p_arem.add_argument("--confirm", action="store_true")

    p_sync = sub.add_parser("sync", help="Sync Google Tasks into the local SQLite FTS5 vault")
    p_sync.add_argument("--account", default="")
    p_sync.add_argument("--all", action="store_true")

    p_lists = sub.add_parser("lists", help="List or manage Google Task Lists")
    p_lists.add_argument("--account", default="")
    p_lists.add_argument("--create", default="")
    p_lists.add_argument("--rename-id", default="")
    p_lists.add_argument("--title", default="")
    p_lists.add_argument("--delete-id", default="")
    p_lists.add_argument("--confirm", action="store_true")

    p_tasks = sub.add_parser("tasks", help="List tasks with optional due-date bucket and subtask tree")
    p_tasks.add_argument("--account", default="")
    p_tasks.add_argument("--list", dest="tasklist_id", default="")
    p_tasks.add_argument("--status", default="")
    p_tasks.add_argument("--bucket", default="all", choices=["all", "overdue", "today", "upcoming", "no_due_date", "completed"])
    p_tasks.add_argument("--flat", action="store_true")

    p_create = sub.add_parser("create", help="Create a task or subtask (dry-run by default; pass --confirm to write)")
    p_create.add_argument("title")
    p_create.add_argument("--list", dest="tasklist_id", default="@default")
    p_create.add_argument("--notes", default="")
    p_create.add_argument("--due", default="")
    p_create.add_argument("--reminder", default="")
    p_create.add_argument("--parent", default="")
    p_create.add_argument("--account", default="")
    p_create.add_argument("--confirm", action="store_true")

    p_upd = sub.add_parser("update", help="Update a task (dry-run by default; pass --confirm to write)")
    p_upd.add_argument("tasklist_id")
    p_upd.add_argument("task_id")
    p_upd.add_argument("--title", default=None)
    p_upd.add_argument("--notes", default=None)
    p_upd.add_argument("--due", default=None)
    p_upd.add_argument("--clear-due", action="store_true")
    p_upd.add_argument("--reminder", default=None)
    p_upd.add_argument("--status", default=None)
    p_upd.add_argument("--account", default="")
    p_upd.add_argument("--confirm", action="store_true")

    p_comp = sub.add_parser("complete", help="Complete or reopen a task (dry-run by default)")
    p_comp.add_argument("tasklist_id")
    p_comp.add_argument("task_id")
    p_comp.add_argument("--reopen", action="store_true")
    p_comp.add_argument("--cascade", action="store_true")
    p_comp.add_argument("--account", default="")
    p_comp.add_argument("--confirm", action="store_true")

    p_move = sub.add_parser("move", help="Move or reparent a task (dry-run by default)")
    p_move.add_argument("tasklist_id")
    p_move.add_argument("task_id")
    p_move.add_argument("--parent", default="")
    p_move.add_argument("--previous", default="")
    p_move.add_argument("--dest-list", default="")
    p_move.add_argument("--account", default="")
    p_move.add_argument("--confirm", action="store_true")

    p_del = sub.add_parser("delete", help="Delete a task (dry-run by default; vault history preserved)")
    p_del.add_argument("tasklist_id")
    p_del.add_argument("task_id")
    p_del.add_argument("--account", default="")
    p_del.add_argument("--confirm", action="store_true")

    p_srch = sub.add_parser("search", help="Full-text SQLite FTS5 search across all synced tasks")
    p_srch.add_argument("query")
    p_srch.add_argument("--account", default="")
    p_srch.add_argument("--list", dest="tasklist_id", default="")
    p_srch.add_argument("--limit", type=int, default=50)

    p_sc = sub.add_parser("sidecar", help="Google Calendar due-date sidecar for overdue & today's tasks")
    p_sc.add_argument("--account", default="")
    p_sc.add_argument("--date", default="")
    p_sc.add_argument("--block-minutes", type=int, default=30)
    p_sc.add_argument("--no-calendar", action="store_true")

    p_exp = sub.add_parser("export", help="Export vault to SHA-256 verified JSON, Markdown, or CSV")
    p_exp.add_argument("--format", default="json", choices=["json", "markdown", "md", "csv"])
    p_exp.add_argument("--account", default="")
    p_exp.add_argument("--list", dest="tasklist_id", default="")
    p_exp.add_argument("--output", default="")

    p_priv = sub.add_parser("privacy", help="Manage local privacy policy lock & redaction")
    prsub = p_priv.add_subparsers(dest="priv_cmd")
    prsub.add_parser("status")
    p_plock = prsub.add_parser("lock")
    p_plock.add_argument("passphrase")
    p_punlock = prsub.add_parser("unlock")
    p_punlock.add_argument("passphrase")
    p_ptest = prsub.add_parser("test-redaction")
    p_ptest.add_argument("text")

    p_host = sub.add_parser("hosting", help="Manage Local-Only / Intranet hosting & Studio daemon")
    hsub = p_host.add_subparsers(dest="host_cmd")
    hsub.add_parser("status")
    hsub.add_parser("enable-intranet")
    hsub.add_parser("disable-intranet")
    hsub.add_parser("rotate-token")
    hsub.add_parser("register")
    hsub.add_parser("open-dashboard")
    p_srv = hsub.add_parser("serve", help="Run the Google Tasks Studio HTTP server")
    p_srv.add_argument("--port", type=int, default=DEFAULT_DASHBOARD_PORT)

    args = parser.parse_args(argv)
    svc = TasksService()
    sdir = get_state_dir()

    if args.cmd == "doctor":
        _p(
            {
                "service_id": SERVICE_ID,
                "version": __version__,
                "canonical_url": f"{CANONICAL_URL}/",
                "storage_root": str(get_storage_root()),
                "oauth_client": svc.auth.oauth_client_status(),
                "accounts": svc.auth.list_accounts(),
                "vault": svc.vault.stats(),
                "privacy": public_policy_summary(sdir),
                "config": get_public_config(sdir),
                "hosting": get_hosting_status(sdir),
                "ecosystem": get_ecosystem_status(),
            }
        )
        return 0
    if args.cmd == "oauth":
        if args.oauth_cmd == "setup":
            _p(svc.auth.save_oauth_client(client_id=args.client_id, client_secret=args.client_secret, client_json_path=args.client_json or None))
            return 0
        if args.oauth_cmd == "connect":
            _p(
                svc.auth.run_loopback_oauth(
                    login_hint=args.login_hint,
                    label=args.label,
                    include_calendar_readonly=args.calendar_readonly,
                    readonly_tasks=args.readonly,
                    set_default=args.set_default,
                    open_browser=not args.no_browser,
                )
            )
            return 0
        _p(svc.auth.oauth_client_status())
        return 0
    if args.cmd == "accounts":
        if args.acc_cmd == "set-default":
            _p(svc.auth.set_default_account(args.account))
            return 0
        if args.acc_cmd == "add-local":
            _p(svc.auth.register_account(email=args.email, label=args.label, mode="local"))
            return 0
        if args.acc_cmd == "remove":
            if not args.confirm:
                _p({"ok": True, "dry_run": True, "message": "Pass --confirm to remove this account."})
                return 0
            _p(svc.auth.remove_account(args.account))
            return 0
        _p({"accounts": svc.auth.list_accounts()})
        return 0
    if args.cmd == "sync":
        _p(svc.sync_all_accounts() if args.all else svc.sync_account(args.account))
        return 0
    if args.cmd == "lists":
        if args.create:
            _p(svc.create_tasklist(title=args.create, account_ref=args.account, dry_run=not args.confirm, confirm=args.confirm))
            return 0
        if args.rename_id:
            _p(svc.update_tasklist(tasklist_id=args.rename_id, title=args.title, account_ref=args.account, dry_run=not args.confirm, confirm=args.confirm))
            return 0
        if args.delete_id:
            _p(svc.delete_tasklist(tasklist_id=args.delete_id, account_ref=args.account, dry_run=not args.confirm, confirm=args.confirm))
            return 0
        _p(svc.list_tasklists(account_ref=args.account))
        return 0
    if args.cmd == "tasks":
        _p(
            svc.list_tasks(
                account_ref=args.account,
                tasklist_id=args.tasklist_id,
                status=args.status,
                due_bucket=args.bucket,
                as_tree=not args.flat,
            )
        )
        return 0
    if args.cmd == "create":
        _p(
            svc.create_task(
                title=args.title,
                tasklist_id=args.tasklist_id,
                notes=args.notes,
                due_date=args.due or None,
                reminder_at=args.reminder or None,
                parent_task_id=args.parent or None,
                account_ref=args.account,
                dry_run=not args.confirm,
                confirm=args.confirm,
            )
        )
        return 0
    if args.cmd == "update":
        _p(
            svc.update_task(
                tasklist_id=args.tasklist_id,
                task_id=args.task_id,
                title=args.title,
                notes=args.notes,
                due_date=args.due,
                clear_due=args.clear_due,
                reminder_at=args.reminder,
                status=args.status,
                account_ref=args.account,
                dry_run=not args.confirm,
                confirm=args.confirm,
            )
        )
        return 0
    if args.cmd == "complete":
        _p(
            svc.complete_task(
                tasklist_id=args.tasklist_id,
                task_id=args.task_id,
                completed=not args.reopen,
                cascade_subtasks=args.cascade,
                account_ref=args.account,
                dry_run=not args.confirm,
                confirm=args.confirm,
            )
        )
        return 0
    if args.cmd == "move":
        _p(
            svc.move_task(
                tasklist_id=args.tasklist_id,
                task_id=args.task_id,
                parent_task_id=args.parent or None,
                previous_task_id=args.previous or None,
                destination_tasklist_id=args.dest_list or None,
                account_ref=args.account,
                dry_run=not args.confirm,
                confirm=args.confirm,
            )
        )
        return 0
    if args.cmd == "delete":
        _p(
            svc.delete_task(
                tasklist_id=args.tasklist_id,
                task_id=args.task_id,
                account_ref=args.account,
                dry_run=not args.confirm,
                confirm=args.confirm,
            )
        )
        return 0
    if args.cmd == "search":
        _p(svc.search_tasks(query=args.query, account_ref=args.account, tasklist_id=args.tasklist_id, limit=args.limit))
        return 0
    if args.cmd == "sidecar":
        _p(
            svc.calendar_sidecar(
                account_ref=args.account,
                date_str=args.date,
                include_calendar_events=not args.no_calendar,
                block_minutes=args.block_minutes,
            )
        )
        return 0
    if args.cmd == "export":
        _p(svc.export_tasks(fmt=args.format, account_ref=args.account, tasklist_id=args.tasklist_id, output_path=args.output or None))
        return 0
    if args.cmd == "privacy":
        if args.priv_cmd == "lock":
            _p(lock_policy(args.passphrase, sdir))
            return 0
        if args.priv_cmd == "unlock":
            _p(unlock_policy(args.passphrase, sdir))
            return 0
        if args.priv_cmd == "test-redaction":
            _p({"redacted": redact_text(args.text, state_dir=sdir)})
            return 0
        _p(public_policy_summary(sdir))
        return 0
    if args.cmd == "hosting":
        if args.host_cmd == "serve":
            serve_dashboard(port=args.port, service=svc)
            return 0
        if args.host_cmd == "enable-intranet":
            _p(enable_intranet(sdir))
            return 0
        if args.host_cmd == "disable-intranet":
            _p(disable_intranet(sdir))
            return 0
        if args.host_cmd == "rotate-token":
            _p(rotate_token(sdir))
            return 0
        if args.host_cmd == "register":
            _p(register_with_server_manager(port=DEFAULT_DASHBOARD_PORT, auto_start=False))
            return 0
        if args.host_cmd == "open-dashboard":
            _p(open_dashboard_window(port=DEFAULT_DASHBOARD_PORT))
            return 0
        _p(get_hosting_status(sdir))
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
