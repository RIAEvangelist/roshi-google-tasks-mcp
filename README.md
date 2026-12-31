<!-- mcp-name: io.github.RIAEvangelist/roshi-google-tasks-mcp -->

<p align="center">
  <a href="https://riaevangelist.github.io/roshi-google-tasks-mcp/">
    <img src="assets/roshi-google-tasks-mcp-header.png" alt="Roshi's Google Tasks MCP Sanctuary Header" width="100%" />
  </a>
</p>

<h1 align="center">Roshi's Google Tasks MCP</h1>

<p align="center">
  <strong>100% Local-First Multi-Account Google Tasks API v1 MCP · SHA-256 SQLite FTS5 Vault · Subtask Trees · Dry-Run Safety Guardrails · Google Calendar Due-Date Sidecar · CLI &amp; Studio Dashboard</strong>
</p>

<p align="center">
  <a href="https://riaevangelist.github.io/roshi-google-tasks-mcp/"><strong>Documentation Site</strong></a> ·
  <a href="https://riaevangelist.github.io/roshi-google-tasks-mcp/tools.html">MCP Tools &amp; CLI</a> ·
  <a href="https://riaevangelist.github.io/roshi-google-tasks-mcp/workflows.html">Calendar Sidecar &amp; Workflows</a> ·
  <a href="https://riaevangelist.github.io/roshi-google-tasks-mcp/privacy.html">Privacy &amp; Security</a> ·
  <a href="https://github.com/RIAEvangelist/roshi-google-tasks-mcp"><strong>GitHub Repository</strong></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.1.0-d4a853?style=flat-square" alt="Version 0.1.0" />
  <img src="https://img.shields.io/badge/python-%3E%3D3.10-38bdf8?style=flat-square" alt="Python >=3.10" />
  <img src="https://img.shields.io/badge/MCP-stdio%20%7C%20REST-d4a853?style=flat-square" alt="MCP" />
  <img src="https://img.shields.io/badge/AI%20Hosts-Hermes%20%7C%20Antigravity%20%7C%20Claude%20%7C%20Codex%20%7C%20VS%20Code-38bdf8?style=flat-square" alt="Multi-AI Hosts" />
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-08101c?style=flat-square" alt="Cross-Platform" />
  <img src="https://img.shields.io/badge/license-MIT-34d399?style=flat-square" alt="MIT License" />
</p>

<p align="center">
  <strong>Available On:</strong>
  <a href="https://pypi.org/project/roshi-google-tasks-mcp/">PyPI</a> ·
  <a href="https://registry.modelcontextprotocol.io/">Official MCP Registry</a> ·
  <a href="https://glama.ai/mcp/servers/@RIAEvangelist/roshi-google-tasks-mcp">Glama Directory</a>
</p>

> **100% Local-First Notice:** This MCP server is designed to be **installed and run locally on your own machine, device, or private server** — never a third-party cloud SaaS. Your Google OAuth tokens (encrypted via Windows DPAPI or PBKDF2-HMAC-SHA256), task lists, notes, and SQLite FTS5 vault stay strictly on hardware you control. Optional Intranet (LAN) access is strictly opt-in and protected by Bearer + `HttpOnly` cookie authentication.

---

## Key Capabilities

- **Multi-Account Google Tasks API v1 OAuth 2.0 (PKCE):** Connect and sync multiple Google accounts simultaneously with automatic token refresh, `ROSHI_ACCOUNT` / `AGY_ACCOUNT` overrides, and zero plaintext secrets on disk.
- **Non-Destructive SHA-256 SQLite FTS5 Vault:** Full-text instant search across all connected accounts, lists, notes, due dates, and reminders — preserving `original_title`, `original_notes`, `edit_history`, and `deleted_remotely_at` chain-of-custody.
- **Complete Task, Subtask & Reminder CRUD with Dry-Run Guardrails:** Every mutating tool (`create_task`, `update_task`, `complete_task`, `move_task`, `delete_task`, `clear_completed`, `manage_tasklist`) defaults strictly to `dry_run=True` preview before any write executes.
- **Google Calendar Due-Date Sidecar:** Surfaces **overdue** and **due-today** tasks alongside your Google Calendar schedule (`gcalendar` CLI or read-only Calendar API v3) and proposes conflict-free, strictly dry-run focus blocks inside your working hours.
- **Zero-Node Studio Dashboard (`https://roshi.tasks.local/`):** Resizable & collapsible left/right rails, Theater (`T`) and Immersive Fullscreen (`F`) modes, animated Zen Mokugyo loader, PWA install modal, and offline SVG QR Intranet sharing.
- **First-Class Multi-AI & Open-Source Support:** Native MCP (`stdio`), standalone CLI (`roshi-tasks-cli`), and canonical local HTTPS REST API built for **Hermes**, **OpenClaw**, **goose**, **Cline**, **Continue**, **VS Code**, **Antigravity**, **Codex**, and **Claude Code**.

## Quick Install & Setup

### 1. Run via Zero-Touch MCP Bootstrapper (Any MCP Host)

```json
{
  "mcpServers": {
    "roshi-google-tasks-mcp": {
      "command": "python",
      "args": ["bootstrap_mcp.py"]
    }
  }
}
```

### 2. Configure Google OAuth & Sync via CLI (`roshi-tasks-cli`)

```bash
pip install -e .
roshi-tasks-cli oauth setup --client-json /path/to/google_desktop_oauth.json
roshi-tasks-cli oauth connect --login-hint you@example.com --calendar-readonly --set-default
roshi-tasks-cli sync --all
roshi-tasks-cli sidecar
```

### 3. Launch Studio Dashboard

```bash
roshi-tasks-cli hosting register
roshi-tasks-cli hosting open-dashboard
# Opens https://roshi.tasks.local/ (on-demand via Roshi Server Manager)
```

## OS-Native Private Storage Layout

All state, encrypted OAuth tokens, SQLite FTS5 vault, exports, and logs live outside source repositories (overridable via `TWIN_ROSHI_HOME` or `ROSHI_GOOGLE_TASKS_HOME`):

| OS | Default Path |
|---|---|
| **Windows** | `%LOCALAPPDATA%\TWiN\Roshi-MCP\tasks\` |
| **macOS** | `~/Library/Application Support/TWiN/Roshi-MCP/tasks/` |
| **Linux** | `${XDG_DATA_HOME:-~/.local/share}/TWiN/Roshi-MCP/tasks/` |

## Testing

```bash
pytest -q
```

## License

MIT — see [LICENSE](LICENSE).
