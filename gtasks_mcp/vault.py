"""Local-First SQLite FTS5 Vault with SHA-256 Chain-of-Custody for Roshi's Google Tasks MCP.

Features:
- Non-destructive storage: remote edits preserve `original_title`, `original_notes`, and
  `edit_history_json`; remote deletions set `deleted_remotely_at` without erasing history.
- Hierarchical subtask tree reconstruction (`build_subtask_tree`).
- Fast multi-account SQLite FTS5 full-text search across titles, notes, task lists, and due dates.
- Due-date bucketing (`overdue`, `today`, `upcoming`, `no_due_date`, `completed`).
- SHA-256 verified JSON, Markdown, and CSV export bundles.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from .client import extract_reminder_from_notes
from .config import get_exports_dir, get_vault_db_path
from .policy import is_account_ignored, is_tasklist_ignored, sanitize_task_dict


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _sha256_obj(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def parse_due_date(due_str: str | None) -> dt.date | None:
    if not due_str:
        return None
    s = str(due_str).strip()
    if len(s) >= 10:
        try:
            return dt.date.fromisoformat(s[:10])
        except ValueError:
            return None
    return None


def classify_due_bucket(status: str, due_str: str | None, *, today: dt.date | None = None) -> str:
    if str(status or "").lower() == "completed":
        return "completed"
    due_d = parse_due_date(due_str)
    if due_d is None:
        return "no_due_date"
    ref_today = today or dt.date.today()
    if due_d < ref_today:
        return "overdue"
    if due_d == ref_today:
        return "today"
    return "upcoming"


def build_subtask_tree(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Assemble nested `subtasks: [...]` hierarchy from flat Google Tasks rows."""
    by_id: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    for t in tasks:
        node = dict(t)
        node["subtasks"] = []
        key = f"{node.get('account_id', '')}:{node.get('tasklist_id', '')}:{node.get('task_id', '')}"
        by_id[key] = node
        ordered.append(node)

    roots: list[dict[str, Any]] = []
    for node in ordered:
        pid = str(node.get("parent_id") or "").strip()
        pkey = f"{node.get('account_id', '')}:{node.get('tasklist_id', '')}:{pid}"
        if pid and pkey in by_id and pkey != f"{node.get('account_id', '')}:{node.get('tasklist_id', '')}:{node.get('task_id', '')}":
            by_id[pkey]["subtasks"].append(node)
        else:
            roots.append(node)
    return roots


class TasksVault:
    """SQLite FTS5 local vault for multi-account Google Tasks & offline task lists."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or get_vault_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasklists (
                    account_id TEXT NOT NULL,
                    tasklist_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    etag TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT '',
                    deleted_remotely_at TEXT NOT NULL DEFAULT '',
                    sha256 TEXT NOT NULL DEFAULT '',
                    raw_json TEXT NOT NULL DEFAULT '{}',
                    synced_at REAL NOT NULL,
                    PRIMARY KEY (account_id, tasklist_id)
                );

                CREATE TABLE IF NOT EXISTS tasks (
                    account_id TEXT NOT NULL,
                    tasklist_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    parent_id TEXT NOT NULL DEFAULT '',
                    position TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'needsAction',
                    due TEXT NOT NULL DEFAULT '',
                    reminder_at TEXT NOT NULL DEFAULT '',
                    completed_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT '',
                    etag TEXT NOT NULL DEFAULT '',
                    links_json TEXT NOT NULL DEFAULT '[]',
                    original_title TEXT NOT NULL DEFAULT '',
                    original_notes TEXT NOT NULL DEFAULT '',
                    edit_history_json TEXT NOT NULL DEFAULT '[]',
                    deleted_remotely_at TEXT NOT NULL DEFAULT '',
                    sha256 TEXT NOT NULL DEFAULT '',
                    raw_json TEXT NOT NULL DEFAULT '{}',
                    synced_at REAL NOT NULL,
                    PRIMARY KEY (account_id, tasklist_id, task_id)
                );

                CREATE INDEX IF NOT EXISTS idx_tasks_due ON tasks(due);
                CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
                CREATE INDEX IF NOT EXISTS idx_tasks_parent ON tasks(account_id, tasklist_id, parent_id);

                CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(
                    task_uid UNINDEXED,
                    account_id,
                    tasklist_title,
                    title,
                    notes,
                    status,
                    due,
                    reminder_at
                );

                CREATE TABLE IF NOT EXISTS sync_meta (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    event_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_id TEXT NOT NULL DEFAULT '',
                    dry_run INTEGER NOT NULL DEFAULT 1,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.commit()
        finally:
            conn.close()

    def _task_uid(self, account_id: str, tasklist_id: str, task_id: str) -> str:
        return f"{account_id}::{tasklist_id}::{task_id}"

    # ── Task Lists ─────────────────────────────────────────────────────────────

    def upsert_tasklist(self, account_id: str, tl: dict[str, Any]) -> dict[str, Any]:
        tl_id = str(tl.get("id") or tl.get("tasklist_id") or f"local-{uuid.uuid4().hex[:10]}")
        title = str(tl.get("title") or "Untitled List")
        etag = str(tl.get("etag") or "")
        updated = str(tl.get("updated") or tl.get("updated_at") or _now_iso())
        digest = _sha256_obj({"account_id": account_id, "id": tl_id, "title": title, "updated": updated})
        now = time.time()
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO tasklists
                (account_id, tasklist_id, title, etag, updated_at, deleted_remotely_at, sha256, raw_json, synced_at)
                VALUES (?, ?, ?, ?, ?, '', ?, ?, ?)
                ON CONFLICT(account_id, tasklist_id) DO UPDATE SET
                    title = excluded.title,
                    etag = excluded.etag,
                    updated_at = excluded.updated_at,
                    deleted_remotely_at = '',
                    sha256 = excluded.sha256,
                    raw_json = excluded.raw_json,
                    synced_at = excluded.synced_at
                """,
                (account_id, tl_id, title, etag, updated, digest, json.dumps(tl, ensure_ascii=False), now),
            )
            conn.commit()
        finally:
            conn.close()
        return {
            "account_id": account_id,
            "tasklist_id": tl_id,
            "title": title,
            "updated_at": updated,
            "sha256": digest,
        }

    def mark_tasklist_deleted(self, account_id: str, tasklist_id: str) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE tasklists SET deleted_remotely_at = ? WHERE account_id = ? AND tasklist_id = ?",
                (_now_iso(), account_id, tasklist_id),
            )
            conn.commit()
        finally:
            conn.close()

    def list_tasklists(
        self,
        *,
        account_id: str = "",
        include_deleted: bool = False,
        policy: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            sql = """
                SELECT tl.account_id, tl.tasklist_id, tl.title, tl.etag, tl.updated_at,
                       tl.deleted_remotely_at, tl.sha256, tl.synced_at,
                       (SELECT COUNT(*) FROM tasks t
                        WHERE t.account_id = tl.account_id AND t.tasklist_id = tl.tasklist_id
                          AND t.deleted_remotely_at = '' AND t.status != 'completed') AS open_count,
                       (SELECT COUNT(*) FROM tasks t
                        WHERE t.account_id = tl.account_id AND t.tasklist_id = tl.tasklist_id
                          AND t.deleted_remotely_at = '' AND t.status = 'completed') AS completed_count
                FROM tasklists tl WHERE 1=1
            """
            params: list[Any] = []
            if account_id:
                sql += " AND tl.account_id = ?"
                params.append(account_id)
            if not include_deleted:
                sql += " AND tl.deleted_remotely_at = ''"
            sql += " ORDER BY tl.account_id ASC, lower(tl.title) ASC"
            rows = conn.execute(sql, params).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                if policy:
                    if is_account_ignored(r["account_id"], policy):
                        continue
                    if is_tasklist_ignored(r["tasklist_id"], r["title"], policy):
                        continue
                out.append(
                    {
                        "account_id": r["account_id"],
                        "tasklist_id": r["tasklist_id"],
                        "title": r["title"],
                        "updated_at": r["updated_at"],
                        "deleted_remotely_at": r["deleted_remotely_at"],
                        "sha256": r["sha256"],
                        "open_count": int(r["open_count"] or 0),
                        "completed_count": int(r["completed_count"] or 0),
                    }
                )
            return out
        finally:
            conn.close()

    # ── Tasks (Non-Destructive Upsert + Edit History) ──────────────────────────

    def upsert_task(
        self,
        account_id: str,
        tasklist_id: str,
        task: dict[str, Any],
        *,
        tasklist_title: str = "",
    ) -> dict[str, Any]:
        task_id = str(task.get("id") or task.get("task_id") or f"tsk-{uuid.uuid4().hex[:10]}")
        parent_id = str(task.get("parent") or task.get("parent_id") or "")
        position = str(task.get("position") or "")
        title = str(task.get("title") or "")
        raw_notes = str(task.get("notes") or "")
        reminder_extracted, clean_notes = extract_reminder_from_notes(raw_notes)
        reminder_at = str(task.get("reminder_at") or reminder_extracted or "")
        status = str(task.get("status") or "needsAction")
        due = str(task.get("due") or "")
        completed_at = str(task.get("completed") or task.get("completed_at") or "")
        updated_at = str(task.get("updated") or task.get("updated_at") or _now_iso())
        etag = str(task.get("etag") or "")
        links = task.get("links") or []
        deleted_at = _now_iso() if task.get("deleted") else ""
        digest = _sha256_obj(
            {
                "account_id": account_id,
                "tasklist_id": tasklist_id,
                "task_id": task_id,
                "parent_id": parent_id,
                "title": title,
                "notes": clean_notes,
                "status": status,
                "due": due,
                "reminder_at": reminder_at,
                "completed_at": completed_at,
            }
        )
        now = time.time()
        conn = self._connect()
        try:
            if not tasklist_title:
                tl_row = conn.execute(
                    "SELECT title FROM tasklists WHERE account_id = ? AND tasklist_id = ?",
                    (account_id, tasklist_id),
                ).fetchone()
                tasklist_title = str(tl_row["title"]) if tl_row else tasklist_id

            existing = conn.execute(
                """
                SELECT title, notes, status, due, original_title, original_notes, edit_history_json
                FROM tasks WHERE account_id = ? AND tasklist_id = ? AND task_id = ?
                """,
                (account_id, tasklist_id, task_id),
            ).fetchone()

            if existing:
                orig_title = str(existing["original_title"] or existing["title"])
                orig_notes = str(existing["original_notes"] or existing["notes"])
                try:
                    history = json.loads(existing["edit_history_json"] or "[]")
                    if not isinstance(history, list):
                        history = []
                except Exception:
                    history = []
                if (
                    existing["title"] != title
                    or existing["notes"] != clean_notes
                    or existing["status"] != status
                    or existing["due"] != due
                ):
                    history.append(
                        {
                            "at": _now_iso(),
                            "prev_title": existing["title"],
                            "prev_notes": existing["notes"],
                            "prev_status": existing["status"],
                            "prev_due": existing["due"],
                        }
                    )
                    history = history[-30:]
            else:
                orig_title = title
                orig_notes = clean_notes
                history = []

            conn.execute(
                """
                INSERT INTO tasks
                (account_id, tasklist_id, task_id, parent_id, position, title, notes, status, due,
                 reminder_at, completed_at, updated_at, etag, links_json, original_title, original_notes,
                 edit_history_json, deleted_remotely_at, sha256, raw_json, synced_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, tasklist_id, task_id) DO UPDATE SET
                    parent_id = excluded.parent_id,
                    position = excluded.position,
                    title = excluded.title,
                    notes = excluded.notes,
                    status = excluded.status,
                    due = excluded.due,
                    reminder_at = excluded.reminder_at,
                    completed_at = excluded.completed_at,
                    updated_at = excluded.updated_at,
                    etag = excluded.etag,
                    links_json = excluded.links_json,
                    original_title = excluded.original_title,
                    original_notes = excluded.original_notes,
                    edit_history_json = excluded.edit_history_json,
                    deleted_remotely_at = excluded.deleted_remotely_at,
                    sha256 = excluded.sha256,
                    raw_json = excluded.raw_json,
                    synced_at = excluded.synced_at
                """,
                (
                    account_id,
                    tasklist_id,
                    task_id,
                    parent_id,
                    position,
                    title,
                    clean_notes,
                    status,
                    due,
                    reminder_at,
                    completed_at,
                    updated_at,
                    etag,
                    json.dumps(links, ensure_ascii=False),
                    orig_title,
                    orig_notes,
                    json.dumps(history, ensure_ascii=False),
                    deleted_at,
                    digest,
                    json.dumps(task, ensure_ascii=False),
                    now,
                ),
            )
            uid = self._task_uid(account_id, tasklist_id, task_id)
            conn.execute("DELETE FROM tasks_fts WHERE task_uid = ?", (uid,))
            conn.execute(
                """
                INSERT INTO tasks_fts
                (task_uid, account_id, tasklist_title, title, notes, status, due, reminder_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (uid, account_id, tasklist_title, title, clean_notes, status, due, reminder_at),
            )
            conn.commit()
        finally:
            conn.close()

        return self.get_task(account_id, tasklist_id, task_id) or {}

    def mark_task_deleted(self, account_id: str, tasklist_id: str, task_id: str) -> bool:
        """Non-destructively mark a task deleted remotely while preserving its history & original text."""
        conn = self._connect()
        try:
            cur = conn.execute(
                """
                UPDATE tasks SET deleted_remotely_at = ?
                WHERE account_id = ? AND tasklist_id = ? AND task_id = ? AND deleted_remotely_at = ''
                """,
                (_now_iso(), account_id, tasklist_id, task_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def reconcile_missing_tasks(self, account_id: str, tasklist_id: str, active_task_ids: set[str]) -> int:
        """Mark vaulted tasks absent from a full remote sync as `deleted_remotely_at` without erasing rows."""
        conn = self._connect()
        marked = 0
        try:
            rows = conn.execute(
                "SELECT task_id FROM tasks WHERE account_id = ? AND tasklist_id = ? AND deleted_remotely_at = ''",
                (account_id, tasklist_id),
            ).fetchall()
            now_iso = _now_iso()
            for r in rows:
                if r["task_id"] not in active_task_ids:
                    conn.execute(
                        "UPDATE tasks SET deleted_remotely_at = ? WHERE account_id = ? AND tasklist_id = ? AND task_id = ?",
                        (now_iso, account_id, tasklist_id, r["task_id"]),
                    )
                    marked += 1
            conn.commit()
        finally:
            conn.close()
        return marked

    def _row_to_task(self, r: sqlite3.Row, *, today: dt.date | None = None) -> dict[str, Any]:
        try:
            links = json.loads(r["links_json"] or "[]")
        except Exception:
            links = []
        try:
            edit_history = json.loads(r["edit_history_json"] or "[]")
        except Exception:
            edit_history = []
        due_bucket = classify_due_bucket(r["status"], r["due"], today=today)
        return {
            "account_id": r["account_id"],
            "tasklist_id": r["tasklist_id"],
            "tasklist_title": r["tasklist_title"] if "tasklist_title" in r.keys() else r["tasklist_id"],
            "task_id": r["task_id"],
            "parent_id": r["parent_id"],
            "position": r["position"],
            "title": r["title"],
            "notes": r["notes"],
            "status": r["status"],
            "due": r["due"],
            "due_date": r["due"][:10] if r["due"] else "",
            "due_bucket": due_bucket,
            "reminder_at": r["reminder_at"],
            "completed_at": r["completed_at"],
            "updated_at": r["updated_at"],
            "links": links,
            "original_title": r["original_title"],
            "original_notes": r["original_notes"],
            "edit_history": edit_history,
            "deleted_remotely_at": r["deleted_remotely_at"],
            "sha256": r["sha256"],
        }

    def get_task(
        self,
        account_id: str,
        tasklist_id: str,
        task_id: str,
        *,
        policy: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT t.*, COALESCE(tl.title, t.tasklist_id) AS tasklist_title
                FROM tasks t
                LEFT JOIN tasklists tl ON tl.account_id = t.account_id AND tl.tasklist_id = t.tasklist_id
                WHERE t.account_id = ? AND t.tasklist_id = ? AND t.task_id = ?
                """,
                (account_id, tasklist_id, task_id),
            ).fetchone()
            if not row:
                return None
            if policy:
                if is_account_ignored(row["account_id"], policy) or is_tasklist_ignored(
                    row["tasklist_id"], row["tasklist_title"], policy
                ):
                    return None
                return sanitize_task_dict(self._row_to_task(row), policy)
            return self._row_to_task(row)
        finally:
            conn.close()

    def list_tasks(
        self,
        *,
        account_id: str = "",
        tasklist_id: str = "",
        status: str = "",
        due_bucket: str = "",
        include_deleted: bool = False,
        as_tree: bool = False,
        today: dt.date | None = None,
        limit: int = 500,
        policy: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            sql = """
                SELECT t.*, COALESCE(tl.title, t.tasklist_id) AS tasklist_title
                FROM tasks t
                LEFT JOIN tasklists tl ON tl.account_id = t.account_id AND tl.tasklist_id = t.tasklist_id
                WHERE 1=1
            """
            params: list[Any] = []
            if account_id:
                sql += " AND t.account_id = ?"
                params.append(account_id)
            if tasklist_id:
                sql += " AND t.tasklist_id = ?"
                params.append(tasklist_id)
            if status:
                sql += " AND t.status = ?"
                params.append(status)
            if not include_deleted:
                sql += " AND t.deleted_remotely_at = ''"
            sql += " ORDER BY CASE WHEN t.due = '' THEN 1 ELSE 0 END ASC, t.due ASC, t.position ASC, t.updated_at DESC LIMIT ?"
            params.append(max(1, min(2000, int(limit))))
            rows = conn.execute(sql, params).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                if policy:
                    if is_account_ignored(r["account_id"], policy):
                        continue
                    if is_tasklist_ignored(r["tasklist_id"], r["tasklist_title"], policy):
                        continue
                item = self._row_to_task(r, today=today)
                if due_bucket and due_bucket != "all" and item["due_bucket"] != due_bucket:
                    continue
                if policy:
                    item = sanitize_task_dict(item, policy)
                out.append(item)
            return build_subtask_tree(out) if as_tree else out
        finally:
            conn.close()

    def search_fts(
        self,
        query: str,
        *,
        account_id: str = "",
        tasklist_id: str = "",
        status: str = "",
        include_deleted: bool = False,
        limit: int = 50,
        policy: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        clean = " ".join(tok for tok in re.sub(r'["\'*():^]', " ", query or "").split() if tok)
        if not clean:
            return self.list_tasks(
                account_id=account_id,
                tasklist_id=tasklist_id,
                status=status,
                include_deleted=include_deleted,
                limit=limit,
                policy=policy,
            )

        fts_expr = " AND ".join(f'"{t}"*' for t in clean.split()[:10])
        conn = self._connect()
        try:
            sql = """
                SELECT t.*, COALESCE(tl.title, t.tasklist_id) AS tasklist_title
                FROM tasks_fts f
                JOIN tasks t ON (t.account_id || '::' || t.tasklist_id || '::' || t.task_id) = f.task_uid
                LEFT JOIN tasklists tl ON tl.account_id = t.account_id AND tl.tasklist_id = t.tasklist_id
                WHERE tasks_fts MATCH ?
            """
            params: list[Any] = [fts_expr]
            if account_id:
                sql += " AND t.account_id = ?"
                params.append(account_id)
            if tasklist_id:
                sql += " AND t.tasklist_id = ?"
                params.append(tasklist_id)
            if status:
                sql += " AND t.status = ?"
                params.append(status)
            if not include_deleted:
                sql += " AND t.deleted_remotely_at = ''"
            sql += " ORDER BY bm25(tasks_fts) ASC, t.updated_at DESC LIMIT ?"
            params.append(max(1, min(500, int(limit))))
            rows = conn.execute(sql, params).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                if policy:
                    if is_account_ignored(r["account_id"], policy):
                        continue
                    if is_tasklist_ignored(r["tasklist_id"], r["tasklist_title"], policy):
                        continue
                item = self._row_to_task(r)
                if policy:
                    item = sanitize_task_dict(item, policy)
                out.append(item)
            return out
        finally:
            conn.close()

    # ── Audit, Sync Meta, Stats & SHA-256 Exports ──────────────────────────────

    def record_audit(
        self,
        *,
        account_id: str,
        action: str,
        target_id: str = "",
        dry_run: bool = True,
        payload: dict[str, Any] | None = None,
    ) -> str:
        ev_id = f"aud-{uuid.uuid4().hex[:12]}"
        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO audit_log (event_id, account_id, action, target_id, dry_run, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ev_id,
                    account_id,
                    action,
                    target_id,
                    1 if dry_run else 0,
                    json.dumps(payload or {}, ensure_ascii=False),
                    _now_iso(),
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return ev_id

    def set_meta(self, key: str, value: dict[str, Any]) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO sync_meta (key, value_json, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(value, ensure_ascii=False), time.time()),
            )
            conn.commit()
        finally:
            conn.close()

    def get_meta(self, key: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT value_json FROM sync_meta WHERE key = ?", (key,)).fetchone()
            if row:
                v = json.loads(row["value_json"])
                if isinstance(v, dict):
                    return v
        except Exception:
            pass
        finally:
            conn.close()
        return None

    def export_vault(
        self,
        *,
        fmt: str = "json",
        account_id: str = "",
        tasklist_id: str = "",
        include_completed: bool = True,
        output_path: Path | None = None,
        policy: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tasks = self.list_tasks(
            account_id=account_id,
            tasklist_id=tasklist_id,
            status="" if include_completed else "needsAction",
            include_deleted=False,
            limit=2000,
            policy=policy,
        )
        tasklists = self.list_tasklists(account_id=account_id, policy=policy)
        clean_fmt = (fmt or "json").strip().lower()
        if clean_fmt not in ("json", "markdown", "md", "csv"):
            raise ValueError(f"Unsupported export format '{fmt}'. Choose json, markdown, or csv.")
        ext = "md" if clean_fmt in ("markdown", "md") else clean_fmt
        out_path = output_path or (get_exports_dir() / f"roshi_tasks_export_{int(time.time())}.{ext}")
        out_path.parent.mkdir(parents=True, exist_ok=True)

        if ext == "json":
            body = json.dumps(
                {
                    "exported_at": _now_iso(),
                    "account_filter": account_id or "all",
                    "tasklist_count": len(tasklists),
                    "task_count": len(tasks),
                    "tasklists": tasklists,
                    "tasks": tasks,
                },
                indent=2,
                ensure_ascii=False,
            )
        elif ext == "md":
            lines = [
                "# Roshi's Google Tasks Vault Export",
                "",
                f"- Exported At: `{_now_iso()}`",
                f"- Task Lists: **{len(tasklists)}** | Tasks: **{len(tasks)}**",
                "",
            ]
            by_list: dict[str, list[dict[str, Any]]] = {}
            for t in tasks:
                by_list.setdefault(f"{t['account_id']} / {t['tasklist_title']}", []).append(t)
            for heading, items in by_list.items():
                lines.append(f"## {heading}")
                lines.append("")
                for t in items:
                    chk = "x" if t["status"] == "completed" else " "
                    indent = "  " if t["parent_id"] else ""
                    due_part = f" _(due {t['due_date']})_" if t["due_date"] else ""
                    rem_part = f" `[reminder: {t['reminder_at']}]`" if t["reminder_at"] else ""
                    lines.append(f"{indent}- [{chk}] **{t['title']}**{due_part}{rem_part}")
                    if t["notes"]:
                        lines.append(f"{indent}  - {t['notes'].replace(chr(10), ' ')}")
                lines.append("")
            body = "\n".join(lines)
        else:
            buf = io.StringIO()
            writer = csv.DictWriter(
                buf,
                fieldnames=[
                    "account_id",
                    "tasklist_title",
                    "task_id",
                    "parent_id",
                    "title",
                    "status",
                    "due_date",
                    "due_bucket",
                    "reminder_at",
                    "notes",
                    "updated_at",
                    "sha256",
                ],
            )
            writer.writeheader()
            for t in tasks:
                writer.writerow({k: t.get(k, "") for k in writer.fieldnames})
            body = buf.getvalue()

        raw_bytes = body.encode("utf-8")
        out_path.write_bytes(raw_bytes)
        file_sha = hashlib.sha256(raw_bytes).hexdigest()
        return {
            "ok": True,
            "format": ext,
            "path": str(out_path),
            "sha256": file_sha,
            "bytes": len(raw_bytes),
            "task_count": len(tasks),
            "tasklist_count": len(tasklists),
        }

    def stats(self, *, today: dt.date | None = None, policy: dict[str, Any] | None = None) -> dict[str, Any]:
        tasks = self.list_tasks(include_deleted=False, limit=2000, today=today, policy=policy)
        lists = self.list_tasklists(include_deleted=False, policy=policy)
        counts = {"overdue": 0, "today": 0, "upcoming": 0, "no_due_date": 0, "completed": 0}
        subtasks = 0
        with_reminders = 0
        by_account: dict[str, int] = {}
        for t in tasks:
            b = t["due_bucket"]
            counts[b] = counts.get(b, 0) + 1
            if t["parent_id"]:
                subtasks += 1
            if t["reminder_at"]:
                with_reminders += 1
            by_account[t["account_id"]] = by_account.get(t["account_id"], 0) + 1
        return {
            "db_path": str(self.db_path),
            "total_tasklists": len(lists),
            "total_tasks": len(tasks),
            "open_tasks": len(tasks) - counts["completed"],
            "completed_tasks": counts["completed"],
            "overdue_tasks": counts["overdue"],
            "due_today_tasks": counts["today"],
            "upcoming_tasks": counts["upcoming"],
            "no_due_date_tasks": counts["no_due_date"],
            "subtasks_count": subtasks,
            "reminders_count": with_reminders,
            "tasks_by_account": by_account,
            "last_sync": self.get_meta("last_sync"),
        }


import re  # noqa: E402
