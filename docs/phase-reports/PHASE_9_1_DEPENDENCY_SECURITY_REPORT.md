# Phase 9.1 — Dependency Security Audit & Remediation Report

**Project:** Enhancing Natural Language to SQL Systems through Multilingual and Conversational Query Processing  
**Date:** 2026-12-23  
**Scope:** Frontend npm dependency audit (`frontend/package.json`, `frontend/package-lock.json`)

---

## 1. Pre-Remediation Audit Summary

Before remediation, `npm audit --json` reported **9 vulnerabilities** (`0` low, `4` moderate, `3` high, `2` critical) across `195` total packages (`33` prod, `163` dev, `27` optional).

**Crucial Scope Finding:** `npm audit --omit=dev` returned **`found 0 vulnerabilities`**. Zero runtime production dependencies (`react`, `react-dom`, `axios`, `chart.js`, `react-chartjs-2`) were affected. All 9 advisories affected **development/build tooling** (`eslint`, `vite`, and their transitive dependencies).

---

## 2. Detailed Advisory Inventory (Before → After)

| Package | Severity | Direct / Transitive | Scope | Affected Version | Advisory ID(s) | Fixed Version Applied | Resolution |
|---|---|---|---|---|---|---|---|
| `vite` | **Critical** | Direct (`devDependencies`) | Dev / Build | `8.3.0` (`8.3.0 - 8.3.6`) | `GHSA-p4f5-76q4-ffq7` (critical), `GHSA-587h-7wmj-h5pm` (high), `GHSA-698v-4r3x-3vcv`, `GHSA-r825-w8mm-5pxw`, `GHSA-rq7h-c2jc-7f22`, `GHSA-vfpm-58rq-9qcg` (moderate), `GHSA-9jrq-w75r-8gcw` (low) | **`8.4.5`** | Compatible minor update |
| `cross-spawn` | **Critical** | Transitive (`eslint`) | Dev | `7.0.6` (`7.0.0 - 7.1.0`) | `GHSA-ghv9-86vm-4v8m` (critical), `GHSA-m6qr-m48x-3xhh`, `GHSA-w3gc-668g-rf8f` (high) | **`7.1.2`** | Compatible minor update |
| `brace-expansion` | **High** | Transitive (`minimatch` / `eslint`) | Dev | `5.0.9` (`4.0.0 - 5.0.11`) | `GHSA-qhr7-859c-m2p7`, `GHSA-6j4f-fj2g-mc7p` (high), `GHSA-q2hr-2g5m-vwhr` (moderate) | **`5.1.6`** | Compatible minor update |
| `source-map-js` | **High** | Transitive (`postcss` / `vite`) | Dev / Build | `1.2.1` (`1.0.0 - 1.2.1`) | `GHSA-68fv-2mgg-jv7q` (high) | **`1.3.0`** | Compatible minor update |
| `zod` | **High** | Transitive (`eslint-plugin-react-hooks`) | Dev | `4.6.5` (`<4.6.6`) | `GHSA-mrhx-c7xc-m3w5` (high) | **`4.6.7`** | Compatible patch update |
| `eslint` | Moderate | Direct (`devDependencies`) | Dev | `10.10.0` (`<=10.14.0`) | via `minimatch` | **`10.17.0`** | Compatible minor update |
| `@eslint/config-array` | Moderate | Transitive (`eslint`) | Dev | `0.23.5` (`0.23.0 - 0.23.5`) | via `minimatch` | **`0.23.7`** | Compatible patch update |
| `minimatch` | Moderate | Transitive (`eslint`, `@eslint/config-array`) | Dev | `10.2.6` (`7.0.0 - 11.0.7`) | `GHSA-g3hv-75wg-m249`, `GHSA-c859-jr93-m5j4` (moderate) | **`11.0.22`** | Updated via `eslint 10.17.0` |
| `semver` | Moderate | Transitive (`eslint` / tooling) | Dev | `6.3.1` (`6.0.0 - 6.3.1`) | `GHSA-rfgr-cjwv-66j6` (moderate) | **`6.3.2`** | Compatible patch update |

*Additional lockfile updates pulled compatibly:* `postcss 8.5.28 → 8.5.35`, `rolldown 1.2.8 → 1.5.1`, `@rolldown/binding-win32-x64-msvc 1.2.8 → 1.5.1`, `nanoid 3.3.19 → 3.3.20`, `eslint-scope 9.1.2 → 9.1.3`, `@types/estree 1.0.9 → 1.0.11`.

---

## 3. Remediation Command & Verification

`npm audit fix --force` was **NOT** used. A dry run (`npm.cmd --prefix frontend audit fix --dry-run`) confirmed all 9 advisories resolved via non-breaking semver updates before applying:

```text
npm.cmd --prefix frontend audit fix     → added 2, removed 2, changed 16 — found 0 vulnerabilities
npm.cmd --prefix frontend audit         → found 0 vulnerabilities
npm.cmd --prefix frontend ci            → added 170, audited 171 — found 0 vulnerabilities
npm.cmd --prefix frontend run lint      → PASS (0 errors, 0 warnings)
npm.cmd --prefix frontend run build     → PASS (vite v8.4.5, 114 modules, 255 ms, 0 warnings)
```

---

## 4. Compatibility & Residual Risk

- **Production dependencies (`react 19.3.0`, `react-dom 19.3.0`, `axios 1.22.0`, `chart.js 4.5.1`, `react-chartjs-2 5.3.1`):** Unchanged and verified compatible with Vite `8.4.5` (`SQLAssistantPage` chunk includes Chart.js and built cleanly in `255 ms`).
- **Remaining advisories:** **`0` (`0` critical, `0` high, `0` moderate, `0` low).**
- **Note:** Continue running `npm audit` and Python `pip-audit` in CI prior to releases.
