# North Client Acquisition Platform — V1 Test Report

**Date:** 2026-12-24  
**Environment:** Windows PowerShell 5.1, Node `v24.18.0`, pnpm `11.9.0`, Python `3.11.16` (`.venv` via `uv`)

## Verification Matrix

| Check | Command / Target | Result | Details |
|---|---|---|---|
| Frontend TypeScript | `cd frontend; npx tsc --noEmit` | **PASS** | `TSC_EXIT=0` |
| Frontend Production Build | `pnpm --prefix frontend build` | **PASS** | `BUILD_EXIT=0` |
| Backend Startup & Health | `TestClient` `/health`, `/health/live`, `/health/ready` | **PASS** | All returned HTTP `200` (`database: connected` via dev SQLite fallback) |
| Backend Unauth Guard | `GET /api/v1/auth/me` (no token) | **PASS** | HTTP `401` (`AUTH_REQUIRED`) |
| Phase 2 Core API Roundtrip | `register` -> `me` -> `businesses` -> `check-duplicate` -> `leads` -> `dashboard/summary` -> `services` | **PASS** | `P2_EXIT=0`; dashboard reflected real DB counts (`total_count: 1`) |
| SSRF Protection | 10 malicious/internal URLs (`127.0.0.1`, `localhost`, `169.254.169.254`, `10.0.0.1`, `192.168.1.1`, `[::1]`, `[::ffff:127.0.0.1]`, `file://`, `ftp://`, `metadata.google.internal`) | **PASS** | `10/10` blocked with `SecurityValidationError` |
| Outreach Safety & Agent Permissions | `settings.real_send` & permission intersection on 4 V1 agents | **PASS** | `REAL_SEND=False`; zero forbidden send permissions |
| 4-Agent Orchestrator Pipeline | `WorkflowGraph` (`Research -> Audit -> Qualify -> Recommend`) | **PASS** | `COMPLETED`, `ERRORS=[]`, `NO_WEBSITE` handled, real qualification summary preserved, `1` grounded recommendation |
| Core V1 Pytest Suite (16 files) | `pytest ../tests/unit/backend/test_*.py ...` | **FAIL (Pre-existing Fixture Issue)** | `4 passed, 87 errors` — `Base.metadata.create_all()` fails in SQLite test fixtures due to **21 duplicate indexes** across **1,448 tables** from non-V1 `extend_existing=True` enterprise models |
| Live Frontend `/dashboard` | Browser check on `https://clientacquisitionplatform.vercel.app/dashboard` | **PASS (Redirect)** | HTTP `200`, redirects client-side to `/login` |
| Live Backend `/health` | `Invoke-WebRequest .../health` | **FAIL** | **HTTP 404 Not Found** |
| Live Backend `/api/v1/dashboard/summary` | `Invoke-WebRequest .../api/v1/dashboard/summary` | **FAIL** | **HTTP 404 Not Found** |
| Local PostgreSQL (port 5432) | TCP connect check on startup | **BLOCKED** | Connection refused; dev mode fell back explicitly to SQLite |

## Known Pre-Existing Non-V1 Blocker

`Base.metadata.tables` contains `1,448` tables and `21` duplicate index definitions caused by `extend_existing=True` across non-V1 enterprise modules (e.g., `experiments`, `experiment_results`, `data_quality_results`, `analytics_query_runs`, `forecast_runs`, `ai_incidents`, `security_events`, `data_sources`, `data_contracts`, `data_lineage_edges`, etc.). Because `tests/unit/backend/*` fixtures call `Base.metadata.create_all()` on a fresh SQLite DB, pytest fails during fixture setup before running those 87 tests.
