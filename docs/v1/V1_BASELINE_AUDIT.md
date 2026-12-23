# North Client Acquisition Platform — V1 Baseline Audit

**Date:** 2026-12-24  
**Auditor:** Principal Software Architect / Full-Stack / AI / DevOps / QA / Security Audit  
**Repository:** `https://github.com/UzairAhmad88/North-Client-Acquisition-Platform.git`  
**Local Workspace:** `d:\Agents Doc Dov\Agen Dev\uzaii-develop-by-norths`  
**Branch:** `main` (tracking `origin/main`)  
**HEAD Commit:** `f101713` (`feat(auth): set default super admin user to imuzairahmad8@gmail.com and configure Serper web search API key`)  
**Working Tree:** Clean at start of audit  
**Live URL:** `https://clientacquisitionplatform.vercel.app/dashboard`

---

## 1. Executive Summary & Evidence-Based Completion Estimate

Despite `docs/BUILD_STATUS.md` claiming Phases 01–38+ are `PASS`, direct inspection of the actual source code, environment, and live deployment reveals **critical gaps between claimed completion and verified runtime reality**:

1. **Live production backend is unreachable (HTTP 404).** Both `GET /health` and `GET /api/v1/dashboard/summary` on `https://clientacquisitionplatform.vercel.app` return **404 Not Found**.
2. **Authentication is bypassed in the frontend.** `frontend/lib/auth/auth-context.tsx` silently catches any login or `/auth/me` error and logs the user in as `SUPER_ADMIN` (`imuzairahmad8@gmail.com`) with a fake token (`demo_sovereign_token_123`).
3. **Dashboard and Lead CRM mask backend failures with hardcoded mock data.** `frontend/lib/api/dashboard.ts` returns `MOCK_DASHBOARD_SUMMARY` and `frontend/lib/api/leads.ts` returns `MOCK_LEADS` whenever API requests fail.
4. **No real LLM provider adapters exist.** `integrations/ai/providers/` only contains `mock.py`. `integrations/ai/router.py` always defaults to `MockAIProvider()`. `settings.gemini_api_key`, `settings.mistral_api_key`, and `settings.hf_token` are declared in `config.py` but never wired into any adapter.
5. **Core agents rely on mock execution.** `AuditAgent` hardcodes `AuditService.get_runner("MOCK")`. `QualificationAgent` overwrites its deterministic summary with `MockAIProvider`'s placeholder text (`"Mock completion result successfully generated."`). `ResearchAgent` calls `AIRouter()` (mock) without real web search/fetch tool wiring.
6. **Backend database silently falls back to local SQLite.** `backend/app/core/database.py` catches any PostgreSQL error (with `connect_timeout=1`) and silently initializes `./uzaii.db` with `try/except: pass`.
7. **Massive scope creep in repo:** 117 API route files, 88+ dashboard routes, 72 migrations, and 53 agent folders exist alongside V1. Per scope rules, unrelated modules are preserved and not removed.
8. **Mixed import paths in router:** `backend/app/api/v1/router.py` mixes `from app.api.v1.*` with `from backend.app.api.v1.*` (line 77 unguarded).

### Evidence-Based V1 Completion Estimate (Baseline)

| Category | Weight | Score | Notes |
|---|---|---|---|
| Architecture & Data Models | 15% | 12% | Strong SQLAlchemy/Pydantic scaffolding; 72 migrations present |
| Auth & Security | 10% | 2% | Frontend auth bypass; wildcard CORS w/ credentials; weak default SECRET_KEY; PBKDF2 reduced to 20k; keys in `frontend/.env.local` |
| Dashboard & Core CRM (Real DB) | 15% | 7% | API routes exist, but frontend falls back to hardcoded mocks |
| Discovery, Research & Audit | 15% | 5% | Interfaces & SSRF/parser scaffolding exist; AuditAgent hardcoded to MOCK; no live Serper wiring in agents |
| Multi-Agent & Orchestrator | 15% | 6% | `BaseAgent`, `WorkflowGraph`, 4 agents exist; all wired to `MockAIProvider` |
| Qualification, Scoring & Recs | 10% | 6% | Deterministic engines exist; QualificationAgent summary overwritten by mock |
| Outreach & Human Controls | 10% | 7% | `CommunicationGuard`, `REAL_SEND=false`, DNC, approval engine present; needs live E2E verification |
| Production Deployment & Verification | 10% | 1% | Frontend deploys (200), `/dashboard` redirects to `/login`, **API returns 404** |
| **TOTAL V1 BASELINE** | **100%** | **~46%** | **Estimated verified V1 completion (scaffolding is high; live integration & real AI are low)** |

---

## 2. Existing Architecture

- **Frontend:** Next.js (App Router, `latest`), React, TypeScript (`tsc --noEmit` PASS), Tailwind CSS v4, `@tanstack/react-query`, `lucide-react`, `recharts`, `zod`, `react-hook-form`.
  - Root: `frontend/` (`package.json`, `pnpm-lock.yaml`, `package-lock.json` — note both lockfiles exist).
  - Pages in `frontend/app/(dashboard)/` cover V1 routes: `dashboard`, `businesses`, `leads`, `discover`, `research`, `audits`, `agents`, `services`, `outreach`, `follow-ups`, `analytics`.
  - Login page: `frontend/app/(auth)/login/page.tsx`.
- **Backend:** Python (>=3.11), FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic (72 migrations), PyJWT, httpx.
  - Entrypoint: `backend/app/main.py` (also wrapped by `api/py_backend.py` for Vercel).
  - API router: `backend/app/api/v1/router.py` (mounts 117 route modules).
  - Note: `backend/uzaii.db` (25 MB) and `./uzaii.db` (25 MB) exist locally (gitignored).
- **Agents:** `agents/core/` runtime (`BaseAgent`, `AgentRegistry`, `AgentContext`, `AgentState`, `AgentBudget`, `permissions.py`, `validation.py`), `agents/orchestrator/` (`WorkflowGraph`, `nodes.py`, `transitions.py`), and specialized V1 agents:
  - `agents/research/agent.py` (`ResearchAgent`)
  - `agents/audit/agent.py` (`AuditAgent`)
  - `agents/qualification/agent.py` (`QualificationAgent`)
  - `agents/personalization/agent.py` (`PersonalizationAgent`)
  - **Missing as standalone named agent:** `RecommendationAgent` (exists as deterministic service in `backend/app/services/recommendations/`, needs proper agent wrapper/integration in the V1 orchestrator).
- **Infrastructure:** `docker-compose.yml` (postgres:16-alpine, redis:7-alpine, backend, frontend), `vercel.json` (root and frontend/ and backend/), `Makefile`.

---

## 3. Feature Inventory (V1 Scope)

| # | V1 Capability | Status | Evidence / Notes |
|---|---|---|---|
| 1 | Authentication & user workspace | `PRESENT_BUT_NOT_FUNCTIONAL` | Backend `/api/v1/auth/*` exists, but frontend `auth-context.tsx` silently bypasses login/session failures and grants `SUPER_ADMIN`. `PBKDF2_ITERATIONS` downgraded to `20_000`. |
| 2 | Dashboard with real DB-backed info | `PARTIALLY_IMPLEMENTED` | Backend `GET /api/v1/dashboard/summary` exists; frontend `dashboard.ts` silently returns `MOCK_DASHBOARD_SUMMARY` on failure. |
| 3 | Business & prospect management | `PARTIALLY_IMPLEMENTED` | `backend/app/api/v1/businesses.py` has CRUD, duplicate check, archive/restore, data quality. Needs live backend & DB verification. |
| 4 | Prospect discovery / manual registration | `PARTIALLY_IMPLEMENTED` | `/discover` route and `discovery.py` API exist; manual entry exists; live search provider (Serper) not verified in runtime. |
| 5 | Prospect research & info extraction | `PARTIALLY_IMPLEMENTED` | `backend/app/services/research/` has `provider.py`, `web_provider.py`, `mock_provider.py`, `service.py`. Live execution unverified. |
| 6 | Website & digital-presence auditing | `PARTIALLY_IMPLEMENTED` | `backend/app/services/audit/` exists; `AuditAgent` hardcodes `MOCK` runner. |
| 7 | Four specialized AI agents | `PARTIALLY_IMPLEMENTED` | `ResearchAgent`, `AuditAgent`, `QualificationAgent` exist (all mock-wired). **No dedicated `RecommendationAgent` class yet** (service exists). |
| 8 | AI orchestrator | `IMPLEMENTED_NOT_INTEGRATED` | `WorkflowGraph` exists in `agents/orchestrator/graph.py`; needs unified V1 pipeline endpoint executing Research → Audit → Qualification → Scoring → Recommendation. |
| 9 | Lead qualification & explainable scoring | `PARTIALLY_IMPLEMENTED` | `ScoringEngine` and `QualificationEngine` exist; `QualificationAgent` overwrites summary with mock string. |
| 10 | Service recommendations | `PARTIALLY_IMPLEMENTED` | `backend/app/services/recommendations/` and API exist; needs `RecommendationAgent` wrapper & orchestrator integration. |
| 11 | Combined prospect intelligence reports | `IMPLEMENTED_NOT_INTEGRATED` | Individual data views exist across tabs; unified persisted intelligence report view & API needs verification/completion. |
| 12 | Lead management & pipeline | `PARTIALLY_IMPLEMENTED` | `backend/app/api/v1/leads.py` exists; frontend `leads.ts` silently returns `MOCK_LEADS` on error. |
| 13 | Activity history, notes & follow-ups | `PARTIALLY_IMPLEMENTED` | `followups.py` API and `/follow-ups` route exist; needs E2E verification. |
| 14 | Personalized outreach draft generation | `PARTIALLY_IMPLEMENTED` | `PersonalizationAgent` & `outreach_drafts` exist; uses `MockAIProvider`. |
| 15 | Human review & approval controls | `PARTIALLY_IMPLEMENTED` | `ApprovalEngine`, `CommunicationGuard`, `REAL_SEND=false`, DNC exist; needs verification. |
| 16 | Analytics for completed workflow | `PARTIALLY_IMPLEMENTED` | `analytics.py` API and `/analytics` page exist; needs verification against real DB data. |
| 17 | Production deployment & ops verification | `PRESENT_BUT_NOT_FUNCTIONAL` | Frontend loads (200) on Vercel; `/dashboard` redirects to `/login`. **Backend `/health` and `/api/v1/dashboard/summary` return HTTP 404.** |

---

## 4. Security Issues Identified

1. **[CRITICAL] Frontend Auth Bypass (`frontend/lib/auth/auth-context.tsx`):** Any failed login or `/auth/me` call silently sets a `SUPER_ADMIN` user (`imuzairahmad8@gmail.com`) and stores `demo_sovereign_token_123`.
2. **[HIGH] CORS Wildcard with Credentials (`backend/app/core/config.py`, `backend/app/main.py`):** `cors_origins` contains `"*"` while `allow_credentials=True` is enabled.
3. **[HIGH] Weak Default `SECRET_KEY` (`backend/app/core/config.py`):** Hardcoded default `"change-me-to-a-secure-32-character-secret-key-in-production"`.
4. **[HIGH] Reduced Password Hashing Cost (`backend/app/core/security.py`):** `PBKDF2_ITERATIONS = 20_000` (docs claim 600,000; OWASP recommends >=600,000 for PBKDF2-SHA256).
5. **[MEDIUM] Server Secrets in Frontend Env File (`frontend/.env.local`):** Contains `GEMINI_API_KEY`, `MISTRAL_API_KEY`, `HF_TOKEN`, `SERPER_API_KEY` (file is gitignored; values NOT printed or exposed).
6. **[MEDIUM] Hardcoded Localhost Fallbacks in Frontend (`frontend/lib/api/client.ts` & 5 other API modules):** `client.ts` falls back to `http://127.0.0.1:8000`, `http://localhost:8000`, `http://127.0.0.1:8008`, `http://localhost:8008` in all environments.

---

## 5. Deployment Problems

1. **Vercel API 404:** `vercel.json` rewrites `/api/v1/:path*` and `/health` to `/api/py_backend`, while `frontend/vercel.json` also exists with the same rewrite. On the live deployment (`https://clientacquisitionplatform.vercel.app`), both `/health` and `/api/v1/dashboard/summary` return **HTTP 404**.
2. **Database Ephemerality:** `backend/app/core/database.py` silently falls back to `sqlite:///./uzaii.db` on any PostgreSQL error. In serverless or container deployments, this causes silent data loss or read-only filesystem errors.
3. **Mixed Lockfiles:** Both `frontend/pnpm-lock.yaml` and `frontend/package-lock.json` exist.
4. **Unguarded Root-Relative Import:** `backend/app/api/v1/router.py` line 77 uses `from backend.app.api.v1.autonomous_data_knowledge_os import ...` without fallback, breaking standalone `backend/` execution.

---

## 6. Baseline Verification Results

| Check | Command / Target | Result | Details |
|---|---|---|---|
| Git status | `git status` | **PASS** | Clean working tree on `main` (`f101713`) |
| Frontend TypeScript | `cd frontend; npx tsc --noEmit` | **PASS** | `TSC_EXIT=0` (zero TypeScript errors) |
| Node / pnpm | `node --version; pnpm --version` | **PASS** | `v24.18.0` / `11.9.0` |
| Python (default PATH) | `python --version` | **BLOCKED** | Windows Store stub on PATH (`EXIT=9009`); `uv` has Python `3.11.16` and `3.12.14` installed |
| Backend venv | `uv run --no-project --python 3.11 ...` | **NOT INSTALLED** | No project venv found; `fastapi` not in default uv Python |
| Live Frontend `/dashboard` | Browser inspection | **PASS (Redirect)** | HTTP `200`, redirects client-side to `/login` |
| Live Frontend `/` | Browser inspection | **PASS** | HTTP `200`, landing page renders with nav links |
| Live Backend `/health` | `Invoke-WebRequest .../health` | **FAIL** | **HTTP 404 Not Found** |
| Live Backend `/api/v1/dashboard/summary` | `Invoke-WebRequest .../api/v1/dashboard/summary` | **FAIL** | **HTTP 404 Not Found** |

---

## 7. Exact Prioritized Remaining Work

1. **Phase 1 — Stabilize Foundation (Immediate):**
   - Set up isolated Python 3.11 `.venv` using `uv` and install backend dependencies.
   - Fix `backend/app/api/v1/router.py` mixed import (line 77) so `backend/` runs standalone cleanly.
   - Fix `backend/app/core/config.py` (remove `"*"` from CORS with credentials, add production secret warning/validation, keep safe defaults for dev).
   - Fix `backend/app/core/security.py` (restore `PBKDF2_ITERATIONS = 600_000` with backward compatibility for existing hashes — `verify_password` already reads iterations from the stored hash!).
   - Fix `backend/app/core/database.py` (only fall back to SQLite explicitly in non-production / when `DATABASE_URL` is SQLite or unreachable in `development`; fail loud in `production`).
   - **Remove frontend auth bypass** in `frontend/lib/auth/auth-context.tsx` so failed login throws a real error and failed `/auth/me` clears the invalid token.
   - **Remove localhost fallback array** in `frontend/lib/api/client.ts` for production; use `NEXT_PUBLIC_API_URL` or same-origin `/api/v1` cleanly.
   - **Remove silent mock fallbacks** in `frontend/lib/api/dashboard.ts` and `frontend/lib/api/leads.ts` so real errors surface properly instead of faking data.
   - Run full backend import check, DB migrations check, and frontend build.

2. **Phase 2 — Core Business Workflow Verification & Fixes:**
   - Verify Business, Lead, Contact, Service Catalog, Follow-up, and Dashboard endpoints against the real DB and ensure frontend forms/pages persist and display real data.

3. **Phase 3 — Discovery, Research & Audit (Real Providers + SSRF):**
   - Wire SSRF protection and real HTTP/Serper search integration where configured, with clear `MOCK`/`MANUAL` labeling when external keys or networks are unavailable.
   - Remove hardcoded `"MOCK"` runner from `AuditAgent`.

4. **Phase 4 — Multi-Agent & AI Orchestrator:**
   - Implement real `GeminiProvider` / `MistralProvider` / `HuggingFaceProvider` adapters in `integrations/ai/providers/` with graceful deterministic fallback to `MockAIProvider` (explicitly marked `provider="fallback"`).
   - Wire `AIRouter` to read env config.
   - Fix `QualificationAgent` so mock responses never overwrite real deterministic summaries.
   - Add `RecommendationAgent` wrapping the recommendation engine.
   - Create/verify unified V1 orchestrator pipeline (`Research -> Audit -> Qualification -> Scoring -> Recommendation -> Intelligence Report`) with execution persistence.

5. **Phase 5 — Qualification, Scoring & Decision Support:**
   - Verify explainable scoring (separate data-quality vs opportunity score), confidence, missing data, and evidence-grounded recommendations.

6. **Phase 6 — Outreach & Human-Controlled Acquisition:**
   - Verify `REAL_SEND=false`, draft creation/editing/versioning, approval/rejection, DNC enforcement, and zero agent send permissions.

7. **Phase 7 — Integration, Testing & Quality Gate:**
   - Run unit, integration, agent, security, and E2E tests across the complete V1 journey.

8. **Phase 8 — Production Deployment & Release Verification:**
   - Fix Vercel configuration / Python backend deployment notes, verify build, prepare all required `docs/v1/*.md` reports, and create a clean source handoff ZIP.
