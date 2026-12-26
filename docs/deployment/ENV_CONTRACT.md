# Production Environment-Variable Contract (Render backend + Vercel frontend)

Documentation only. Nothing here changes live infrastructure; values are set by the operator in each host's dashboard. Never commit real values.

## Backend (Render, Docker: `backend/Dockerfile`)

Start command is baked into the image: `uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}`. Health check path: `/health/live` (readiness: `/health/ready`).

| Variable | Required | Contract |
|---|---|---|
| `APP_ENV` | yes | `production`. Enables fail-fast validation in `Settings.validate_production_safety()`. |
| `SECRET_KEY` | yes | >= 32 chars, not a default/placeholder. Startup is refused otherwise. |
| `DATABASE_URL` | yes | Managed PostgreSQL (Neon). Prefer the pooled URL for the app, direct URL for migrations. `sqlite*` or empty is refused at startup. |
| `CORS_ORIGINS` | yes | Comma-separated or JSON list of exact frontend origins (e.g. the Vercel domain). `*` is refused (credentials are enabled). |
| `REAL_SEND` | yes | `false` until a real provider is implemented and allow-listed. Fail-closed: only an explicit true value is honoured, and even then no provider is used unless it is in `SUPPORTED_REAL_EMAIL_PROVIDERS` (currently empty). |
| `REDIS_URL` | if workers used | Redis connection string. |
| `AI_*`, `GEMINI_API_KEY`, `MISTRAL_API_KEY`, `HF_TOKEN`, `SEARCH_*` | optional | Provider keys; secrets, set only in the dashboard. |
| `OUTREACH_ENABLED`, `MESSAGING_ENABLED`, `DISCOVERY_ENABLED`, `WORKERS_ENABLED` | optional | Feature flags. Keep `MESSAGING_ENABLED=false`. |
| `PORT` | provided by Render | Do not hard-code. |

Production database behaviour: `backend/app/core/database.py` raises `RuntimeError` ("Refusing SQLite fallback") if the primary DB is unreachable when `APP_ENV=production`. The silent SQLite fallback only exists for non-production environments. Both guards are covered by `tests/unit/backend/test_v1_readiness.py`.

## Frontend (Vercel, Next.js, root `vercel.json`)

| Variable | Required | Contract |
|---|---|---|
| `NEXT_PUBLIC_API_URL` | yes | Public backend base including `/api/v1`, e.g. `https://<render-service>/api/v1`. Resolved by `frontend/lib/api/client.ts` (`getApiBaseUrl()`); a trailing slash is stripped. If unset on a deployed origin the client never falls back to localhost. |
| `NEXT_PUBLIC_APP_NAME` | optional | Display name. |

All 14 frontend API modules now resolve their base URL and bearer token through `client.ts` (`getApiBaseUrl`, `authFetch`).

## `backend/vercel.json`

Declares an `@vercel/python` build of `app/main.py`. It is not used by the current topology (Vercel serves only the Next.js frontend per root `vercel.json`; the backend ships as a Docker image on Render), and the FastAPI app is not structured as a Vercel serverless entry. It is therefore effectively obsolete, but it is harmless and not referenced by CI or Docker, so it was **not deleted**. Removal is recommended as a separate, explicitly approved change.
