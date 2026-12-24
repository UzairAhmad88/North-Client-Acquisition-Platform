# North Client Acquisition Platform — V1 Architecture

## High-Level Flow

```mermaid
flowchart LR
  User["Human Operator"] --> FE["Next.js Frontend (frontend/)"]
  FE -->|Bearer JWT, /api/v1| API["FastAPI Backend (backend/app/main.py)"]
  API --> DB[("PostgreSQL (prod) / SQLite (dev fallback)")]
  API --> Orch["WorkflowGraph Orchestrator (agents/orchestrator/)"]
  Orch --> R["ResearchAgent"]
  Orch --> A["AuditAgent"]
  Orch --> Q["QualificationAgent"]
  Orch --> Rec["RecommendationAgent"]
  R --> Web["Safe Web Fetcher + SSRF Guard"]
  A --> Web
  R --> AI["AIRouter -> GeminiAIProvider / mock_fallback"]
  Q --> AI
```

## Key V1 Modules

- **Frontend (`frontend/`):** Next.js App Router, TypeScript, Tailwind CSS v4.
  - `lib/auth/auth-context.tsx`: Strict JWT auth context (no demo bypass).
  - `lib/api/client.ts`: Environment-aware API base URL (no localhost fallbacks in production).
  - `lib/api/dashboard.ts`, `lib/api/leads.ts`: Real API calls with no silent mock data fallbacks.
- **Backend (`backend/app/`):** FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic.
  - `core/config.py`: Env-driven settings (`CORS_ORIGINS` without wildcard, `REAL_SEND=false`, AI provider keys).
  - `core/security.py`: HS256 JWT + PBKDF2-HMAC-SHA256 (`600,000` iterations, backward-compatible verifier).
  - `core/database.py`: Fails loudly in `production` if DB unreachable; explicit logged SQLite fallback in `development`.
- **Web Safety (`integrations/web/`):**
  - `security.py`: Blocks private, loopback, link-local, multicast, reserved, unspecified, metadata, and IPv4-mapped IPv6 SSRF targets.
  - `fetcher.py`: Manual redirect handling using `urljoin` + SSRF revalidation on every hop.
- **AI Providers & Orchestration (`integrations/ai/`, `agents/`):**
  - `providers/gemini.py`: Real Gemini REST adapter via `httpx`.
  - `router.py`: Env-based routing with explicit `mock_fallback` labeling.
  - `research/agent.py`, `audit/agent.py`, `qualification/agent.py`, `recommendation/agent.py`: 4 specialized V1 agents with zero outbound-send permissions.
