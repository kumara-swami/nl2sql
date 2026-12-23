# Phase 9.1 — Authentication & Admin Browser QA Report

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-23  
**Browser:** Microsoft Edge (headless via Playwright in isolated scratch venv `scratch\pw_venv`, `channel="msedge"`)  
**Target Stack:** Vite preview (`http://127.0.0.1:5173`, built with `VITE_API_BASE_URL=http://127.0.0.1:8000`) + isolated FastAPI (`http://127.0.0.1:8000`, `NL_TO_SQL_DATA_DIR=<tempfile>`)  
**Screenshots:** `docs/phase-reports/phase9_1_screenshots/` (`13` genuine PNG screenshots + `qa_results.json`)

---

## 1. Functional & Security Browser Checks (`ALL PASSED`)

| Check | Result | Evidence |
|---|---|---|
| Direct `#/workspaces` when unauthenticated | **PASS** | Renders `AuthPage` (`#auth-email` visible) |
| Direct `#/datasets` when unauthenticated | **PASS** | Renders `AuthPage` (`#auth-email` visible) |
| Direct `#/assistant` when unauthenticated | **PASS** | Renders `AuthPage` (`#auth-email` visible) |
| Direct `#/admin` when unauthenticated | **PASS** | Renders `AuthPage` (`#auth-email` visible) |
| Wrong-password login error | **PASS** | Generic `Authentication Required` / `Invalid email or password.` banner (`login_error_desktop_1440x900.png`) |
| First-user registration & Admin role display | **PASS** | Sidebar footer shows `Signed in: Admin`, `QA Admin`, `Sign Out`; `Admin` nav visible (`admin_users_desktop_1440x900.png`) |
| Audit Events table | **PASS** | Displays real `auth_register (success)` and `auth_login (failure)` rows (`admin_audit_desktop_1440x900.png`) |
| Session refresh survival across `page.reload()` | **PASS** | `HttpOnly` refresh cookie restores session automatically (`session_survived_reload: true`) |
| Logout clears state & returns to login | **PASS** | `logout_returned_to_login: true` |
| Second user isolation & RBAC | **PASS** | `Regular User` (`Member`) sees **NO** `Admin` nav link, **NO** `qaadmin@example.com` data; direct `#/admin` renders `Administrator Access Required` (`member_admin_denied_desktop_1440x900.png`) |
| `localStorage` hygiene | **PASS** | Zero passwords, zero `access_token`, zero `refresh_token` |
| Browser console secret hygiene | **PASS** | Zero passwords, zero `Bearer ` tokens, zero `access_token` |
| Uncaught JS page errors | **PASS** | `0` (`page_errors: []`) |

*Expected HTTP console logs observed (`5` total):* initial unauthenticated `POST /auth/refresh` (`401`), deliberate wrong-password `POST /auth/login` (`401`), and `GET /schema` (`404`) on brand-new empty workspaces before CSV upload.

---

## 2. Responsive Viewport Overflow Matrix (`10 / 10` Clean)

| View | `1440 × 900` | `1024 × 768` | `768 × 1024` | `390 × 844` | `360 × 800` |
|---|---|---|---|---|---|
| `login` (`AuthPage`) | `1440 === 1440` (**PASS**) | `1024 === 1024` (**PASS**) | `768 === 768` (**PASS**) | `390 === 390` (**PASS**) | `360 === 360` (**PASS**) |
| `admin_users` (`AdminPage`) | `1440 === 1440` (**PASS**) | `1024 === 1024` (**PASS**) | `768 === 768` (**PASS**) | `390 === 390` (**PASS**) | `360 === 360` (**PASS**) |

---

## 3. Captured Screenshot Inventory (`docs/phase-reports/phase9_1_screenshots/`)

1. `login_desktop_1440x900.png`
2. `login_laptop_1024x768.png`
3. `login_tablet_768x1024.png`
4. `login_mobile_390x844.png`
5. `login_small_mobile_360x800.png`
6. `login_error_desktop_1440x900.png`
7. `register_desktop_1440x900.png`
8. `admin_users_desktop_1440x900.png`
9. `admin_users_tablet_768x1024.png`
10. `admin_users_mobile_390x844.png`
11. `admin_users_small_mobile_360x800.png`
12. `admin_audit_desktop_1440x900.png`
13. `member_admin_denied_desktop_1440x900.png`
