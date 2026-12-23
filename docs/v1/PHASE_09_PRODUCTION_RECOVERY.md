# Phase 09 — Production Backend Recovery & Deployment Readiness

**Date:** 2026-12-24  
**Status:** Locally complete; live production deployment **BLOCKED** pending external hosting & managed PostgreSQL configuration.  
**Branch / HEAD:** `main` @ `f101713` (uncommitted local changes; no commit/push performed)

---

## 1. Original Production 404 Root Cause (Reproduced)

Live HTTP checks against `https://clientacquisitionplatform.vercel.app`:

| Path | HTTP Status | `x-matched-path` | `x-vercel-error` |
|---|---|---|---|
| `/health` | `404` | `/404` | `""` |
| `/health/live` | `404` | `/404` | `""` |
| `/health/ready` | `404` | `/404` | `""` |
| `/api/v1/dashboard/summary` | `404` | `/404` | `""` |
| `/api/py_backend` | `404` | `/404` | `""` |

**Diagnosis:** Root `vercel.json` specifies `"framework": "nextjs"`, `"buildCommand": "pnpm --prefix frontend build"`, and `"outputDirectory": "frontend/.next"`. Vercel therefore treats the deployment as a **Next.js-only frontend build** and never builds or routes `api/py_backend.py` as a Python serverless function. The `404` comes directly from Next.js (`/404`), not from a Python crash.

Additional deployment defects found during inspection:
1. `backend/Dockerfile` only copied `app ./app` (omitting `agents/`, `integrations/`, `workers/`, `migrations/`, `alembic.ini`), so container startup would fail with `ModuleNotFoundError`.
2. `backend/migrations/versions/014_add_risk_quality_tables.py` referenced `down_revision = "013"` instead of `"013_add_outreach_system_tables"`, breaking `alembic heads` and `alembic upgrade head` (`KeyError: '013'`).
3. `backend/migrations/env.py` did not escape `%` in `sqlalchemy.url` (ConfigParser interpolation hazard for URL-encoded passwords) or normalize `postgres://` / `postgresql://` URLs for `psycopg` v3.
4. `backend/app/core/config.py` lacked explicit fail-fast validation in `APP_ENV=production` for weak `SECRET_KEY`, wildcard `CORS_ORIGINS`, or SQLite `DATABASE_URL`.

---

## 2. Architecture Decision: Option B — Separate FastAPI Hosting + Vercel Frontend

| Criterion | Option A: Vercel Python Serverless | Option B: Separate Container / PaaS + Vercel Frontend |
|---|---|---|
| Repo compatibility | Poor: `framework: nextjs` ignores `api/py_backend.py`; 117 routers & 1,448 models create heavy cold starts | High: runs `uvicorn app.main:app` persistently using fixed `backend/Dockerfile` |
| PostgreSQL connectivity | Serverless pooling complexity (PgBouncer/Neon) | Direct persistent psycopg v3 connection pool |
| Cold-start / timeouts | Risky (~15–20s import time; serverless bundle limits) | Minimal; container stays warm with `/health/live` check |
| Alembic migrations | Awkward to run from serverless | Native `alembic upgrade head` inside container/release command |
| Security & CORS | Same-origin, but mixes frontend/backend builds | Explicit `CORS_ORIGINS` allowing `https://clientacquisitionplatform.vercel.app` |
| Cost & complexity | Single platform, high debugging friction | Two simple services (Vercel free tier + container PaaS e.g. Render/Railway/Fly.io/Cloud Run) |

**Decision:** **Option B** — Keep Vercel strictly for the Next.js frontend and deploy FastAPI via Docker container (`backend/Dockerfile`, built from repo root) on a managed container/PaaS host connected to managed PostgreSQL.

---

## 3. Repository Changes Made in Phase 09

- [backend/app/core/config.py](file:///d:/Agents%20Doc%20Dov/Agen%20Dev/uzaii-develop-by-norths/backend/app/core/config.py): Added `validate_production_safety()` to fail fast when `APP_ENV=production` has weak/default `SECRET_KEY` (<32 chars), `*` in `CORS_ORIGINS`, or SQLite `DATABASE_URL`.
- [backend/app/core/database.py](file:///d:/Agents%20Doc%20Dov/Agen%20Dev/uzaii-develop-by-norths/backend/app/core/database.py): Added `normalize_database_url()` to convert `postgres://` and `postgresql://` to `postgresql+psycopg://` for psycopg v3.
- [backend/migrations/env.py](file:///d:/Agents%20Doc%20Dov/Agen%20Dev/uzaii-develop-by-norths/backend/migrations/env.py): Uses `normalize_database_url()` and escapes `%` as `%%` for ConfigParser safety.
- [backend/migrations/versions/014_add_risk_quality_tables.py](file:///d:/Agents%20Doc%20Dov/Agen%20Dev/uzaii-develop-by-norths/backend/migrations/versions/014_add_risk_quality_tables.py): Fixed broken `down_revision` from `"013"` to `"013_add_outreach_system_tables"`.
- [backend/Dockerfile](file:///d:/Agents%20Doc%20Dov/Agen%20Dev/uzaii-develop-by-norths/backend/Dockerfile): Rebuilt to use repo root context, copy `backend/app`, `backend/migrations`, `backend/alembic.ini`, `agents`, `integrations`, `workers`, run as non-root `appuser`, honor `${PORT:-8000}`, and include `/health/live` healthcheck.
- [docker-compose.yml](file:///d:/Agents%20Doc%20Dov/Agen%20Dev/uzaii-develop-by-norths/docker-compose.yml): Updated backend build context to `.` with `dockerfile: backend/Dockerfile` and mounted `agents`, `integrations`, `workers`.
- [vercel.json](file:///d:/Agents%20Doc%20Dov/Agen%20Dev/uzaii-develop-by-norths/vercel.json) & [frontend/vercel.json](file:///d:/Agents%20Doc%20Dov/Agen%20Dev/uzaii-develop-by-norths/frontend/vercel.json): Removed dead `/api/py_backend` rewrites so Vercel cleanly serves the Next.js frontend.

---

## 4. Verification Status Summary

| Gate | Status | Evidence |
|---|---|---|
| Gate A — Backend health, auth 401, CORS, prod fail-safe | **VERIFIED (PASS)** | `/health`, `/health/live`, `/health/ready` `200`; `/api/v1/auth/me` unauth `401`; CORS allows configured origin & rejects unknown origin; 3/3 prod fail-safes raised `RuntimeError` |
| Gate B — DB URL normalization & Alembic discovery | **VERIFIED (PASS)** | `normalize_database_url` handles all formats; `alembic heads` → `071 (head)` (`ALEMBIC_EXIT=0`) |
| Gate B — Live PostgreSQL migrations & persistence | **BLOCKED** | No PostgreSQL instance/credentials available in this environment |
| Gate C — Frontend typecheck & production build | **VERIFIED (PASS)** | `npx tsc --noEmit` (`TSC_EXIT=0`); `pnpm build` (`BUILD_EXIT=0`) |
| Gate D — Deployment config validation | **VERIFIED (PASS)** | Both `vercel.json` files valid JSON with zero conflicting rewrites; `backend/Dockerfile` & `docker-compose.yml` aligned |
| Gate E — Regression (SSRF, `REAL_SEND=false`, 4-agent pipeline) | **VERIFIED (PASS)** | `GATE_E_REGRESSION=PASS` |
| Live production API | **BLOCKED** | External backend hosting & env vars not yet deployed (out of scope for local-only Phase 09) |

---

## 5. Manual Deployment Instructions

1. **Provision Managed PostgreSQL** (e.g., Neon, Supabase, Render Postgres, or Railway Postgres) and copy its connection string as `DATABASE_URL`.
2. **Deploy Backend Container** (Render / Railway / Fly.io / Cloud Run):
   - Build context: repository root (`.`)
   - Dockerfile path: `backend/Dockerfile`
   - Health check path: `/health/live`
   - Release / startup migration command (run once against fresh DB): `alembic upgrade head` (from `/app/backend`), then optionally seed services (`python -m app.services.seed_catalog`).
   - Required backend env vars: `APP_ENV=production`, `SECRET_KEY` (>=32 random chars), `DATABASE_URL`, `CORS_ORIGINS=https://clientacquisitionplatform.vercel.app`, `REAL_SEND=false`, `AI_ENABLED=true`, `AI_PROVIDER=gemini`, `GEMINI_API_KEY`, `SERPER_API_KEY`.
3. **Configure Vercel Frontend Env Var:**
   - Set `NEXT_PUBLIC_API_URL=https://<your-deployed-backend-domain>/api/v1` in Vercel Project Settings → Environment Variables, then redeploy the frontend.
4. **Verify Live:**
   - `GET https://<backend>/health` → `200`
   - `GET https://<backend>/health/ready` → `200` (`database: connected`)
   - `GET https://<backend>/api/v1/auth/me` (unauth) → `401`
   - Log in at `https://clientacquisitionplatform.vercel.app/login` and verify `/dashboard` loads real database counts.
