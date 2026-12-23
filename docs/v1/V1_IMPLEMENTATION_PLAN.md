# North Client Acquisition Platform — V1 Implementation Plan

## Sequential Phase Strategy

1. **Phase 0 — Complete Repository & Deployment Audit** (`DONE`)
   - Inspect repo, git history, routes, models, agents, security, deployment, live URL.
   - Produce `docs/v1/V1_BASELINE_AUDIT.md`.
2. **Phase 1 — Stabilize Foundation** (`DONE`)
   - Python 3.11 `.venv` via `uv`; add missing runtime deps (`greenlet`, `sqlalchemy[asyncio]`, `python-multipart`).
   - Fix `router.py` mixed import.
   - Remove CORS wildcard with credentials.
   - Restore `PBKDF2_ITERATIONS = 600_000`.
   - Production DB refuses silent SQLite fallback.
   - Remove frontend auth bypass (`auth-context.tsx`), production localhost fallbacks (`client.ts`), and silent mock fallbacks (`dashboard.ts`, `leads.ts`).
3. **Phase 2 — Core Business Workflow** (`DONE` — local DB verified)
   - Verify Auth -> Business CRUD -> Dup check -> Lead CRUD -> Dashboard summary -> Services API.
   - Note: Seed catalog (`seed_catalog.py`) should be executed in target deployment DB.
4. **Phase 3 — Discovery, Research & Audit** (`DONE`)
   - Harden `integrations/web/security.py` (IPv4/IPv6/IPv4-mapped SSRF checks).
   - Fix `integrations/web/fetcher.py` redirect resolution via `urljoin`.
   - Remove hardcoded `"MOCK"` runner from `AuditAgent`.
5. **Phase 4 — Multi-Agent Implementation** (`DONE`)
   - Add real `GeminiAIProvider` (`integrations/ai/providers/gemini.py`) using `httpx`.
   - Wire `AIRouter` to read `AI_ENABLED`, `AI_PROVIDER`, `GEMINI_API_KEY` with explicit `mock_fallback`.
   - Fix `QualificationAgent` so mock/fallback responses never overwrite deterministic explanations.
   - Add `RecommendationAgent` (`agents/recommendation/agent.py`) completing the 4 specialized V1 agents.
   - Verify sequential 4-agent execution via `WorkflowGraph`.
6. **Phase 5 — Qualification, Scoring & Decision Support** (`DONE` — verified via pipeline & guards)
   - Confirm deterministic qualification, non-overwritten summary, and evidence-grounded recommendations.
7. **Phase 6 — Outreach & Human-Controlled Acquisition** (`DONE` — safety guards verified)
   - Confirm `REAL_SEND=false` default and zero outbound-send permissions on all 4 V1 agents.
8. **Phase 7 — Integration, Testing & Product Quality** (`PARTIAL` — pre-existing non-V1 index collision noted)
   - Frontend `tsc --noEmit`: PASS.
   - Frontend `next build`: PASS.
   - Core API roundtrip: PASS.
   - SSRF & agent safety tests: PASS.
   - 4-agent orchestrator test: PASS.
   - Pytest unit suite: 4 passed, 87 fixture errors caused by 21 pre-existing duplicate indexes across non-V1 `extend_existing=True` enterprise models (1,448 tables total).
9. **Phase 8 — Production Deployment & Release** (`BLOCKED` — external Vercel/DB deployment required)
   - Live Vercel frontend loads (200), `/dashboard` redirects to `/login`.
   - Live backend `/health` and `/api/v1/dashboard/summary` return HTTP 404.
   - Deployment requires configuring the Python backend hosting (or fixing Vercel Python build output), setting production `DATABASE_URL` (PostgreSQL), `SECRET_KEY`, `CORS_ORIGINS`, and `GEMINI_API_KEY`, and running Alembic migrations + `seed_catalog.py`.
