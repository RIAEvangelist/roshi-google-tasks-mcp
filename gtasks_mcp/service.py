"""High-level orchestration service for Roshi's Google Tasks MCP.

Enforces:
- Strict `dry_run=True` default guardrails on EVERY mutating operation
  (create/update/complete/move/delete/clear tasks and create/update/delete task lists).
- Privacy policy enforcement (`PolicyViolationError` / `PolicyLockedError`).
- Seamless sync between Google Tasks API v1 and the local SQLite FTS5 vault.
- Local offline mode support when operating on local/vaulted lists without network calls.
"""

from __future__ import annotations

import datetime as dt
import uuid
from pathlib import Path
from typing import Any

from .auth import AuthManager, OAuthError
from .calendar_sidecar import build_calendar_sidecar_report
from .client import GoogleTasksClient, embed_reminder_in_notes, normalize_due_rfc3339
from .config import get_state_dir
from .policy import assert_allowed, is_account_ignored, is_tasklist_ignored, load_policy
from .vault import TasksVault


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class TasksService:
    """Unified multi-account Google Tasks service backing MCP tools, CLI, and Studio REST API."""

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        vault: TasksVault | None = None,
        auth: AuthManager | None = None,
        client: GoogleTasksClient | None = None,
    ) -> None:
        self.state_dir = state_dir or get_state_dir()
        self.auth = auth or AuthManager(self.state_dir)
        self.vault = vault or TasksVault()
        self.client = client or GoogleTasksClient(self.auth)

    def _policy(self) -> dict[str, Any]:
        return load_policy(self.state_dir)

    def _is_local_only_account(self, account_id: str) -> bool:
        meta = self.auth.get_account_meta(account_id)
        if not meta:
            return account_id == "local"
        return meta.get("mode") == "local" or not meta.get("has_token")

    # ── Sync ───────────────────────────────────────────────────────────────────

    def sync_account(self, account_ref: str = "", *, include_completed: bool = True) -> dict[str, Any]:
        pol = self._policy()
        aid = self.auth.resolve_account_id(account_ref, required=True)
        assert_allowed(account_id=aid, state_dir=self.state_dir)
        if self._is_local_only_account(aid):
            return {
                "ok": True,
                "account_id": aid,
                "mode": "local",
                "tasklists_synced": len(self.vault.list_tasklists(account_id=aid, policy=pol)),
                "tasks_synced": len(self.vault.list_tasks(account_id=aid, policy=pol)),
                "note": "Local-only account; already synced in SQLite vault.",
            }

        remote_lists = self.client.list_tasklists(account_ref=aid)
        lists_synced = 0
        tasks_synced = 0
        marked_deleted = 0
        skipped_lists = 0

        for tl in remote_lists:
            tl_id = str(tl.get("id") or "")
            tl_title = str(tl.get("title") or "")
            if is_tasklist_ignored(tl_id, tl_title, pol):
                skipped_lists += 1
                continue
            self.vault.upsert_tasklist(aid, tl)
            lists_synced += 1

            remote_tasks = self.client.list_tasks(
                tl_id,
                account_ref=aid,
                show_completed=include_completed,
                show_hidden=include_completed,
                show_deleted=False,
            )
            active_ids: set[str] = set()
            for t in remote_tasks:
                tid = str(t.get("id") or "")
                if tid:
                    active_ids.add(tid)
                self.vault.upsert_task(aid, tl_id, t, tasklist_title=tl_title)
                tasks_synced += 1
            marked_deleted += self.vault.reconcile_missing_tasks(aid, tl_id, active_ids)

        self.auth.mark_account_synced(aid)
        summary = {
            "ok": True,
            "account_id": aid,
            "synced_at": _now_iso(),
            "tasklists_synced": lists_synced,
            "tasks_synced": tasks_synced,
            "marked_deleted": marked_deleted,
            "skipped_by_policy": skipped_lists,
        }
        self.vault.set_meta("last_sync", summary)
        return summary

    def sync_all_accounts(self, *, include_completed: bool = True) -> dict[str, Any]:
        pol = self._policy()
        accounts = self.auth.list_accounts()
        if not accounts:
            return {"ok": False, "error": "No accounts configured. Connect a Google account first.", "results": []}
        results: list[dict[str, Any]] = []
        for acc in accounts:
            aid = acc["account_id"]
            if is_account_ignored(aid, pol):
                results.append({"account_id": aid, "skipped": True, "reason": "ignored_by_policy"})
                continue
            try:
                results.append(self.sync_account(aid, include_completed=include_completed))
            except Exception as exc:
                results.append({"ok": False, "account_id": aid, "error": str(exc)})
        return {"ok": any(r.get("ok") for r in results), "synced_at": _now_iso(), "results": results}

    # ── Task Lists CRUD (dry_run=True default) ─────────────────────────────────

    def list_tasklists(self, *, account_ref: str = "") -> dict[str, Any]:
        pol = self._policy()
        aid = self.auth.resolve_account_id(account_ref, required=False) if account_ref else ""
        if aid:
            assert_allowed(account_id=aid, state_dir=self.state_dir)
        lists = self.vault.list_tasklists(account_id=aid, policy=pol)
        return {"ok": True, "account_filter": aid or "all", "count": len(lists), "tasklists": lists}

    def create_tasklist(
        self,
        *,
        title: str,
        account_ref: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Task list title is required.")
        aid = self.auth.resolve_account_id(account_ref, required=False)
        assert_allowed(account_id=aid, tasklist_title=clean_title, state_dir=self.state_dir)
        preview = {
            "action": "create_tasklist",
            "account_id": aid,
            "title": clean_title,
            "mode": "local" if self._is_local_only_account(aid) else "google_tasks_api_v1",
        }
        if dry_run or not confirm:
            self.vault.record_audit(account_id=aid, action="create_tasklist", dry_run=True, payload=preview)
            return {
                "ok": True,
                "dry_run": True,
                "requires_confirmation": True,
                "preview": preview,
                "message": "Dry-run preview only. Pass `dry_run=False, confirm=True` to create this task list.",
            }

        if self._is_local_only_account(aid):
            created = {"id": f"list-{uuid.uuid4().hex[:10]}", "title": clean_title, "updated": _now_iso()}
        else:
            created = self.client.create_tasklist(clean_title, account_ref=aid)
        stored = self.vault.upsert_tasklist(aid, created)
        self.vault.record_audit(account_id=aid, action="create_tasklist", target_id=stored["tasklist_id"], dry_run=False, payload=stored)
        return {"ok": True, "dry_run": False, "tasklist": stored}

    def update_tasklist(
        self,
        *,
        tasklist_id: str,
        title: str,
        account_ref: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()
        if not tasklist_id or not clean_title:
            raise ValueError("Both `tasklist_id` and `title` are required.")
        aid = self.auth.resolve_account_id(account_ref, required=False)
        assert_allowed(account_id=aid, tasklist_id=tasklist_id, tasklist_title=clean_title, state_dir=self.state_dir)
        preview = {"action": "update_tasklist", "account_id": aid, "tasklist_id": tasklist_id, "new_title": clean_title}
        if dry_run or not confirm:
            self.vault.record_audit(account_id=aid, action="update_tasklist", target_id=tasklist_id, dry_run=True, payload=preview)
            return {
                "ok": True,
                "dry_run": True,
                "requires_confirmation": True,
                "preview": preview,
                "message": "Dry-run preview only. Pass `dry_run=False, confirm=True` to rename this task list.",
            }

        if self._is_local_only_account(aid):
            updated = {"id": tasklist_id, "title": clean_title, "updated": _now_iso()}
        else:
            updated = self.client.update_tasklist(tasklist_id, clean_title, account_ref=aid)
        stored = self.vault.upsert_tasklist(aid, updated)
        self.vault.record_audit(account_id=aid, action="update_tasklist", target_id=tasklist_id, dry_run=False, payload=stored)
        return {"ok": True, "dry_run": False, "tasklist": stored}

    def delete_tasklist(
        self,
        *,
        tasklist_id: str,
        account_ref: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        if not tasklist_id:
            raise ValueError("`tasklist_id` is required.")
        aid = self.auth.resolve_account_id(account_ref, required=False)
        assert_allowed(account_id=aid, tasklist_id=tasklist_id, state_dir=self.state_dir)
        preview = {
            "action": "delete_tasklist",
            "account_id": aid,
            "tasklist_id": tasklist_id,
            "note": "Deletes the task list remotely while preserving vaulted history non-destructively.",
        }
        if dry_run or not confirm:
            self.vault.record_audit(account_id=aid, action="delete_tasklist", target_id=tasklist_id, dry_run=True, payload=preview)
            return {
                "ok": True,
                "dry_run": True,
                "requires_confirmation": True,
                "preview": preview,
                "message": "Dry-run preview only. Pass `dry_run=False, confirm=True` to delete this task list.",
            }

        if not self._is_local_only_account(aid):
            self.client.delete_tasklist(tasklist_id, account_ref=aid)
        self.vault.mark_tasklist_deleted(aid, tasklist_id)
        self.vault.record_audit(account_id=aid, action="delete_tasklist", target_id=tasklist_id, dry_run=False, payload=preview)
        return {"ok": True, "dry_run": False, "deleted_tasklist_id": tasklist_id, "vault_history_preserved": True}

    # ── Tasks Read & Search ────────────────────────────────────────────────────

    def list_tasks(
        self,
        *,
        account_ref: str = "",
        tasklist_id: str = "",
        status: str = "",
        due_bucket: str = "",
        as_tree: bool = True,
        include_deleted: bool = False,
        limit: int = 300,
    ) -> dict[str, Any]:
        pol = self._policy()
        aid = self.auth.resolve_account_id(account_ref, required=False) if account_ref else ""
        if aid:
            assert_allowed(account_id=aid, tasklist_id=tasklist_id, state_dir=self.state_dir)
        items = self.vault.list_tasks(
            account_id=aid,
            tasklist_id=tasklist_id,
            status=status,
            due_bucket=due_bucket,
            include_deleted=include_deleted,
            as_tree=as_tree,
            limit=limit,
            policy=pol,
        )
        return {
            "ok": True,
            "account_filter": aid or "all",
            "tasklist_filter": tasklist_id or "all",
            "due_bucket_filter": due_bucket or "all",
            "as_tree": as_tree,
            "count": len(items),
            "tasks": items,
        }

    def get_task(self, *, tasklist_id: str, task_id: str, account_ref: str = "") -> dict[str, Any]:
        pol = self._policy()
        aid = self.auth.resolve_account_id(account_ref, required=False)
        assert_allowed(account_id=aid, tasklist_id=tasklist_id, state_dir=self.state_dir)
        task = self.vault.get_task(aid, tasklist_id, task_id, policy=pol)
        if not task:
            return {"ok": False, "error": f"Task '{task_id}' not found in list '{tasklist_id}' for account '{aid}'."}
        # Attach direct subtasks for convenience
        siblings = self.vault.list_tasks(account_id=aid, tasklist_id=tasklist_id, policy=pol, as_tree=False)
        subtasks = [s for s in siblings if s.get("parent_id") == task_id]
        task["subtasks"] = subtasks
        return {"ok": True, "task": task}

    def search_tasks(
        self,
        *,
        query: str,
        account_ref: str = "",
        tasklist_id: str = "",
        status: str = "",
        limit: int = 50,
    ) -> dict[str, Any]:
        pol = self._policy()
        aid = self.auth.resolve_account_id(account_ref, required=False) if account_ref else ""
        if aid:
            assert_allowed(account_id=aid, tasklist_id=tasklist_id, state_dir=self.state_dir)
        hits = self.vault.search_fts(query, account_id=aid, tasklist_id=tasklist_id, status=status, limit=limit, policy=pol)
        return {"ok": True, "query": query, "count": len(hits), "results": hits}

    # ── Tasks Mutations (ALL dry_run=True by default!) ─────────────────────────

    def _ensure_default_list(self, account_id: str, tasklist_id: str) -> str:
        if tasklist_id and tasklist_id != "@default":
            return tasklist_id
        existing = self.vault.list_tasklists(account_id=account_id)
        if existing:
            return existing[0]["tasklist_id"]
        if self._is_local_only_account(account_id):
            created = self.vault.upsert_tasklist(account_id, {"id": "default", "title": "My Tasks", "updated": _now_iso()})
            return created["tasklist_id"]
        return "@default"

    def create_task(
        self,
        *,
        title: str,
        tasklist_id: str = "@default",
        notes: str = "",
        due_date: str | None = None,
        reminder_at: str | None = None,
        parent_task_id: str | None = None,
        previous_task_id: str | None = None,
        account_ref: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Task `title` is required.")
        aid = self.auth.resolve_account_id(account_ref, required=False)
        resolved_list = self._ensure_default_list(aid, tasklist_id)
        assert_allowed(account_id=aid, tasklist_id=resolved_list, state_dir=self.state_dir)
        norm_due = normalize_due_rfc3339(due_date) if due_date else None

        preview = {
            "action": "create_task",
            "account_id": aid,
            "tasklist_id": resolved_list,
            "title": clean_title,
            "notes": notes or "",
            "due": norm_due or "",
            "reminder_at": (reminder_at or "").strip(),
            "parent_task_id": parent_task_id or "",
            "previous_task_id": previous_task_id or "",
            "mode": "local" if self._is_local_only_account(aid) else "google_tasks_api_v1",
        }
        if dry_run or not confirm:
            self.vault.record_audit(account_id=aid, action="create_task", dry_run=True, payload=preview)
            return {
                "ok": True,
                "dry_run": True,
                "requires_confirmation": True,
                "preview": preview,
                "message": "Dry-run preview only. Pass `dry_run=False, confirm=True` to create this task.",
            }

        if self._is_local_only_account(aid):
            created = {
                "id": f"tsk-{uuid.uuid4().hex[:10]}",
                "title": clean_title,
                "notes": embed_reminder_in_notes(notes, reminder_at) if reminder_at else (notes or ""),
                "status": "needsAction",
                "due": norm_due or "",
                "parent": parent_task_id or "",
                "position": f"{int(dt.datetime.now(dt.timezone.utc).timestamp())}",
                "updated": _now_iso(),
            }
        else:
            created = self.client.insert_task(
                resolved_list,
                title=clean_title,
                notes=notes,
                due=norm_due,
                reminder_at=reminder_at,
                parent=parent_task_id,
                previous=previous_task_id,
                account_ref=aid,
            )
        stored = self.vault.upsert_task(aid, resolved_list, created)
        self.vault.record_audit(account_id=aid, action="create_task", target_id=stored.get("task_id", ""), dry_run=False, payload=stored)
        return {"ok": True, "dry_run": False, "task": stored}

    def update_task(
        self,
        *,
        tasklist_id: str,
        task_id: str,
        title: str | None = None,
        notes: str | None = None,
        due_date: str | None = None,
        clear_due: bool = False,
        reminder_at: str | None = None,
        status: str | None = None,
        account_ref: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        if not tasklist_id or not task_id:
            raise ValueError("Both `tasklist_id` and `task_id` are required.")
        aid = self.auth.resolve_account_id(account_ref, required=False)
        assert_allowed(account_id=aid, tasklist_id=tasklist_id, state_dir=self.state_dir)
        norm_due = None if clear_due else (normalize_due_rfc3339(due_date) if due_date else None)
        if status is not None and status not in ("needsAction", "completed"):
            raise ValueError("`status` must be 'needsAction' or 'completed'.")

        existing = self.vault.get_task(aid, tasklist_id, task_id)
        changes: dict[str, Any] = {}
        if title is not None:
            changes["title"] = title.strip()
        if notes is not None:
            changes["notes"] = notes
        if clear_due:
            changes["due"] = ""
        elif norm_due is not None:
            changes["due"] = norm_due
        if reminder_at is not None:
            changes["reminder_at"] = reminder_at.strip()
        if status is not None:
            changes["status"] = status

        preview = {
            "action": "update_task",
            "account_id": aid,
            "tasklist_id": tasklist_id,
            "task_id": task_id,
            "current_title": (existing or {}).get("title") or "",
            "changes": changes,
        }
        if dry_run or not confirm:
            self.vault.record_audit(account_id=aid, action="update_task", target_id=task_id, dry_run=True, payload=preview)
            return {
                "ok": True,
                "dry_run": True,
                "requires_confirmation": True,
                "preview": preview,
                "message": "Dry-run preview only. Pass `dry_run=False, confirm=True` to update this task.",
            }

        eff_notes = notes if notes is not None else ((existing or {}).get("notes") or "")
        if self._is_local_only_account(aid):
            base = dict(existing or {"id": task_id, "title": title or "Untitled", "status": "needsAction"})
            merged = {
                "id": task_id,
                "title": title.strip() if title is not None else base.get("title", ""),
                "notes": embed_reminder_in_notes(eff_notes, reminder_at) if reminder_at is not None else eff_notes,
                "status": status if status is not None else base.get("status", "needsAction"),
                "due": "" if clear_due else (norm_due if norm_due is not None else base.get("due", "")),
                "completed": _now_iso() if status == "completed" else ("" if status == "needsAction" else base.get("completed_at", "")),
                "parent": base.get("parent_id", ""),
                "position": base.get("position", ""),
                "updated": _now_iso(),
            }
        else:
            merged = self.client.patch_task(
                tasklist_id,
                task_id,
                title=title,
                notes=eff_notes if (notes is not None or reminder_at is not None) else None,
                due=norm_due,
                clear_due=clear_due,
                reminder_at=reminder_at,
                status=status,
                completed=_now_iso() if status == "completed" else None,
                account_ref=aid,
            )
        stored = self.vault.upsert_task(aid, tasklist_id, merged)
        self.vault.record_audit(account_id=aid, action="update_task", target_id=task_id, dry_run=False, payload=stored)
        return {"ok": True, "dry_run": False, "task": stored}

    def complete_task(
        self,
        *,
        tasklist_id: str,
        task_id: str,
        completed: bool = True,
        cascade_subtasks: bool = False,
        account_ref: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        target_status = "completed" if completed else "needsAction"
        aid = self.auth.resolve_account_id(account_ref, required=False)
        assert_allowed(account_id=aid, tasklist_id=tasklist_id, state_dir=self.state_dir)

        subtask_ids: list[str] = []
        if cascade_subtasks:
            siblings = self.vault.list_tasks(account_id=aid, tasklist_id=tasklist_id, as_tree=False)
            subtask_ids = [s["task_id"] for s in siblings if s.get("parent_id") == task_id]

        if dry_run or not confirm:
            preview = {
                "action": "complete_task" if completed else "reopen_task",
                "account_id": aid,
                "tasklist_id": tasklist_id,
                "task_id": task_id,
                "target_status": target_status,
                "cascade_subtask_ids": subtask_ids,
            }
            self.vault.record_audit(account_id=aid, action=preview["action"], target_id=task_id, dry_run=True, payload=preview)
            return {
                "ok": True,
                "dry_run": True,
                "requires_confirmation": True,
                "preview": preview,
                "message": "Dry-run preview only. Pass `dry_run=False, confirm=True` to apply status change.",
            }

        primary = self.update_task(
            tasklist_id=tasklist_id,
            task_id=task_id,
            status=target_status,
            account_ref=aid,
            dry_run=False,
            confirm=True,
        )
        cascaded: list[dict[str, Any]] = []
        for sub_id in subtask_ids:
            sub_res = self.update_task(
                tasklist_id=tasklist_id,
                task_id=sub_id,
                status=target_status,
                account_ref=aid,
                dry_run=False,
                confirm=True,
            )
            cascaded.append(sub_res["task"])
        return {"ok": True, "dry_run": False, "task": primary["task"], "cascaded_subtasks": cascaded}

    def move_task(
        self,
        *,
        tasklist_id: str,
        task_id: str,
        parent_task_id: str | None = None,
        previous_task_id: str | None = None,
        destination_tasklist_id: str | None = None,
        account_ref: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        aid = self.auth.resolve_account_id(account_ref, required=False)
        assert_allowed(account_id=aid, tasklist_id=tasklist_id, state_dir=self.state_dir)
        if destination_tasklist_id:
            assert_allowed(account_id=aid, tasklist_id=destination_tasklist_id, state_dir=self.state_dir)

        preview = {
            "action": "move_task",
            "account_id": aid,
            "tasklist_id": tasklist_id,
            "task_id": task_id,
            "parent_task_id": parent_task_id or "",
            "previous_task_id": previous_task_id or "",
            "destination_tasklist_id": destination_tasklist_id or tasklist_id,
        }
        if dry_run or not confirm:
            self.vault.record_audit(account_id=aid, action="move_task", target_id=task_id, dry_run=True, payload=preview)
            return {
                "ok": True,
                "dry_run": True,
                "requires_confirmation": True,
                "preview": preview,
                "message": "Dry-run preview only. Pass `dry_run=False, confirm=True` to move/reparent this task.",
            }

        dest_list = destination_tasklist_id or tasklist_id
        existing = self.vault.get_task(aid, tasklist_id, task_id)
        if self._is_local_only_account(aid):
            moved = {
                "id": task_id,
                "title": (existing or {}).get("title") or "Untitled",
                "notes": (existing or {}).get("notes") or "",
                "status": (existing or {}).get("status") or "needsAction",
                "due": (existing or {}).get("due") or "",
                "parent": parent_task_id or "",
                "position": (existing or {}).get("position") or "",
                "updated": _now_iso(),
            }
        else:
            moved = self.client.move_task(
                tasklist_id,
                task_id,
                parent=parent_task_id,
                previous=previous_task_id,
                destination_tasklist=destination_tasklist_id,
                account_ref=aid,
            )
        if dest_list != tasklist_id:
            self.vault.mark_task_deleted(aid, tasklist_id, task_id)
        stored = self.vault.upsert_task(aid, dest_list, moved)
        self.vault.record_audit(account_id=aid, action="move_task", target_id=task_id, dry_run=False, payload=stored)
        return {"ok": True, "dry_run": False, "task": stored}

    def delete_task(
        self,
        *,
        tasklist_id: str,
        task_id: str,
        account_ref: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        aid = self.auth.resolve_account_id(account_ref, required=False)
        assert_allowed(account_id=aid, tasklist_id=tasklist_id, state_dir=self.state_dir)
        existing = self.vault.get_task(aid, tasklist_id, task_id)
        preview = {
            "action": "delete_task",
            "account_id": aid,
            "tasklist_id": tasklist_id,
            "task_id": task_id,
            "title": (existing or {}).get("title") or "",
            "vault_chain_of_custody": "Preserved non-destructively with `deleted_remotely_at`.",
        }
        if dry_run or not confirm:
            self.vault.record_audit(account_id=aid, action="delete_task", target_id=task_id, dry_run=True, payload=preview)
            return {
                "ok": True,
                "dry_run": True,
                "requires_confirmation": True,
                "preview": preview,
                "message": "Dry-run preview only. Pass `dry_run=False, confirm=True` to delete this task.",
            }

        if not self._is_local_only_account(aid):
            self.client.delete_task(tasklist_id, task_id, account_ref=aid)
        self.vault.mark_task_deleted(aid, tasklist_id, task_id)
        self.vault.record_audit(account_id=aid, action="delete_task", target_id=task_id, dry_run=False, payload=preview)
        return {"ok": True, "dry_run": False, "deleted_task_id": task_id, "vault_history_preserved": True}

    def clear_completed(
        self,
        *,
        tasklist_id: str,
        account_ref: str = "",
        dry_run: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        aid = self.auth.resolve_account_id(account_ref, required=False)
        assert_allowed(account_id=aid, tasklist_id=tasklist_id, state_dir=self.state_dir)
        completed = self.vault.list_tasks(account_id=aid, tasklist_id=tasklist_id, status="completed", as_tree=False)
        preview = {
            "action": "clear_completed",
            "account_id": aid,
            "tasklist_id": tasklist_id,
            "completed_count": len(completed),
            "task_ids": [t["task_id"] for t in completed[:50]],
        }
        if dry_run or not confirm:
            self.vault.record_audit(account_id=aid, action="clear_completed", target_id=tasklist_id, dry_run=True, payload=preview)
            return {
                "ok": True,
                "dry_run": True,
                "requires_confirmation": True,
                "preview": preview,
                "message": "Dry-run preview only. Pass `dry_run=False, confirm=True` to clear completed tasks.",
            }

        if not self._is_local_only_account(aid):
            self.client.clear_completed(tasklist_id, account_ref=aid)
        cleared = 0
        for t in completed:
            if self.vault.mark_task_deleted(aid, tasklist_id, t["task_id"]):
                cleared += 1
        self.vault.record_audit(account_id=aid, action="clear_completed", target_id=tasklist_id, dry_run=False, payload={"cleared": cleared})
        return {"ok": True, "dry_run": False, "cleared_count": cleared, "vault_history_preserved": True}

    # ── Calendar Due-Date Sidecar & Export ─────────────────────────────────────

    def calendar_sidecar(
        self,
        *,
        account_ref: str = "",
        date_str: str = "",
        include_calendar_events: bool = True,
        block_minutes: int | None = None,
    ) -> dict[str, Any]:
        pol = self._policy()
        aid = self.auth.resolve_account_id(account_ref, required=False) if account_ref else ""
        if aid:
            assert_allowed(account_id=aid, state_dir=self.state_dir)
        target_d = dt.date.fromisoformat(date_str[:10]) if date_str.strip() else dt.date.today()
        return build_calendar_sidecar_report(
            self.vault,
            self.auth,
            account_id=aid,
            target_date=target_d,
            include_calendar_events=include_calendar_events,
            block_minutes=block_minutes,
            policy=pol,
        )

    def export_tasks(
        self,
        *,
        fmt: str = "json",
        account_ref: str = "",
        tasklist_id: str = "",
        include_completed: bool = True,
        output_path: str | None = None,
    ) -> dict[str, Any]:
        pol = self._policy()
        aid = self.auth.resolve_account_id(account_ref, required=False) if account_ref else ""
        if aid:
            assert_allowed(account_id=aid, tasklist_id=tasklist_id, state_dir=self.state_dir)
        out_p = Path(output_path).expanduser().resolve() if output_path else None
        return self.vault.export_vault(
            fmt=fmt,
            account_id=aid,
            tasklist_id=tasklist_id,
            include_completed=include_completed,
            output_path=out_p,
            policy=pol,
        )
