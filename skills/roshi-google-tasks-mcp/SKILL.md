---
name: roshi-google-tasks-mcp
description: 100% local-first multi-account Google Tasks API v1 MCP, SQLite FTS5 vault, subtask hierarchy, due dates & reminders, dry-run safety guardrails, Google Calendar overdue/today sidecar, CLI (`roshi-tasks-cli`), and Studio dashboard (`https://roshi.tasks.local/`). Use when connecting Google Tasks accounts, syncing or searching tasks/subtasks, creating/updating/completing/moving/deleting tasks safely, or pairing overdue and today's tasks with Google Calendar focus blocks.
---

# Roshi's Google Tasks MCP

A 100% local-first, zero-PII multi-account Google Tasks API v1 MCP server (`https://roshi.tasks.local/`, port `8828`, `auto_start=False`), standalone CLI (`roshi-tasks-cli`), and Zero-Node Studio Dashboard. Works seamlessly across **Hermes**, **OpenClaw**, **goose**, **Cline**, **Continue**, **VS Code**, **Antigravity**, **Codex**, and **Claude Code**.

## 1. Quick Orientation & Multi-Account OAuth Setup

- Run `tasks_doctor()` to inspect OAuth client readiness (zero secrets exposed), connected accounts, SQLite FTS5 vault stats, privacy lock status, hosting mode, and Roshi ecosystem services.
- Configure Google Cloud Desktop OAuth credentials once (encrypted via Windows DPAPI or PBKDF2-HMAC-SHA256):
  - `setup_oauth(client_json_path="/path/to/client_secret.json")` or CLI `roshi-tasks-cli oauth setup --client-json ...`
- Connect one or multiple Google accounts via RFC 8252 loopback OAuth 2.0 PKCE:
  - `connect_account(login_hint="user@example.com", include_calendar_readonly=True, set_default=True)`
  - Repeat `connect_account(...)` for every additional Google account you want managed side-by-side.
- Use `list_accounts()` and `manage_accounts(action="set_default"|"rename"|"add_local"|"remove", ...)` to switch or manage profiles (or set `ROSHI_ACCOUNT` / `AGY_ACCOUNT`).

## 2. Syncing, Reading & Searching the SHA-256 SQLite FTS5 Vault

- `sync_tasks(all_accounts=True)` (or `sync_tasks(account="...")`) pulls all Task Lists and Tasks into `<storage_root>/vault/tasks.db` non-destructively (preserving `original_title`, `original_notes`, `edit_history`, and `deleted_remotely_at` chain-of-custody).
- `list_tasklists(account="...")` returns task lists with live open/completed counts.
- `list_tasks(account="...", tasklist_id="...", due_bucket="overdue"|"today"|"upcoming"|"no_due_date"|"completed"|"all", as_tree=True)` returns hierarchical subtask trees.
- `get_task(tasklist_id="...", task_id="...")` returns full task metadata, subtasks, SHA-256 digest, and edit history.
- `search_tasks(query="quarterly review")` performs instant SQLite FTS5 full-text search across all connected accounts.

## 3. Dry-Run-Safe Task, Subtask, Due-Date & Reminder CRUD

Every mutating operation defaults strictly to **`dry_run=True`** preview. Always show the preview and obtain explicit confirmation before passing `dry_run=False, confirm=True`:

- `create_task(title="...", tasklist_id="@default", notes="...", due_date="2026-12-30", reminder_at="2026-12-30T09:00", parent_task_id="...", dry_run=True)`
- `update_task(tasklist_id="...", task_id="...", title="...", notes="...", due_date="...", reminder_at="...", dry_run=True)`
- `complete_task(tasklist_id="...", task_id="...", completed=True, cascade_subtasks=True, dry_run=True)`
- `move_task(tasklist_id="...", task_id="...", parent_task_id="...", destination_tasklist_id="...", dry_run=True)`
- `delete_task(tasklist_id="...", task_id="...", dry_run=True)` (vault history preserved non-destructively)
- `clear_completed(tasklist_id="...", dry_run=True)`
- `manage_tasklist(action="create"|"update"|"delete", ...)`

## 4. Google Calendar Due-Date Sidecar

- Call `calendar_due_sidecar(account="...", date="YYYY-MM-DD", block_minutes=30)` to gather **overdue** and **due-today** tasks, read Google Calendar events (via `gcalendar` CLI when installed or read-only Calendar API v3), compute conflict-free focus slots inside working hours, and generate strictly `dry_run=True` focus-block proposals.

## 5. Exports, Privacy Lock, Studio Dashboard & Intranet Hosting

- `export_tasks(format="json"|"markdown"|"csv")` writes a SHA-256 verified archive bundle under `<storage_root>/exports/`.
- `manage_privacy_policy(action="status"|"test_redaction"|"update")` enforces ignored accounts/lists and redaction rules (`PolicyLockedError` when CLI-locked via `roshi-tasks-cli privacy lock`).
- `open_dashboard()` launches **Roshi's Google Tasks Studio** at `https://roshi.tasks.local/` with resizable/collapsible side rails, Theater (`T`) and Fullscreen (`F`) modes, and the Zen Mokugyo loader.
- `manage_hosting(action="status"|"enable_intranet"|"disable_intranet"|"rotate_token"|"start")` defaults strictly to `local_only` (`127.0.0.1`) with opt-in Bearer-authenticated Intranet (LAN) QR sharing.

## Roshi / TWiN Ecosystem & Hostname (`roshi.tasks.local`)

- Canonical local hostname: `https://roshi.tasks.local/` (`auto_start=False`, on-demand via `roshi-server-manager-mcp` at `https://roshi.servers.local/`).
- Storage root: `%LOCALAPPDATA%\TWiN\Roshi-MCP\tasks\` (Windows), `~/Library/Application Support/TWiN/Roshi-MCP/tasks/` (macOS), `${XDG_DATA_HOME:-~/.local/share}/TWiN/Roshi-MCP/tasks/` (Linux).
- Delegate any local AI model needs through `roshi-environment-mcp` (`https://roshi.env.local/`) or `roshi-model-manager-mcp` (`https://roshi.models.local/`).
