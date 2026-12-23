# Phase 8 — Visual Verification Report

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-23  
**Automated Browser Status:** **NOT EXECUTED (Environment Blocker — No Screenshots Captured)**

---

## 1. Environment Check & Exact Blocker

We attempted automated live visual QA via the `browser` subagent (`chrome_devtools` MCP) against the production build served at `http://127.0.0.1:5173` connected to an isolated FastAPI backend at `http://127.0.0.1:8000` (with seeded workspaces `academic_demo` and `empty_sandbox`).

### Exact Error Returned
```
Could not connect to Chrome. Check if Chrome is running and remote debugging is enabled by going to chrome://inspect/#remote-debugging.
Cause: Could not find DevToolsActivePort for chrome at C:\Users\reddy\AppData\Local\Google\Chrome\User Data\DevToolsActivePort
Cause: ENOENT: no such file or directory, open 'C:\Users\reddy\AppData\Local\Google\Chrome\User Data\DevToolsActivePort'
```

### Local Browser & Automation Availability
| Tool | Status |
|---|---|
| `C:\Program Files\Google\Chrome\Application\chrome.exe` | Absent (`False`) |
| `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe` | Present (`True`) |
| Python `playwright` package | Absent (`False`) |
| `chrome_devtools` MCP active session | Unavailable (`DevToolsActivePort` missing) |

Per Phase 8 rules, **no screenshots were fabricated and visual verification is NOT claimed as completed.**

---

## 2. What Was Verified Programmatically

1. **Production Build Serving:** `npx.cmd vite preview --host 127.0.0.1 --port 5173 --strictPort` served `HTTP 200`, `522 bytes` containing `NL2SQL Studio`.
2. **CORS Handshake:** `GET http://127.0.0.1:8000/workspaces` with `Origin: http://127.0.0.1:5173` returned `HTTP 200` and `Access-Control-Allow-Origin: http://127.0.0.1:5173`.
3. **Design Token & Breakpoint Coverage (`frontend/src/styles/`):**
   - `tokens.css`: Centralized light-theme palette (`--color-primary-*`, `--color-accent-*`, `--color-bg`, `--color-surface`, semantic WCAG-oriented status tokens, typography scale, spacing, radii, shadows, z-index).
   - `layout.css`: Responsive breakpoints implemented for `1180px`, `960px` (sidebar collapses to slide-in drawer; assistant conversation list collapses to drawer), `640px` (single-column metric cards, compact topbar), and `420px` (compact selects and padding).
   - `components.css`: Horizontal scroll containers (`.table-wrap`, `.diagram-viewport`), `overflow-x: hidden` on `html, body`, `touch-friendly` buttons (`min-height: 38px` / `40px` menu button), accessible `:focus-visible` outline rings, and `prefers-reduced-motion` support.
4. **Static Verification:** `eslint .` passed with `0` errors / `0` warnings; `vite build` succeeded cleanly in `253 ms` (`110` modules, CSS `30.61 kB`, JS `600.47 kB`).

---

## 3. Manual Visual Verification Checklist (for Reviewer)

Start the isolated backend and frontend preview server (using Microsoft Edge or Chrome):

```powershell
# Terminal 1 — Isolated Backend (protects production data)
$env:NL_TO_SQL_DATA_DIR = "$env:TEMP\nl2sql_phase8_review"
$env:PYTHONPATH = "backend"
.\backend\venv\Scripts\python.exe -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000

# Terminal 2 — Production Frontend Preview
cd frontend
npx.cmd vite preview --host 127.0.0.1 --port 5173 --strictPort
```

Open `http://127.0.0.1:5173` in Microsoft Edge (`DevTools → Toggle Device Emulation`) and capture/inspect:

| # | Screenshot / View | Width(s) | What to Check |
|---|---|---|---|
| 1 | Desktop Dashboard (`#/`) | `1440px`, `1024px` | Sidebar, topbar selectors, health pill, 4 KPI cards, Recent Datasets/Conversations, zero clipping |
| 2 | Workspaces (`#/workspaces`) | `1440px` | Create workspace modal, active highlight, switch to empty workspace (zero data leakage), consistency badge |
| 3 | Dataset Upload & Listing (`#/datasets`) | `1440px` | Drag-and-drop modal, CSV/XLSX/XLS & 25 MB limits, progress bar, soft-delete & restore tabs |
| 4 | Dataset Details (`#/datasets/{id}`) | `1440px` | Columns & Profile table, Distinct Sample Values tab, Column Normalization Mapping tab |
| 5 | Schema Manager (`#/schema`) | `1440px`, `768px` | Zoomable SVG ER diagram, legend lines (Declared/Confirmed/Suggested/Stale/Rejected), confirmation warning modal |
| 6 | SQL Assistant (`#/assistant`) | `1440px` | Conversation sidebar, context bar, language selector, composer, graceful HTTP 503 banner (if Ollama offline) or live SQLDisplay + ExplanationCard + ResultTable + Visualization (when Ollama running) |
| 7 | Mobile Dashboard (`#/`) | `390px`, `360px` | No horizontal overflow (`document.documentElement.scrollWidth <= window.innerWidth`), mobile drawer opens/closes with Escape |
| 8 | Mobile SQL Assistant (`#/assistant`) | `390px`, `360px` | Mobile Conversations drawer button, composer wraps cleanly, no overflowing buttons or tables |

### Additional Checks With Live Ollama (`qwen2.5:1.5b`)
When Ollama is started locally (`ollama serve`), verify live:
1. English query (`Show all students in CSE department.`) → 4-stage `SQLDisplay` badges green, `ResultTable` rows, `ExplanationCard`.
2. Telugu / mixed query (`మొత్తం రికార్డుల సంఖ్య ఎంత?`) → language badges match backend `detected_language` / `response_language`.
3. Follow-up query → `Follow-up Turn` badge and revision increment persisted after full browser reload.
4. Grouped/aggregate query → Chart.js `Pie`/`Bar` visualization + Table Fallback toggle.
