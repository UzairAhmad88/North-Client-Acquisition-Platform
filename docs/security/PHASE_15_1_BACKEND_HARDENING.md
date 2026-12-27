# Phase 15.1 - Backend security hardening

## Registration control
`REGISTRATION_ENABLED` (optional boolean). Unset: **disabled when `APP_ENV=production`, enabled otherwise**. An explicit true/false
always wins. When disabled, `POST /api/v1/auth/register` returns HTTP 403 `{"error": {"code": "REGISTRATION_DISABLED", ...}}` and creates
nothing; login for existing users is unaffected. Self-registered users always receive the lowest default role (`MEMBER`, zero permissions);
there is no role input. Note that most API routes only require an authenticated user (41 route modules use `get_current_user`, 3 use
`require_permission`), which is why open registration on a public API is unsafe.

## Rate limiting (`app/core/rate_limit.py`)
| Setting | Default | Meaning |
|---|---|---|
| `RATE_LIMIT_ENABLED` | true | master switch (the test suite sets it false except in the rate-limit tests) |
| `LOGIN_RATE_LIMIT_IP_ATTEMPTS` | 30 | all login attempts per client IP per window |
| `LOGIN_RATE_LIMIT_ACCOUNT_FAILURES` | 5 | failed logins per (client IP, email) per window |
| `LOGIN_RATE_LIMIT_WINDOW_SECONDS` | 300 | login window |
| `REGISTER_RATE_LIMIT_ATTEMPTS` | 5 | registration attempts per client IP per window |
| `REGISTER_RATE_LIMIT_WINDOW_SECONDS` | 3600 | registration window |
| `TRUSTED_PROXY_HOPS` | 0 | reverse proxies that append to `X-Forwarded-For` (use 1 behind a single platform proxy) |

Responses: HTTP 429, code `RATE_LIMITED`, `Retry-After` header. Counters are sliding windows that expire on their own - there is no permanent
lockout, a successful login clears the (IP, email) failure counter, and a third party cannot lock a victim out because email alone is never a bucket.
Throttling is decided before credentials are checked, so responses are identical for existing and non-existing emails (tested). Emails are held in memory
only as a truncated SHA-256 digest. Production startup refuses non-positive limits.
Client IP: with `TRUSTED_PROXY_HOPS=0` forwarded headers are ignored; with N hops the N-th address from the right is used and malformed/short headers fall back
to the socket address, so a client cannot pick its own bucket.
**Limitation:** state is per process. Several workers/instances multiply the effective limit and restarts reset it. No external dependency was added;
if more than one instance is deployed, move the counters to Redis (`REDIS_URL` already exists) behind the same small interface.
Registration still reveals duplicate emails ("account already exists") when it is enabled; that is the usual usability trade-off and is why registration is closed in production.

## Role facts (existing model, unchanged)
`OWNER` is the highest role: unrestricted, including ROLE_MANAGE, TENANT_MANAGE, PRICE_CHANGE, CONTRACT_SIGN, UAT_ACCEPT, PROJECT_DELETE, AI_PROMPT_MANAGE,
AI_MODEL_PROMOTE, AI_KILL_SWITCH, AUTOMATION_EXECUTE_SENSITIVE. `ADMIN` is operational administration (leads, research, outreach incl. approve/send, proposals,
contracts approve, projects, QA/release, support, analytics, USER_MANAGE, API_KEY_MANAGE, SECURITY_AUDIT_READ) and a strict subset of OWNER. `require_role(x)` also accepts OWNER.
Facts are pinned in `tests/unit/backend/test_admin_role_model.py`.

## Error handling findings
Handlers return generic bodies with a request id (`INTERNAL_ERROR` for unhandled errors; validation errors return only the first message and do not echo values;
auth failures are generic). Added: production refuses `DEBUG=true`; log output passes through `RedactingFormatter` (masks DB-URL passwords, bearer tokens and
`password=/token=` pairs, including in tracebacks) while keeping exception types and messages for debugging.
Not changed (recommendation): `/docs`, `/redoc`, `/openapi.json` are public in production.
*Update (Phase 15.1B):* `GET /health/deep` was broken (called `run_all_checks` and `.to_dict()`, neither exists) and is now ADMIN-only - see `PHASE_15_1B_AUTHORIZATION_AUDIT.md`.

## `connect_timeout` assessment (no change made; owner decision pending)
Evidence in code (`app/core/database.py`): one connection test at import time with `connect_timeout` 5 s; on failure in production the process raises and exits
(no retry). Engine defaults otherwise: `pool_pre_ping=True`, pool_size 5 / max_overflow 10 / pool_timeout 30 s, no `pool_recycle`. Readiness (`/health/ready`) opens a pooled
connection without its own timeout. Neon scales compute to zero when idle and wakes it on the first connection; that wake-up (typically sub-second to a few seconds, more
under regional latency) must fit inside the connect timeout. This was **not measured** - no production connection was made in this phase.
Recommendation: raise to **10 s** (not 15) and, more importantly, retry the startup check 3 times with short back-off instead of crashing on the first failure; add `pool_recycle=300`.
5 s is workable but leaves little margin on a cold start; a crash loop on a transient blip is the real risk. Also verify, before the first deployment, that psycopg 3 prepared
statements are compatible with the pooled (PgBouncer) endpoint or set `prepare_threshold=None`.
