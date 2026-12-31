"""Zero-Node local Studio Dashboard & REST API for Roshi's Google Tasks MCP.

Serves `https://roshi.tasks.local/` (default port 8827, local-only by default, opt-in
Intranet LAN sharing via `lan_share.py` with offline SVG QR + `#pair=<token>` HMAC cookie).

Implements full Roshi Studio UX standards:
- Resizable & independently collapsible left navigation rail + right task inspector rail
  (double-click splitter to reset, `localStorage` persisted, matched full-viewport panes).
- Theater Mode (`T`) and Immersive Fullscreen Mode (`F` + `fullscreenchange` + Exit button),
  with keyboard shortcuts cleanly ignored inside input/textarea fields.
- Animated Zen Mokugyo & Mallet Loader (`/assets/mokugyo.png` + `/assets/mokugyo-mallet.png`).
- PWA manifest + Service Worker + canonical-origin-guarded Local Desktop App install modal.
"""

from __future__ import annotations

import json
import mimetypes
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import CANONICAL_HOSTNAME, CANONICAL_URL, DEFAULT_DASHBOARD_PORT, SERVICE_ID, SERVICE_NAME, __version__
from .config import get_public_config, get_state_dir
from .desktop_app import (
    SERVICE_WORKER_JS,
    build_web_manifest,
    get_app_install_status,
    mark_app_install_state,
    open_dashboard_window,
)
from .hosting import (
    disable_intranet,
    enable_intranet,
    get_hosting_status,
    is_loopback_request,
    load_hosting_config,
    rotate_token,
    verify_bearer_token,
)
from .lan_share import bind_http_server_with_fallback, wrap_handler_with_lan_share
from .policy import PolicyLockedError, PolicyViolationError, load_policy, public_policy_summary, redact_text
from .roshi_ecosystem import get_ecosystem_status, register_with_server_manager
from .service import TasksService

ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>Roshi's Google Tasks Studio</title>
<link rel="icon" type="image/png" href="/assets/logo.png" />
<link rel="manifest" href="/manifest.webmanifest" />
<meta name="theme-color" content="#08101c" />
<style>
:root{
  --bg:#08101c; --bg-elev:#0d192b; --card:#101f35; --card-hover:#152843;
  --border:rgba(212,168,83,.24); --border-cyan:rgba(56,189,248,.32);
  --gold:#d4a853; --gold-soft:#f3d58d; --cyan:#38bdf8; --ok:#34d399; --warn:#fbbf24; --danger:#f87171;
  --text:#e6edf7; --muted:#93a6c2;
  --left-w:244px; --right-w:330px;
}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{
  font-family:'Segoe UI',system-ui,-apple-system,sans-serif;
  background:radial-gradient(circle at 18% 0%,#122544 0%,var(--bg) 52%);
  color:var(--text); display:flex; flex-direction:column; overflow:hidden;
}
a{color:var(--cyan);text-decoration:none}
a:hover{text-decoration:underline}

.topbar{
  display:flex;align-items:center;justify-content:space-between;gap:12px;
  padding:10px 18px;background:rgba(8,16,28,.94);border-bottom:1px solid var(--border);
  backdrop-filter:blur(10px);z-index:20;flex-shrink:0;flex-wrap:wrap;
}
.brand{display:flex;align-items:center;gap:11px;min-width:0}
.brand img{width:38px;height:38px;object-fit:contain;filter:drop-shadow(0 0 10px rgba(56,189,248,.3))}
.brand h1{margin:0;font-size:16px;letter-spacing:.3px;color:var(--gold-soft)}
.brand small{display:block;color:var(--muted);font-size:11px}
.top-actions{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:11.5px;font-weight:600;border:1px solid var(--border);background:rgba(16,31,53,.88);color:var(--text)}
.pill.ok{border-color:rgba(52,211,153,.4);color:#6ee7b7}
.pill.warn{border-color:rgba(251,191,36,.45);color:#fde68a}
.pill.danger{border-color:rgba(248,113,113,.5);color:#fca5a5}
.pill.cyan{border-color:var(--border-cyan);color:#7dd3fc}

.btn{cursor:pointer;border:1px solid var(--border);background:linear-gradient(180deg,#172c4a,#101f35);color:var(--text);padding:6px 11px;border-radius:8px;font-size:12px;font-weight:600;transition:.14s;display:inline-flex;align-items:center;gap:5px}
.btn:hover{border-color:var(--gold);transform:translateY(-1px)}
.btn.primary{background:linear-gradient(135deg,#c9973b,#d4a853);color:#08101c;border-color:#f3d58d}
.btn.cyan{border-color:var(--border-cyan);color:#bae6fd}
.btn.danger{border-color:rgba(248,113,113,.5);color:#fca5a5}
.btn.active-mode{border-color:var(--gold);box-shadow:0 0 0 1px rgba(212,168,83,.45) inset;color:var(--gold-soft)}
.btn.sm{padding:4px 8px;font-size:11.5px}

/* Multi-column Studio Workspace with Resizable/Collapsible Rails */
.studio{display:flex;flex:1;min-height:0;overflow:hidden;position:relative}
.rail-left{
  width:var(--left-w);min-width:170px;max-width:420px;flex-shrink:0;
  border-right:1px solid var(--border);background:rgba(11,22,38,.82);
  padding:12px 9px;display:flex;flex-direction:column;gap:4px;overflow-y:auto;
}
.rail-right{
  width:var(--right-w);min-width:240px;max-width:520px;flex-shrink:0;
  border-left:1px solid var(--border);background:rgba(11,22,38,.82);
  padding:14px 14px;display:flex;flex-direction:column;gap:10px;overflow-y:auto;
}
.splitter{
  width:6px;flex-shrink:0;cursor:col-resize;background:transparent;
  transition:background .15s;position:relative;z-index:5;
}
.splitter:hover,.splitter.dragging{background:rgba(212,168,83,.35)}
.studio.left-collapsed .rail-left,.studio.left-collapsed #splitLeft{display:none}
.studio.right-collapsed .rail-right,.studio.right-collapsed #splitRight{display:none}
body.theater-mode .rail-left,body.theater-mode .rail-right,body.theater-mode .splitter{display:none!important}
body.theater-mode .topbar small{display:none}

.exit-immersive{
  position:fixed;top:12px;right:16px;z-index:80;display:none;
  background:rgba(8,16,28,.95);border:1px solid var(--gold);color:var(--gold-soft);
  padding:7px 14px;border-radius:999px;font-size:12px;font-weight:700;cursor:pointer;
  box-shadow:0 8px 28px rgba(0,0,0,.6);
}
body.immersive-mode .exit-immersive{display:inline-flex;align-items:center;gap:6px}

.workspace{flex:1;min-width:0;overflow-y:auto;padding:18px 22px}
.nav-section{font-size:10.5px;text-transform:uppercase;letter-spacing:.8px;color:var(--muted);padding:8px 10px 4px;font-weight:700}
.nav-btn{width:100%;text-align:left;background:transparent;border:1px solid transparent;color:var(--muted);padding:8px 11px;border-radius:9px;font-size:12.5px;font-weight:600;cursor:pointer;display:flex;align-items:center;justify-content:space-between;gap:8px}
.nav-btn:hover{background:rgba(212,168,83,.09);color:var(--text)}
.nav-btn.active{background:rgba(212,168,83,.16);border-color:var(--border);color:var(--gold-soft)}
.nav-count{font-size:11px;background:rgba(56,189,248,.14);color:var(--cyan);padding:1px 7px;border-radius:999px}
.nav-count.danger{background:rgba(248,113,113,.16);color:#fca5a5}

.hero-banner{border:1px solid var(--border);border-radius:16px;overflow:hidden;background:var(--card);margin-bottom:16px;display:grid;grid-template-columns:1.15fr 1fr;align-items:center}
.hero-copy{padding:16px 20px}
.hero-copy h2{margin:0 0 6px;color:var(--gold-soft);font-size:19px}
.hero-copy p{margin:0 0 12px;color:var(--muted);font-size:13px;line-height:1.5}
.hero-art{background:#08101c;display:flex;align-items:center;justify-content:center;padding:8px}
.hero-art img{width:100%;height:auto;max-height:210px;object-fit:contain;border-radius:10px}

.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:11px;margin-bottom:16px}
.kpi{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:12px 14px}
.kpi .label{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.6px}
.kpi .val{font-size:24px;font-weight:700;color:var(--gold-soft);margin-top:3px}
.kpi .val.danger{color:#fca5a5}
.kpi .val.cyan{color:#7dd3fc}
.kpi .sub{font-size:11px;color:var(--cyan);margin-top:3px}

.panel{background:var(--card);border:1px solid var(--border);border-radius:13px;padding:15px 17px;margin-bottom:14px}
.panel h3{margin:0 0 11px;color:var(--gold-soft);font-size:15px;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.form-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:9px;margin-bottom:10px}
.field label{display:block;font-size:11px;color:var(--muted);margin-bottom:3px;font-weight:600}
.field input,.field select,.field textarea{width:100%;background:#08101c;border:1px solid var(--border);border-radius:8px;padding:7px 9px;color:var(--text);font-size:12.5px;font-family:inherit}
.field textarea{min-height:68px;resize:vertical}
.field input:focus,.field select:focus,.field textarea:focus{outline:none;border-color:var(--cyan)}

.list{display:flex;flex-direction:column;gap:8px}
.task-row{
  background:rgba(8,16,28,.65);border:1px solid rgba(147,166,194,.16);
  border-radius:10px;padding:10px 13px;display:flex;justify-content:space-between;
  gap:10px;align-items:flex-start;cursor:pointer;transition:.12s;
}
.task-row:hover{border-color:rgba(212,168,83,.45);background:rgba(16,31,53,.88)}
.task-row.selected{border-color:var(--gold);background:rgba(212,168,83,.11)}
.task-row.subtask{margin-left:24px;border-left:2px solid var(--cyan)}
.task-title{font-weight:600;color:var(--text);font-size:13.5px}
.task-title.done{text-decoration:line-through;color:var(--muted)}
.task-sub{color:var(--muted);font-size:12px;margin-top:3px;line-height:1.4}
.tags{display:flex;gap:5px;flex-wrap:wrap;align-items:center}
.tag{font-size:10.5px;padding:2px 7px;border-radius:999px;border:1px solid var(--border-cyan);color:#bae6fd;white-space:nowrap}
.tag.gold{border-color:var(--border);color:var(--gold-soft)}
.tag.ok{border-color:rgba(52,211,153,.45);color:#6ee7b7}
.tag.warn{border-color:rgba(251,191,36,.45);color:#fde68a}
.tag.bad{border-color:rgba(248,113,113,.5);color:#fca5a5}

.search-bar{display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap}
.search-bar input,.search-bar select{background:#08101c;border:1px solid var(--border);border-radius:8px;padding:8px 11px;color:var(--text);font-size:12.5px}
.search-bar input{flex:1;min-width:190px}
.tab{display:none}
.tab.active{display:block}
pre.code{background:#060c16;border:1px solid rgba(56,189,248,.22);border-radius:9px;padding:11px;overflow:auto;font-size:11.5px;color:#cbd5e1;white-space:pre-wrap}
.preview-box{padding:10px 12px;border-radius:9px;border:1px solid rgba(251,191,36,.45);background:rgba(251,191,36,.08);color:#fde68a;font-size:12px;margin-top:8px}
.ok-box{padding:10px 12px;border-radius:9px;border:1px solid rgba(52,211,153,.45);background:rgba(52,211,153,.09);color:#6ee7b7;font-size:12px;margin-top:8px}
.qr-wrap{background:#fff;padding:10px;border-radius:12px;display:inline-block}

/* Zen Mokugyo Loader */
.mokugyo-overlay{position:fixed;inset:0;background:rgba(8,16,28,.76);backdrop-filter:blur(5px);display:none;align-items:center;justify-content:center;z-index:70}
.mokugyo-overlay.show{display:flex}
.mokugyo-card{background:#0d192b;border:1px solid var(--border);border-radius:18px;padding:22px 28px;text-align:center;min-width:280px;box-shadow:0 16px 48px rgba(0,0,0,.55)}
.mokugyo-stage{position:relative;width:128px;height:106px;margin:0 auto 10px}
.mokugyo-fish{position:absolute;left:18px;bottom:6px;width:86px;height:auto;animation:mokugyoPulse 1.1s ease-in-out infinite}
.mokugyo-mallet{position:absolute;right:6px;top:6px;width:62px;height:auto;transform-origin:80% 75%;animation:malletTap 1.1s ease-in-out infinite}
.mokugyo-ripple{position:absolute;left:36px;top:24px;width:48px;height:48px;border-radius:50%;border:2px solid rgba(212,168,83,.65);animation:rippleOut 1.1s ease-out infinite}
@keyframes malletTap{0%,100%{transform:rotate(14deg)}35%{transform:rotate(-20deg)}55%{transform:rotate(8deg)}}
@keyframes mokugyoPulse{0%,100%{transform:scale(1)}36%{transform:scale(1.04,.97)}}
@keyframes rippleOut{0%{transform:scale(.5);opacity:0}35%{transform:scale(.7);opacity:.9}100%{transform:scale(1.8);opacity:0}}

.install-modal{position:fixed;right:18px;bottom:18px;background:#0d192b;border:1px solid var(--gold);border-radius:14px;padding:14px 16px;max-width:340px;box-shadow:0 14px 40px rgba(0,0,0,.6);display:none;z-index:55}
.install-modal.show{display:block}
@media(max-width:980px){
  body{overflow:auto}
  .studio{flex-direction:column;overflow:visible}
  .rail-left,.rail-right{width:100%!important;max-width:none;border:none;border-bottom:1px solid var(--border)}
  .splitter{display:none}
  .hero-banner{grid-template-columns:1fr}
}
</style>
</head>
<body>
<button class="exit-immersive" id="exitImmersiveBtn" onclick="exitImmersive()">Exit Fullscreen (Esc)</button>

<header class="topbar">
  <div class="brand">
    <img src="/assets/logo.png" alt="Roshi Google Tasks MCP" />
    <div>
      <h1>Roshi's Google Tasks Studio</h1>
      <small>100% Local-First · Multi-Account Google Tasks API v1 · SQLite FTS5 Vault · Calendar Sidecar</small>
    </div>
  </div>
  <div class="top-actions">
    <button class="btn sm" id="btnToggleLeft" title="Toggle Left Sidebar" onclick="toggleRail('left')">◀ Rail</button>
    <button class="btn sm" id="btnToggleRight" title="Toggle Inspector Panel" onclick="toggleRail('right')">Inspector ▶</button>
    <button class="btn sm" id="btnTheater" title="Theater Mode (T)" onclick="toggleTheater()">Theater (T)</button>
    <button class="btn sm cyan" id="btnFullscreen" title="Immersive Fullscreen (F)" onclick="toggleFullscreen()">Fullscreen (F)</button>
    <span id="hostingPill" class="pill cyan">LOCAL ONLY</span>
    <button id="installBtn" class="btn sm cyan" style="display:none" onclick="installLocalApp()">Install App</button>
    <button class="btn sm primary" onclick="syncAllAccounts()">Sync All</button>
  </div>
</header>

<div class="studio" id="studioShell">
  <aside class="rail-left" id="railLeft">
    <div class="nav-section">Workspace</div>
    <button class="nav-btn active" data-tab="overview" onclick="showTab('overview',this)">Overview &amp; Focus</button>
    <button class="nav-btn" data-tab="tasks" onclick="showTab('tasks',this)">Tasks &amp; Subtasks <span id="cnt-open" class="nav-count">0</span></button>
    <button class="nav-btn" data-tab="sidecar" onclick="showTab('sidecar',this)">Calendar Sidecar <span id="cnt-overdue" class="nav-count danger">0</span></button>
    <button class="nav-btn" data-tab="search" onclick="showTab('search',this)">FTS5 Vault &amp; Export</button>
    <div class="nav-section">System</div>
    <button class="nav-btn" data-tab="accounts" onclick="showTab('accounts',this)">Accounts &amp; OAuth <span id="cnt-accounts" class="nav-count">0</span></button>
    <button class="nav-btn" data-tab="privacy" onclick="showTab('privacy',this)">Privacy &amp; Guardrails</button>
    <button class="nav-btn" data-tab="hosting" onclick="showTab('hosting',this)">Hosting &amp; LAN QR</button>
    <button class="nav-btn" data-tab="connect" onclick="showTab('connect',this)">Connect Any AI</button>

    <div class="nav-section" style="margin-top:8px">Quick Filter</div>
    <div class="field" style="padding:0 6px">
      <label>Account</label>
      <select id="globalAccount" onchange="refreshWorkspace()">
        <option value="">All Connected Accounts</option>
      </select>
    </div>
    <div class="field" style="padding:4px 6px">
      <label>Due Bucket</label>
      <select id="globalBucket" onchange="loadTasks()">
        <option value="all">All Tasks</option>
        <option value="overdue">Overdue</option>
        <option value="today">Due Today</option>
        <option value="upcoming">Upcoming</option>
        <option value="no_due_date">No Due Date</option>
        <option value="completed">Completed</option>
      </select>
    </div>
  </aside>

  <div class="splitter" id="splitLeft" title="Drag to resize · Double-click to reset"></div>

  <main class="workspace">
    <!-- OVERVIEW -->
    <section id="tab-overview" class="tab active">
      <div class="hero-banner">
        <div class="hero-copy">
          <h2>Calm, Multi-Account Google Tasks Sanctuary</h2>
          <p>Sync multiple Google accounts into a non-destructive <strong>SHA-256 SQLite FTS5 vault</strong>, manage nested subtasks, notes, due dates, and reminders behind <strong>dry-run safety guardrails</strong>, and pair overdue &amp; today's tasks with your <strong>Google Calendar</strong> focus windows.</p>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn primary" onclick="jumpTab('tasks')">Open Tasks &amp; Subtasks</button>
            <button class="btn cyan" onclick="jumpTab('sidecar')">Calendar Due-Date Sidecar</button>
            <button class="btn" onclick="jumpTab('accounts')">Manage OAuth Accounts</button>
          </div>
        </div>
        <div class="hero-art">
          <img src="/assets/roshi-google-tasks-mcp-header.png" alt="Roshi's Google Tasks Sanctuary" onerror="this.style.display='none'" />
        </div>
      </div>

      <div class="grid">
        <div class="kpi"><div class="label">Overdue</div><div id="kpi-overdue" class="val danger">0</div><div class="sub">Needs immediate attention</div></div>
        <div class="kpi"><div class="label">Due Today</div><div id="kpi-today" class="val cyan">0</div><div class="sub">Today's priority queue</div></div>
        <div class="kpi"><div class="label">Open Tasks</div><div id="kpi-open" class="val">0</div><div class="sub">Across all active lists</div></div>
        <div class="kpi"><div class="label">Completed</div><div id="kpi-done" class="val">0</div><div class="sub">Preserved in vault</div></div>
        <div class="kpi"><div class="label">Task Lists</div><div id="kpi-lists" class="val">0</div><div class="sub">Multi-account synced</div></div>
      </div>

      <div class="panel">
        <h3>Today's Priority Queue (Overdue + Due Today) <button class="btn sm cyan" onclick="loadSidecar()">Refresh Sidecar</button></h3>
        <div id="overviewFocusList" class="list"><div class="task-sub">Loading priority queue…</div></div>
      </div>
    </section>

    <!-- TASKS & SUBTASKS -->
    <section id="tab-tasks" class="tab">
      <div class="panel">
        <h3>Create Task or Subtask (Dry-Run Preview -> Confirm)</h3>
        <div class="form-grid">
          <div class="field"><label>Title</label><input id="newTitle" placeholder="Review sprint checklist..." /></div>
          <div class="field"><label>Task List</label><select id="newList"><option value="@default">@default (My Tasks)</option></select></div>
          <div class="field"><label>Due Date (YYYY-MM-DD)</label><input id="newDue" type="date" /></div>
          <div class="field"><label>Reminder Timestamp (optional)</label><input id="newReminder" placeholder="2026-12-28T14:00" /></div>
          <div class="field"><label>Parent Task ID (optional subtask)</label><input id="newParent" placeholder="Leave blank for top-level" /></div>
        </div>
        <div class="field" style="margin-bottom:10px"><label>Notes</label><textarea id="newNotes" placeholder="Context, links, or checklist details..."></textarea></div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn cyan" onclick="submitCreateTask(true)">Preview Dry-Run</button>
          <button class="btn primary" id="confirmCreateBtn" style="display:none" onclick="submitCreateTask(false)">Confirm &amp; Create Task</button>
        </div>
        <div id="createPreviewBox"></div>
      </div>

      <div class="panel">
        <h3>
          Tasks &amp; Subtask Tree
          <span style="display:flex;gap:6px;align-items:center">
            <select id="filterList" onchange="loadTasks()" style="background:#08101c;border:1px solid var(--border);border-radius:7px;padding:4px 8px;color:var(--text);font-size:12px">
              <option value="">All Task Lists</option>
            </select>
            <button class="btn sm" onclick="loadTasks()">Refresh</button>
          </span>
        </h3>
        <div id="taskTreeList" class="list"><div class="task-sub">No tasks vaulted yet. Connect an account or create a local task above.</div></div>
      </div>
    </section>

    <!-- CALENDAR SIDECAR -->
    <section id="tab-sidecar" class="tab">
      <div class="panel">
        <h3>Google Calendar Due-Date Sidecar (Overdue &amp; Today) <button class="btn sm primary" onclick="loadSidecar()">Run Sidecar</button></h3>
        <div class="form-grid">
          <div class="field"><label>Target Date</label><input id="sidecarDate" type="date" /></div>
          <div class="field"><label>Focus Block Minutes</label><input id="sidecarMins" type="number" value="30" min="15" max="180" /></div>
        </div>
        <div id="sidecarSummary" class="task-sub" style="margin-bottom:10px"></div>
        <h4 style="margin:12px 0 6px;color:var(--gold-soft);font-size:13.5px">Proposed Conflict-Free Focus Blocks (Dry-Run Only)</h4>
        <div id="sidecarProposals" class="list"></div>
        <h4 style="margin:14px 0 6px;color:var(--gold-soft);font-size:13.5px">Open Calendar Free Slots</h4>
        <div id="sidecarSlots" class="list"></div>
      </div>
    </section>

    <!-- FTS5 SEARCH & EXPORT -->
    <section id="tab-search" class="tab">
      <div class="panel">
        <h3>SQLite FTS5 Full-Text Vault Search</h3>
        <div class="search-bar">
          <input id="ftsQuery" placeholder="Search titles, notes, list names, or due dates..." onkeydown="if(event.key==='Enter')runSearch()" />
          <button class="btn primary" onclick="runSearch()">Search</button>
        </div>
        <div id="searchResults" class="list"></div>
      </div>
      <div class="panel">
        <h3>SHA-256 Verified Vault Exports</h3>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn cyan" onclick="exportVault('json')">Export JSON</button>
          <button class="btn cyan" onclick="exportVault('markdown')">Export Markdown</button>
          <button class="btn cyan" onclick="exportVault('csv')">Export CSV</button>
        </div>
        <div id="exportResult"></div>
      </div>
    </section>

    <!-- ACCOUNTS & OAUTH -->
    <section id="tab-accounts" class="tab">
      <div class="panel">
        <h3>Multi-Account Google Tasks OAuth 2.0 (DPAPI / PBKDF2 Encrypted)</h3>
        <div id="oauthClientBadge" class="task-sub" style="margin-bottom:10px"></div>
        <div class="form-grid">
          <div class="field"><label>Create Local Offline Profile (Email / ID)</label><input id="localAccEmail" placeholder="local@offline.local" /></div>
          <div class="field"><label>Display Label</label><input id="localAccLabel" placeholder="Local Sanctuary Tasks" /></div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px">
          <button class="btn cyan" onclick="addLocalAccount()">Add Local Offline Profile</button>
          <button class="btn primary" onclick="syncAllAccounts()">Sync Connected Accounts</button>
        </div>
        <div id="accountsList" class="list"></div>
      </div>
      <div class="panel">
        <h3>Configure Google Cloud OAuth Client (CLI / MCP)</h3>
        <pre class="code">roshi-tasks-cli oauth setup --client-json /path/to/google_desktop_client.json
roshi-tasks-cli oauth connect --login-hint user@example.com --calendar-readonly
roshi-tasks-cli sync --all</pre>
      </div>
    </section>

    <!-- PRIVACY -->
    <section id="tab-privacy" class="tab">
      <div class="panel">
        <h3>Local Privacy Policy &amp; Redaction Guardrails</h3>
        <div id="privacySummary" class="list" style="margin-bottom:12px"></div>
        <div class="search-bar">
          <input id="redactInput" placeholder="Test redaction (e.g., SSN 123-45-6789 or Bearer token)..." />
          <button class="btn cyan" onclick="testRedaction()">Preview Redaction</button>
        </div>
        <div id="redactOut"></div>
      </div>
    </section>

    <!-- HOSTING & LAN QR -->
    <section id="tab-hosting" class="tab">
      <div class="panel">
        <h3>Hosting Mode — Local-Only Default &amp; Opt-In Intranet (LAN) Sharing</h3>
        <div id="hostingDetails" class="task-sub" style="margin-bottom:10px"></div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px">
          <button class="btn primary" id="btnToggleIntranet" onclick="toggleIntranet()">Enable Intranet (LAN)</button>
          <button class="btn" onclick="rotateHostToken()">Rotate Bearer Token</button>
        </div>
        <div id="lanShareArea"></div>
      </div>
    </section>

    <!-- CONNECT ANY AI -->
    <section id="tab-connect" class="tab">
      <div class="panel">
        <h3>Connect Any AI Host (Hermes, OpenClaw, goose, Antigravity, Claude Code, Codex, VS Code)</h3>
        <p class="task-sub">100% local MCP (`stdio`), standalone CLI (`roshi-tasks-cli`), and canonical HTTPS REST API at <strong>https://roshi.tasks.local/</strong>.</p>
        <pre class="code">{
  "mcpServers": {
    "roshi-google-tasks-mcp": {
      "command": "python",
      "args": ["bootstrap_mcp.py"]
    }
  }
}</pre>
      </div>
    </section>
  </main>

  <div class="splitter" id="splitRight" title="Drag to resize · Double-click to reset"></div>

  <aside class="rail-right" id="railRight">
    <div style="display:flex;align-items:center;justify-content:space-between">
      <strong style="color:var(--gold-soft);font-size:13.5px">Task Inspector</strong>
      <button class="btn sm" onclick="toggleRail('right')">✕</button>
    </div>
    <div id="inspectorBody" class="task-sub">Select any task to inspect its notes, due date, subtasks, SHA-256 chain-of-custody, edit history, or stage a dry-run update.</div>
  </aside>
</div>

<!-- Zen Mokugyo Loader -->
<div class="mokugyo-overlay" id="mokugyoLoader">
  <div class="mokugyo-card">
    <div class="mokugyo-stage">
      <div class="mokugyo-ripple"></div>
      <img class="mokugyo-fish" src="/assets/mokugyo.png" alt="Zen Mokugyo" />
      <img class="mokugyo-mallet" src="/assets/mokugyo-mallet.png" alt="Mallet" />
    </div>
    <div id="mokugyoText" style="color:var(--gold-soft);font-weight:600;font-size:14px">Syncing your tasks…</div>
  </div>
</div>

<!-- Canonical-origin-guarded Local Desktop App Install Modal -->
<div class="install-modal" id="installModal">
  <strong style="color:var(--gold-soft);display:block;margin-bottom:5px">Install Roshi's Google Tasks Studio</strong>
  <div class="task-sub" style="margin-bottom:10px">Run as a standalone chromeless desktop app pinned to <code>https://roshi.tasks.local/</code>.</div>
  <div style="display:flex;gap:8px;justify-content:flex-end">
    <button class="btn sm" onclick="dismissInstall()">Not now</button>
    <button class="btn sm primary" onclick="installLocalApp()">Install App</button>
  </div>
</div>

<script>
const CANONICAL_HOST = 'roshi.tasks.local';
let state = { doctor: null, tasks: [], tasklists: [], selectedTask: null, deferredPrompt: null, priorRails: { left: false, right: false } };

function showLoader(msg) {
  document.getElementById('mokugyoText').textContent = msg || 'Working…';
  document.getElementById('mokugyoLoader').classList.add('show');
}
function hideLoader() {
  document.getElementById('mokugyoLoader').classList.remove('show');
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, m => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[m]));
}

async function api(path, opts) {
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || ('HTTP ' + r.status));
  return data;
}

/* ── Studio Resizable & Collapsible Side Panels + Theater / Immersive Fullscreen ── */
function initLayoutControls() {
  const shell = document.getElementById('studioShell');
  const savedLeft = localStorage.getItem('roshiTasks.leftW');
  const savedRight = localStorage.getItem('roshiTasks.rightW');
  if (savedLeft) document.documentElement.style.setProperty('--left-w', savedLeft);
  if (savedRight) document.documentElement.style.setProperty('--right-w', savedRight);
  if (localStorage.getItem('roshiTasks.leftCollapsed') === '1') shell.classList.add('left-collapsed');
  if (localStorage.getItem('roshiTasks.rightCollapsed') === '1') shell.classList.add('right-collapsed');

  bindSplitter('splitLeft', '--left-w', 'roshiTasks.leftW', 170, 420, false, '244px');
  bindSplitter('splitRight', '--right-w', 'roshiTasks.rightW', 240, 520, true, '330px');

  document.addEventListener('fullscreenchange', () => {
    const isFs = Boolean(document.fullscreenElement);
    document.body.classList.toggle('immersive-mode', isFs);
    document.body.classList.toggle('theater-mode', isFs || document.body.dataset.manualTheater === '1');
    document.getElementById('btnFullscreen').classList.toggle('active-mode', isFs);
  });

  document.addEventListener('keydown', (e) => {
    const tag = (e.target && e.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select' || (e.target && e.target.isContentEditable)) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key === 't' || e.key === 'T') { e.preventDefault(); toggleTheater(); }
    if (e.key === 'f' || e.key === 'F') { e.preventDefault(); toggleFullscreen(); }
  });
}

function bindSplitter(id, cssVar, storeKey, minW, maxW, fromRight, defaultW) {
  const el = document.getElementById(id);
  if (!el) return;
  el.addEventListener('dblclick', () => {
    document.documentElement.style.setProperty(cssVar, defaultW);
    localStorage.setItem(storeKey, defaultW);
  });
  el.addEventListener('mousedown', (ev) => {
    ev.preventDefault();
    el.classList.add('dragging');
    const onMove = (m) => {
      const w = fromRight ? (window.innerWidth - m.clientX) : m.clientX;
      const clamped = Math.max(minW, Math.min(maxW, w));
      document.documentElement.style.setProperty(cssVar, clamped + 'px');
      localStorage.setItem(storeKey, clamped + 'px');
    };
    const onUp = () => {
      el.classList.remove('dragging');
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  });
}

function toggleRail(side) {
  const shell = document.getElementById('studioShell');
  const cls = side === 'left' ? 'left-collapsed' : 'right-collapsed';
  const collapsed = shell.classList.toggle(cls);
  localStorage.setItem(side === 'left' ? 'roshiTasks.leftCollapsed' : 'roshiTasks.rightCollapsed', collapsed ? '1' : '0');
}

function toggleTheater() {
  const on = document.body.dataset.manualTheater !== '1';
  document.body.dataset.manualTheater = on ? '1' : '0';
  document.body.classList.toggle('theater-mode', on);
  document.getElementById('btnTheater').classList.toggle('active-mode', on);
}

async function toggleFullscreen() {
  try {
    if (!document.fullscreenElement) {
      await document.documentElement.requestFullscreen();
    } else {
      await document.exitFullscreen();
    }
  } catch (_) {}
}

async function exitImmersive() {
  document.body.dataset.manualTheater = '0';
  document.body.classList.remove('theater-mode');
  document.getElementById('btnTheater').classList.remove('active-mode');
  if (document.fullscreenElement) {
    try { await document.exitFullscreen(); } catch (_) {}
  }
}

/* ── Navigation ── */
function showTab(name, btn) {
  document.querySelectorAll('.tab').forEach(s => s.classList.remove('active'));
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.remove('active'));
  const target = document.getElementById('tab-' + name);
  if (target) target.classList.add('active');
  if (btn) btn.classList.add('active');
  if (name === 'sidecar') loadSidecar();
  if (name === 'hosting') loadHosting();
  if (name === 'privacy') loadPrivacy();
}
function jumpTab(name) {
  const btn = document.querySelector(`.nav-btn[data-tab="${name}"]`);
  showTab(name, btn);
}

/* ── Data Loaders ── */
async function loadDoctor() {
  const d = await api('/api/v1/doctor');
  state.doctor = d;
  const v = d.vault || {};
  document.getElementById('kpi-overdue').textContent = v.overdue_tasks || 0;
  document.getElementById('kpi-today').textContent = v.due_today_tasks || 0;
  document.getElementById('kpi-open').textContent = v.open_tasks || 0;
  document.getElementById('kpi-done').textContent = v.completed_tasks || 0;
  document.getElementById('kpi-lists').textContent = v.total_tasklists || 0;
  document.getElementById('cnt-open').textContent = v.open_tasks || 0;
  document.getElementById('cnt-overdue').textContent = (v.overdue_tasks || 0) + (v.due_today_tasks || 0);
  document.getElementById('cnt-accounts').textContent = (d.accounts || []).length;

  const hp = document.getElementById('hostingPill');
  const isLan = d.hosting && d.hosting.mode === 'intranet';
  hp.textContent = isLan ? 'INTRANET (LAN)' : 'LOCAL ONLY';
  hp.className = 'pill ' + (isLan ? 'warn' : 'cyan');

  const accSel = document.getElementById('globalAccount');
  const prevAcc = accSel.value;
  accSel.innerHTML = '<option value="">All Connected Accounts</option>' +
    (d.accounts || []).map(a => `<option value="${esc(a.account_id)}">${esc(a.label || a.email || a.account_id)} (${esc(a.mode)})</option>`).join('');
  if (prevAcc) accSel.value = prevAcc;

  const oc = d.oauth_client || {};
  document.getElementById('oauthClientBadge').innerHTML = oc.configured
    ? `<span class="tag ok">OAuth Client Configured (${esc(oc.client_id_preview)} · ${esc(oc.crypto_backend)})</span>`
    : `<span class="tag warn">OAuth Client Not Configured Yet — use CLI or add a Local Offline Profile below</span>`;

  const accList = document.getElementById('accountsList');
  accList.innerHTML = (d.accounts || []).length ? d.accounts.map(a => `
    <div class="task-row">
      <div>
        <div class="task-title">${esc(a.label || a.account_id)} ${a.is_default ? '<span class="tag gold">Default</span>' : ''}</div>
        <div class="task-sub">${esc(a.email || 'local')} · mode: ${esc(a.mode)} · last sync: ${esc(a.last_sync_at || 'never')}</div>
      </div>
      <div class="tags">
        <span class="tag ${a.has_token ? 'ok' : 'warn'}">${a.has_token ? 'Ready' : 'Needs OAuth'}</span>
      </div>
    </div>
  `).join('') : '<div class="task-sub">No accounts connected yet.</div>';
}

async function loadTaskLists() {
  const acc = document.getElementById('globalAccount').value;
  const d = await api('/api/v1/tasklists?account=' + encodeURIComponent(acc));
  state.tasklists = d.tasklists || [];
  const opts = state.tasklists.map(l => `<option value="${esc(l.tasklist_id)}">${esc(l.title)} (${l.open_count})</option>`).join('');
  document.getElementById('filterList').innerHTML = '<option value="">All Task Lists</option>' + opts;
  document.getElementById('newList').innerHTML = (opts || '<option value="@default">@default (My Tasks)</option>');
}

function renderTaskRow(t, isSub) {
  const done = t.status === 'completed';
  const bucketTag = t.due_bucket === 'overdue' ? '<span class="tag bad">Overdue</span>'
    : t.due_bucket === 'today' ? '<span class="tag warn">Due Today</span>'
    : t.due_date ? `<span class="tag">${esc(t.due_date)}</span>` : '';
  const remTag = t.reminder_at ? `<span class="tag gold">⏰ ${esc(t.reminder_at)}</span>` : '';
  let html = `
    <div class="task-row ${isSub ? 'subtask' : ''}" onclick='inspectTask(${JSON.stringify(t).replace(/'/g, "&#39;")})'>
      <div>
        <div class="task-title ${done ? 'done' : ''}">${done ? '☑' : '☐'} ${esc(t.title)}</div>
        <div class="task-sub">${esc(t.tasklist_title)} · ${esc(t.account_id)}${t.notes ? ' — ' + esc(t.notes.slice(0, 120)) : ''}</div>
      </div>
      <div class="tags">${bucketTag}${remTag}<span class="tag">${done ? 'Done' : 'Open'}</span></div>
    </div>`;
  for (const sub of (t.subtasks || [])) {
    html += renderTaskRow(sub, true);
  }
  return html;
}

async function loadTasks() {
  const acc = document.getElementById('globalAccount').value;
  const tl = document.getElementById('filterList').value;
  const bucket = document.getElementById('globalBucket').value;
  const qs = new URLSearchParams({ account: acc, tasklist_id: tl, due_bucket: bucket, as_tree: '1' });
  const d = await api('/api/v1/tasks?' + qs.toString());
  state.tasks = d.tasks || [];
  const el = document.getElementById('taskTreeList');
  el.innerHTML = state.tasks.length ? state.tasks.map(t => renderTaskRow(t, false)).join('') : '<div class="task-sub">No matching tasks in the vault.</div>';
}

function inspectTask(t) {
  state.selectedTask = t;
  const done = t.status === 'completed';
  const body = document.getElementById('inspectorBody');
  body.innerHTML = `
    <div class="panel" style="padding:12px;margin-bottom:0">
      <div class="task-title" style="margin-bottom:6px">${esc(t.title)}</div>
      <div class="tags" style="margin-bottom:8px">
        <span class="tag gold">${esc(t.tasklist_title)}</span>
        <span class="tag">${esc(t.account_id)}</span>
        <span class="tag ${done ? 'ok' : 'warn'}">${esc(t.status)}</span>
      </div>
      <div class="task-sub"><strong>Due:</strong> ${esc(t.due_date || 'None')} (${esc(t.due_bucket)})</div>
      <div class="task-sub"><strong>Reminder:</strong> ${esc(t.reminder_at || 'None')}</div>
      <div class="task-sub"><strong>Task ID:</strong> <code>${esc(t.task_id)}</code></div>
      ${t.parent_id ? `<div class="task-sub"><strong>Parent ID:</strong> <code>${esc(t.parent_id)}</code></div>` : ''}
      <div class="task-sub" style="margin-top:8px"><strong>Notes:</strong><br/>${esc(t.notes || '(none)')}</div>
      <div class="task-sub" style="margin-top:8px"><strong>SHA-256:</strong> <code>${esc((t.sha256 || '').slice(0, 16))}…</code> · Edits: ${(t.edit_history || []).length}</div>
      <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:12px">
        <button class="btn sm primary" onclick="quickComplete(true)">${done ? 'Preview Reopen' : 'Preview Complete'}</button>
        <button class="btn sm cyan" onclick="prefillSubtask()">+ Add Subtask</button>
        <button class="btn sm danger" onclick="quickDelete(true)">Preview Delete</button>
      </div>
      <div id="inspectorActionBox"></div>
    </div>
  `;
}

function prefillSubtask() {
  if (!state.selectedTask) return;
  document.getElementById('newParent').value = state.selectedTask.task_id;
  document.getElementById('newList').value = state.selectedTask.tasklist_id;
  jumpTab('tasks');
  document.getElementById('newTitle').focus();
}

async function quickComplete(dryRun) {
  const t = state.selectedTask;
  if (!t) return;
  const completed = t.status !== 'completed';
  const res = await api('/api/v1/tasks/complete', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ account: t.account_id, tasklist_id: t.tasklist_id, task_id: t.task_id, completed, dry_run: dryRun, confirm: !dryRun })
  });
  const box = document.getElementById('inspectorActionBox');
  if (res.dry_run) {
    box.innerHTML = `<div class="preview-box">Dry-Run: will mark <strong>${esc(t.title)}</strong> as <strong>${completed ? 'completed' : 'open'}</strong>.<br/><button class="btn sm primary" style="margin-top:6px" onclick="quickComplete(false)">Confirm Change</button></div>`;
  } else {
    box.innerHTML = `<div class="ok-box">Updated cleanly!</div>`;
    await refreshWorkspace();
    if (res.task) inspectTask(res.task);
  }
}

async function quickDelete(dryRun) {
  const t = state.selectedTask;
  if (!t) return;
  const res = await api('/api/v1/tasks/delete', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ account: t.account_id, tasklist_id: t.tasklist_id, task_id: t.task_id, dry_run: dryRun, confirm: !dryRun })
  });
  const box = document.getElementById('inspectorActionBox');
  if (res.dry_run) {
    box.innerHTML = `<div class="preview-box">Dry-Run: delete <strong>${esc(t.title)}</strong> (vault chain-of-custody preserved).<br/><button class="btn sm danger" style="margin-top:6px" onclick="quickDelete(false)">Confirm Delete</button></div>`;
  } else {
    box.innerHTML = `<div class="ok-box">Deleted (history preserved in vault).</div>`;
    await refreshWorkspace();
  }
}

async function submitCreateTask(dryRun) {
  const payload = {
    account: document.getElementById('globalAccount').value,
    tasklist_id: document.getElementById('newList').value || '@default',
    title: document.getElementById('newTitle').value,
    notes: document.getElementById('newNotes').value,
    due_date: document.getElementById('newDue').value,
    reminder_at: document.getElementById('newReminder').value,
    parent_task_id: document.getElementById('newParent').value,
    dry_run: dryRun,
    confirm: !dryRun,
  };
  const box = document.getElementById('createPreviewBox');
  try {
    const res = await api('/api/v1/tasks/create', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)
    });
    if (res.dry_run) {
      document.getElementById('confirmCreateBtn').style.display = 'inline-flex';
      box.innerHTML = `<div class="preview-box"><strong>Dry-Run Preview:</strong> ${esc(res.preview.title)} in list <code>${esc(res.preview.tasklist_id)}</code> ${res.preview.due ? '· due ' + esc(res.preview.due.slice(0,10)) : ''} ${res.preview.parent_task_id ? '· subtask of ' + esc(res.preview.parent_task_id) : ''}</div>`;
    } else {
      document.getElementById('confirmCreateBtn').style.display = 'none';
      document.getElementById('newTitle').value = '';
      document.getElementById('newNotes').value = '';
      document.getElementById('newParent').value = '';
      box.innerHTML = `<div class="ok-box">Created task <strong>${esc(res.task.title)}</strong>!</div>`;
      await refreshWorkspace();
    }
  } catch (e) {
    box.innerHTML = `<div class="preview-box" style="border-color:var(--danger);color:#fca5a5">${esc(e.message)}</div>`;
  }
}

async function loadSidecar() {
  const acc = document.getElementById('globalAccount').value;
  const dateStr = document.getElementById('sidecarDate').value || '';
  const mins = document.getElementById('sidecarMins').value || '30';
  const d = await api(`/api/v1/calendar-sidecar?account=${encodeURIComponent(acc)}&date=${encodeURIComponent(dateStr)}&block_minutes=${encodeURIComponent(mins)}`);
  document.getElementById('sidecarSummary').innerHTML =
    `<span class="tag bad">Overdue: ${d.counts.overdue}</span> <span class="tag warn">Today: ${d.counts.due_today}</span> <span class="tag cyan">Next 48h: ${d.counts.upcoming_48h}</span> <span class="tag">Calendar: ${esc(d.calendar.source)} (${d.counts.calendar_events} events)</span>`;

  const focusItems = [...(d.overdue_tasks || []), ...(d.today_tasks || [])];
  document.getElementById('overviewFocusList').innerHTML = focusItems.length
    ? focusItems.map(t => renderTaskRow(t, false)).join('')
    : '<div class="task-sub">All clear — no overdue or due-today tasks!</div>';

  document.getElementById('sidecarProposals').innerHTML = (d.proposed_focus_blocks || []).length
    ? d.proposed_focus_blocks.map(p => `
      <div class="task-row">
        <div>
          <div class="task-title">${esc(p.suggested_event_title)}</div>
          <div class="task-sub">${esc(p.start)} → ${esc(p.end)} (${p.duration_minutes}m) · <code>${esc(p.gcalendar_cli_preview)}</code></div>
        </div>
        <span class="tag ${p.bucket === 'overdue' ? 'bad' : 'warn'}">${esc(p.bucket)} · dry-run</span>
      </div>`).join('')
    : '<div class="task-sub">No overdue/today tasks waiting for focus blocks.</div>';

  document.getElementById('sidecarSlots').innerHTML = (d.free_slots || []).map(s => `
    <div class="task-row">
      <div class="task-title">${esc(s.start)} → ${esc(s.end)}</div>
      <span class="tag ok">${s.minutes} min free</span>
    </div>`).join('');
}

async function runSearch() {
  const q = document.getElementById('ftsQuery').value;
  const acc = document.getElementById('globalAccount').value;
  const d = await api(`/api/v1/tasks/search?q=${encodeURIComponent(q)}&account=${encodeURIComponent(acc)}`);
  document.getElementById('searchResults').innerHTML = (d.results || []).length
    ? d.results.map(t => renderTaskRow(t, false)).join('')
    : '<div class="task-sub">No FTS5 matches found.</div>';
}

async function exportVault(fmt) {
  const acc = document.getElementById('globalAccount').value;
  const res = await api('/api/v1/export', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ format: fmt, account: acc })
  });
  document.getElementById('exportResult').innerHTML =
    `<div class="ok-box">Exported ${res.task_count} tasks to <code>${esc(res.path)}</code><br/>SHA-256: <code>${esc(res.sha256)}</code></div>`;
}

async function addLocalAccount() {
  const email = document.getElementById('localAccEmail').value || 'local@offline.local';
  const label = document.getElementById('localAccLabel').value || 'Local Sanctuary Tasks';
  await api('/api/v1/accounts/local', {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ email, label })
  });
  await refreshWorkspace();
}

async function syncAllAccounts() {
  showLoader('Syncing Google Tasks accounts into SQLite FTS5 vault…');
  try {
    await api('/api/v1/sync', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ all_accounts: true }) });
    await refreshWorkspace();
  } catch (e) {
    alert(e.message);
  } finally {
    hideLoader();
  }
}

async function loadPrivacy() {
  const d = await api('/api/v1/privacy');
  const p = d.policy || {};
  document.getElementById('privacySummary').innerHTML = `
    <div class="task-row">
      <div>
        <div class="task-title">Policy Lock: ${p.locked ? 'LOCKED (CLI-only)' : 'Unlocked'}</div>
        <div class="task-sub">Ignored accounts: ${p.ignored_accounts_count || 0} · Ignored lists: ${(p.ignored_tasklist_ids_count||0) + (p.ignored_tasklist_titles_count||0)} · Default redactions: ${p.enable_default_redactions ? 'ON' : 'OFF'}</div>
      </div>
      <span class="tag ${p.locked ? 'ok' : 'gold'}">${p.locked ? 'Protected' : 'Editable'}</span>
    </div>`;
}

async function testRedaction() {
  const txt = document.getElementById('redactInput').value;
  const d = await api('/api/v1/privacy/test', {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ text: txt })
  });
  document.getElementById('redactOut').innerHTML = `<div class="ok-box">Redacted output: <code>${esc(d.redacted)}</code></div>`;
}

async function loadHosting() {
  const h = await api('/api/v1/hosting');
  const isLan = h.mode === 'intranet';
  document.getElementById('hostingDetails').innerHTML =
    `Mode: <strong>${esc(h.mode)}</strong> · Canonical URL: <a href="${esc(h.canonical_url)}">${esc(h.canonical_url)}</a> · Token: <code>${esc(h.token_preview || 'none')}</code>`;
  document.getElementById('btnToggleIntranet').textContent = isLan ? 'Disable Intranet (Local Only)' : 'Enable Intranet (LAN)';

  const area = document.getElementById('lanShareArea');
  if (!isLan) {
    area.innerHTML = '<div class="task-sub">Strict Local-Only mode active (127.0.0.1). Enable Intranet (LAN) above to generate an offline phone-pairing SVG QR code.</div>';
    return;
  }
  try {
    const sh = await api('/api/v1/hosting/share');
    area.innerHTML = `
      <div style="display:flex;gap:16px;align-items:center;flex-wrap:wrap">
        <div class="qr-wrap">${sh.qr_svg || ''}</div>
        <div>
          <div class="task-title">Scan on Phone or Tablet (Offline QR · HttpOnly Cookie)</div>
          <div class="task-sub">mDNS: <code>${esc(sh.mdns_base_url || 'n/a')}</code></div>
          <div class="task-sub">LAN IP: <code>${esc(sh.ip_base_url || 'n/a')}</code></div>
          <div class="task-sub">Local CA Trust: <code>${esc(sh.trust_url || 'https://roshi.certs.local/')}</code></div>
        </div>
      </div>`;
  } catch (e) {
    area.innerHTML = `<div class="task-sub">${esc(e.message)}</div>`;
  }
}

async function toggleIntranet() {
  const h = await api('/api/v1/hosting');
  const action = h.mode === 'intranet' ? 'disable_intranet' : 'enable_intranet';
  await api('/api/v1/hosting', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ action }) });
  await loadDoctor();
  await loadHosting();
}

async function rotateHostToken() {
  await api('/api/v1/hosting', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ action: 'rotate_token' }) });
  await loadHosting();
}

/* ── Canonical-Origin-Guarded Local Desktop App Install Modal ── */
async function initPwaInstall() {
  const onCanonical = window.location.protocol === 'https:' && window.location.hostname.toLowerCase() === CANONICAL_HOST;
  if ('serviceWorker' in navigator && onCanonical) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }
  if (!onCanonical) return;
  window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    state.deferredPrompt = e;
    document.getElementById('installBtn').style.display = 'inline-flex';
  });
  try {
    const st = await api('/api/v1/app/status');
    if (!st.installed && !st.dismissed) {
      document.getElementById('installModal').classList.add('show');
      document.getElementById('installBtn').style.display = 'inline-flex';
    }
  } catch (_) {}
}

async function installLocalApp() {
  if (state.deferredPrompt) {
    state.deferredPrompt.prompt();
    state.deferredPrompt = null;
  }
  await api('/api/v1/app/install', { method: 'POST' }).catch(() => {});
  document.getElementById('installModal').classList.remove('show');
  document.getElementById('installBtn').style.display = 'none';
}

async function dismissInstall() {
  await api('/api/v1/app/dismiss-install', { method: 'POST' }).catch(() => {});
  document.getElementById('installModal').classList.remove('show');
}

async function refreshWorkspace() {
  await loadDoctor();
  await loadTaskLists();
  await loadTasks();
  await loadSidecar();
}

initLayoutControls();
initPwaInstall();
refreshWorkspace().catch(() => {});
</script>
</body>
</html>
"""


def _read_json_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    try:
        obj = json.loads(raw.decode("utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def build_dashboard_handler(service: TasksService) -> type[BaseHTTPRequestHandler]:
    state_dir = service.state_dir

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(self, code: int, content_type: str, data: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _check_access(self) -> bool:
            if is_loopback_request(self.client_address[0], self.headers):
                return True
            hcfg = load_hosting_config(state_dir)
            if hcfg.get("mode") != "intranet":
                self._send_json(403, {"error": "Service is in local_only mode; LAN access is disabled."})
                return False
            if hcfg.get("require_auth", True):
                auth_hdr = str(self.headers.get("Authorization") or "")
                if not verify_bearer_token(auth_hdr, state_dir):
                    self._send_json(401, {"error": "Missing or invalid Intranet Bearer token."})
                    return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path or "/"
            if path.startswith("/api/v1/") and path != "/api/v1/health":
                if not self._check_access():
                    return
            qs = urllib.parse.parse_qs(parsed.query)
            q1 = lambda k, default="": str((qs.get(k) or [default])[0])  # noqa: E731

            if path == "/":
                self._send_bytes(200, "text/html; charset=utf-8", DASHBOARD_HTML.encode("utf-8"))
                return
            if path == "/manifest.webmanifest":
                self._send_json(200, build_web_manifest())
                return
            if path == "/sw.js":
                self._send_bytes(200, "application/javascript; charset=utf-8", SERVICE_WORKER_JS.encode("utf-8"))
                return
            if path.startswith("/assets/"):
                rel = Path(path[len("/assets/") :]).name
                asset = (ASSETS_DIR / rel).resolve()
                if asset.is_file() and asset.parent == ASSETS_DIR.resolve():
                    ctype, _ = mimetypes.guess_type(str(asset))
                    self._send_bytes(200, ctype or "application/octet-stream", asset.read_bytes())
                    return
                self._send_json(404, {"error": "asset not found"})
                return

            if path == "/api/v1/health":
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "service_id": SERVICE_ID,
                        "service_name": SERVICE_NAME,
                        "version": __version__,
                        "canonical_url": f"{CANONICAL_URL}/",
                    },
                )
                return

            if path == "/api/v1/doctor":
                pol = load_policy(state_dir)
                self._send_json(
                    200,
                    {
                        "service_id": SERVICE_ID,
                        "service_name": SERVICE_NAME,
                        "version": __version__,
                        "canonical_url": f"{CANONICAL_URL}/",
                        "oauth_client": service.auth.oauth_client_status(),
                        "accounts": service.auth.list_accounts(),
                        "vault": service.vault.stats(policy=pol),
                        "privacy_policy": public_policy_summary(state_dir),
                        "config": get_public_config(state_dir),
                        "hosting": get_hosting_status(state_dir),
                        "ecosystem": get_ecosystem_status(),
                    },
                )
                return

            if path == "/api/v1/accounts":
                self._send_json(200, {"ok": True, "accounts": service.auth.list_accounts()})
                return

            if path == "/api/v1/tasklists":
                try:
                    self._send_json(200, service.list_tasklists(account_ref=q1("account")))
                except PolicyViolationError as exc:
                    self._send_json(403, {"error": str(exc)})
                return

            if path == "/api/v1/tasks":
                try:
                    self._send_json(
                        200,
                        service.list_tasks(
                            account_ref=q1("account"),
                            tasklist_id=q1("tasklist_id"),
                            status=q1("status"),
                            due_bucket=q1("due_bucket", "all"),
                            as_tree=q1("as_tree", "1") != "0",
                        ),
                    )
                except PolicyViolationError as exc:
                    self._send_json(403, {"error": str(exc)})
                return

            if path == "/api/v1/tasks/search":
                try:
                    self._send_json(
                        200,
                        service.search_tasks(
                            query=q1("q"),
                            account_ref=q1("account"),
                            tasklist_id=q1("tasklist_id"),
                        ),
                    )
                except PolicyViolationError as exc:
                    self._send_json(403, {"error": str(exc)})
                return

            if path == "/api/v1/calendar-sidecar":
                try:
                    bm = int(q1("block_minutes", "30") or 30)
                    self._send_json(
                        200,
                        service.calendar_sidecar(
                            account_ref=q1("account"),
                            date_str=q1("date"),
                            block_minutes=bm,
                        ),
                    )
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if path == "/api/v1/privacy":
                self._send_json(200, {"ok": True, "policy": public_policy_summary(state_dir)})
                return

            if path == "/api/v1/hosting":
                self._send_json(200, get_hosting_status(state_dir))
                return

            if path == "/api/v1/app/status":
                self._send_json(200, get_app_install_status(state_dir))
                return

            self._send_json(404, {"error": f"Unknown endpoint: {path}"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path or "/"
            if not self._check_access():
                return
            body = _read_json_body(self)

            try:
                if path == "/api/v1/sync":
                    if body.get("all_accounts"):
                        self._send_json(200, service.sync_all_accounts())
                    else:
                        self._send_json(200, service.sync_account(str(body.get("account") or "")))
                    return

                if path == "/api/v1/accounts/local":
                    meta = service.auth.register_account(
                        email=str(body.get("email") or "local@offline.local"),
                        label=str(body.get("label") or "Local Offline Tasks"),
                        mode="local",
                    )
                    self._send_json(200, {"ok": True, "account": meta})
                    return

                if path == "/api/v1/tasks/create":
                    self._send_json(
                        200,
                        service.create_task(
                            title=str(body.get("title") or ""),
                            tasklist_id=str(body.get("tasklist_id") or "@default"),
                            notes=str(body.get("notes") or ""),
                            due_date=str(body.get("due_date") or "") or None,
                            reminder_at=str(body.get("reminder_at") or "") or None,
                            parent_task_id=str(body.get("parent_task_id") or "") or None,
                            account_ref=str(body.get("account") or ""),
                            dry_run=bool(body.get("dry_run", True)),
                            confirm=bool(body.get("confirm", False)),
                        ),
                    )
                    return

                if path == "/api/v1/tasks/update":
                    self._send_json(
                        200,
                        service.update_task(
                            tasklist_id=str(body.get("tasklist_id") or ""),
                            task_id=str(body.get("task_id") or ""),
                            title=body.get("title"),
                            notes=body.get("notes"),
                            due_date=body.get("due_date"),
                            clear_due=bool(body.get("clear_due", False)),
                            reminder_at=body.get("reminder_at"),
                            status=body.get("status"),
                            account_ref=str(body.get("account") or ""),
                            dry_run=bool(body.get("dry_run", True)),
                            confirm=bool(body.get("confirm", False)),
                        ),
                    )
                    return

                if path == "/api/v1/tasks/complete":
                    self._send_json(
                        200,
                        service.complete_task(
                            tasklist_id=str(body.get("tasklist_id") or ""),
                            task_id=str(body.get("task_id") or ""),
                            completed=bool(body.get("completed", True)),
                            cascade_subtasks=bool(body.get("cascade_subtasks", False)),
                            account_ref=str(body.get("account") or ""),
                            dry_run=bool(body.get("dry_run", True)),
                            confirm=bool(body.get("confirm", False)),
                        ),
                    )
                    return

                if path == "/api/v1/tasks/delete":
                    self._send_json(
                        200,
                        service.delete_task(
                            tasklist_id=str(body.get("tasklist_id") or ""),
                            task_id=str(body.get("task_id") or ""),
                            account_ref=str(body.get("account") or ""),
                            dry_run=bool(body.get("dry_run", True)),
                            confirm=bool(body.get("confirm", False)),
                        ),
                    )
                    return

                if path == "/api/v1/export":
                    self._send_json(
                        200,
                        service.export_tasks(
                            fmt=str(body.get("format") or "json"),
                            account_ref=str(body.get("account") or ""),
                            tasklist_id=str(body.get("tasklist_id") or ""),
                        ),
                    )
                    return

                if path == "/api/v1/privacy/test":
                    self._send_json(200, {"ok": True, "redacted": redact_text(str(body.get("text") or ""), state_dir=state_dir)})
                    return

                if path == "/api/v1/hosting":
                    act = str(body.get("action") or "status").strip().lower()
                    if act == "enable_intranet":
                        self._send_json(200, enable_intranet(state_dir))
                    elif act == "disable_intranet":
                        self._send_json(200, disable_intranet(state_dir))
                    elif act == "rotate_token":
                        self._send_json(200, rotate_token(state_dir))
                    else:
                        self._send_json(200, get_hosting_status(state_dir))
                    return

                if path == "/api/v1/app/install":
                    self._send_json(200, mark_app_install_state(installed=True, dismissed=False, state_dir=state_dir))
                    return
                if path == "/api/v1/app/dismiss-install":
                    self._send_json(200, mark_app_install_state(dismissed=True, state_dir=state_dir))
                    return
                if path == "/api/v1/app/open":
                    if not is_loopback_request(self.client_address[0], self.headers):
                        self._send_json(403, {"error": "Loopback only"})
                        return
                    self._send_json(200, open_dashboard_window(port=DEFAULT_DASHBOARD_PORT))
                    return

                self._send_json(404, {"error": f"Unknown endpoint: {path}"})
            except (PolicyLockedError, PolicyViolationError) as exc:
                self._send_json(403, {"error": str(exc)})
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

    def _get_lan_state(_handler: Any) -> dict[str, Any]:
        hcfg = load_hosting_config(state_dir)
        return {
            "intranet_enabled": hcfg.get("mode") == "intranet",
            "require_auth": bool(hcfg.get("require_auth", True)),
            "bearer_token": str(hcfg.get("bearer_token") or ""),
            "port": int(hcfg.get("port") or DEFAULT_DASHBOARD_PORT),
        }

    return wrap_handler_with_lan_share(
        _Handler,
        service_name=SERVICE_NAME,
        local_hostname=CANONICAL_HOSTNAME,
        get_state_fn=_get_lan_state,
    )


def create_dashboard_server(
    *,
    port: int = DEFAULT_DASHBOARD_PORT,
    service: TasksService | None = None,
) -> tuple[ThreadingHTTPServer, int]:
    svc = service or TasksService()
    hcfg = load_hosting_config(svc.state_dir, port=port)
    bind_host = str(hcfg.get("bind_host") or "127.0.0.1")
    handler_cls = build_dashboard_handler(svc)
    srv, actual_port, _ = bind_http_server_with_fallback(ThreadingHTTPServer, bind_host, int(port), handler_cls)
    return srv, actual_port


def serve_dashboard(*, port: int = DEFAULT_DASHBOARD_PORT, service: TasksService | None = None) -> None:
    svc = service or TasksService()
    hcfg = load_hosting_config(svc.state_dir, port=port)
    srv, actual_port = create_dashboard_server(port=port, service=svc)
    register_with_server_manager(port=actual_port, exposure_policy=str(hcfg.get("mode") or "local_only"), auto_start=False)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
