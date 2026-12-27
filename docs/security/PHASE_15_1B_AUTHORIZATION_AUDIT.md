# Phase 15.1B - Authorization audit, health endpoint and bootstrap

Endpoint-level matrix: [`api_access_matrix.csv`](api_access_matrix.csv) (1,549 rows, regenerate with
`python scripts/generate_api_access_matrix.py`; it reads the live route table, so it cannot drift). Columns: method, path, module,
access, requirement, sensitivity. **`sensitivity` is a proposed classification for owner review; it enforces nothing.**

## 1. Headline finding: authenticated was not the problem, anonymous was
Before this phase the 41 "authenticated-only" modules were the *better* case. Inspecting every route's dependency tree (and
confirming by calling them) showed **1,209 of 1,541 `/api/v1` routes (78%) had no authentication dependency at all**, spread over 70 route
modules (digital twin, finance_os, customer_experience, revenue_growth, supply_chain, support, marketing, kpi, decisions, governance,
security_ops, outreach drafts/DNC, services, ...). That included 604 POST routes and 8 PATCH/PUT/DELETE routes, plus the unauthenticated WebSocket
`/api/v1/ws/realtime`, which trusted `tenant_id` / `user_id` from the query string. Probe result before the fix (parameter-free GET
routes, no token): 446 returned 200, 58 reached their handler and returned 500, 12 returned 422; only the 87 routes that used
`get_current_user` / `require_permission` returned 401. There was no authentication middleware.

Not exploitable today only because no backend is deployed. It would have been fully exposed by Phase 15.2.

### Fix (deny by default)
`require_authenticated_by_default` (`app/api/deps.py`) is attached to the whole v1 router in `app/main.py`; it applies to HTTP and WebSocket
routes. A bearer token that is missing, malformed, wrongly-schemed, expired, signed wrongly, or for a user that does not exist gives **401**.
Only `PUBLIC_API_ROUTES` (pinned exactly by a test) are reachable anonymously:

| Route | Why anonymous |
|---|---|
| `POST /auth/login` | pre-authentication (rate limited) |
| `POST /auth/register` | pre-authentication (disabled in production unless `REGISTRATION_ENABLED=true`; rate limited) |
| `POST /auth/logout` | no-op, no data |
| `POST /webhooks/{provider}` | provider callbacks use a payload signature (see below) |

A new router is therefore private by default. Tests iterate **every** v1 route in the live table and require 401 anonymously.

## 2. Other fixes (each has tests in `tests/unit/backend/test_api_default_deny_auth.py`)
| Fix | Basis in the existing role model |
|---|---|
| `/administration/*` (26 routes: config, policies, feature flags, environment promotion, kill switches, maintenance, drift) now `require_role("ADMIN")` | `require_role` already exists; OWNER always passes; ADMIN is the "operational administration" role. MEMBER, VIEWER, SALES get 403. |
| `POST /contracts/{id}/approve` requires `contract.approve` | The permission exists; OWNER passes, MEMBER/VIEWER get 403. |
| Webhook endpoint fails closed in production | Previously the signature was only checked *if the caller sent one* and the secret was the literal `webhook_secret_key`, so anonymous callers could inject inbound messages. Production now needs `WEBHOOK_SIGNING_SECRET` **and** a valid `X-Signature`; otherwise 401. Non-production behaviour unchanged. |
| `GET /health/deep` is ADMIN-only and works | see section 4 |

Already correct and unchanged: `/security/users*` (`user.read` / `user.manage`), `/security/api-keys*` (`api_key.manage`),
`/security/events|metrics` (`security.audit_read`).

## 3. Access matrix summary (after the fixes)
| Access | Routes |
|---|---:|
| anonymous, allowlisted | 4 |
| anonymous, infrastructure (`/health`, `/health/live`, `/health/ready`, `/docs`, `/redoc`, `/openapi.json`, `/docs/oauth2-redirect`) | 7 |
| role (`ADMIN`) | 27 (26 administration + `/health/deep`) |
| permission | 10 (3 api-keys, 2 audit, 4 users, 1 contract approve) |
| authenticated only (any active user, **no role check**) | 1,501 |

Proposed sensitivity of the 1,501 authenticated-only routes (heuristic by module): member-level 934, admin-class 409, financial 123,
outreach/communication 33, role-management 2.

### Operations by category (see CSV for every route)
- **Administrative endpoints:** `/administration/*` (role-gated now); `/disaster-recovery/*`, `/reliability/*`, `/operations/*`, `/orchestration/*`, `/governance/*`,
  `/grc/*`, `/data/*` (retention, legal holds), cyber/infra OS modules - **authenticated only**.
- **Tenant management:** no tenant-management routes exist; `TENANT_MANAGE` is defined but unused.
- **Role management:** `GET /security/roles`, `GET /security/permissions` are authenticated-only (read-only listings of the static role matrix; low risk). There is **no** route
  that assigns roles, so ROLE_MANAGE is currently unused.
- **API-key management:** permission-gated (`api_key.manage`).
- **Financial / sensitive:** `/payments/charge`, `/payments/refund`, `/billing/*`, `/invoices/*` (approve, issue), `/finance/*`, `/contracts/*` (non-approve/sign), `/proposals/*`,
  `/estimates/*` - **authenticated only**.
- **Ordinary member endpoints:** leads, businesses, research, audits, scoring, qualification, requirements, solutions, projects, search, documents, files, dashboard, assistant.

## 4. `/health/deep`
Defects: `main.py` called `DeepHealthEngine().run_all_checks()` (the method is `evaluate_deep_health`) and `.to_dict()` (the result is a Pydantic model; use
`model_dump`), and built the engine without a DB session, so the database probe could only ever report DEGRADED. It always returned 500. A fourth defect only shows when
the database is down: `evaluate_deep_health` referenced the non-existent `ServiceHealthStatus.CRITICAL`, so the endpoint would have crashed exactly during an outage; it now
reports `UNAVAILABLE` (the worst existing status).
Intended contract (from `docs/operations/reliability.md`, "Deep **Administrative** Health ... without exposing sensitive credentials"): an administrative,
non-intrusive probe of 8 subsystems with latency. Fix: `GET /health/deep` requires ADMIN/OWNER, passes the request DB session, returns
`{"data": <DeepHealthResult>}`; anonymous callers get a bare 401 with no infrastructure detail. The database probe no longer echoes driver exception text
(it can contain hosts or DSN fragments): message `Database probe failed.` plus `details.error_type`. `/health`, `/health/live`, `/health/ready` stay public and minimal.

Caveat for the owner: only the database probe is real. Redis, queues, object storage, workflow engine and search report hard-coded "healthy"; AI and payment
report circuit-breaker state of a mock provider. Do not use `/health/deep` as evidence of production health until real probes exist.
Also found, **not fixed**: `GET /api/v1/reliability/health` calls `ReliabilityPlatformService.run_deep_health()`, which does not exist (the method is `get_deep_health`),
and its response schema does not match the result; the rest of that router was not audited.

## 5. Ambiguous business permissions - owner review required (not implemented)
1. **Payments** `charge` / `refund`: no `payment.*` permission exists. Proposal: new permissions, OWNER only.
2. **Invoices** approve / issue, **billing** profiles/taxes/currencies, **finance** ledger journal: no invoice/finance permission exists.
3. **Contracts** `accept` is a client action (CLIENT roles?) and create / generate / baseline / read have no mapping decision; `contract.create` / `contract.read` exist.
   **`POST /contracts/{id}/sign` was deliberately NOT gated:** `contract.sign` is CRITICAL, the engine demands MFA + step-up for CRITICAL permissions, and MFA/step-up are not
   implemented, so the gate would make signing impossible for everyone, OWNER included (found by a test). Today it is authenticated-only (with the OWNER-only release condition below).
   Decide: build MFA/step-up first, or accept an interim OWNER-role gate.
4. **Workflow modules with a permission family already defined** (lead.*, business.*, research.*, audit.*, scoring.*, qualification.*, outreach.* incl. `outreach.send`, requirements.*,
   solution.*, proposal.* incl. `proposal.send`, estimate.*, project.*, change.*, qa.*, support.*): the mapping is straightforward but touches ~130 routes and needs a per-route
   read/write/approve decision. Recommended as Phase 15.1C.
5. **Admin-class OS modules** (disaster-recovery, reliability, operations, data retention/legal holds, governance, grc, security_ops, cyber/infra): ADMIN, or a new `system.admin`
   permission? Per-module decision.
6. **Public service catalog** (`/services`): now requires login. If a public marketing catalog is wanted, add `GET /api/v1/services` to `PUBLIC_API_ROUTES` deliberately.
7. **WebSocket** `/ws/realtime` now needs an `Authorization: Bearer` header, which browsers cannot send. It still trusts `tenant_id` / `user_id` query parameters *after* login
   (any logged-in user can claim another user's id). A ticket-based handshake that derives identity from the token is needed before any frontend uses it.
8. **MEMBER** has zero permissions by design. Sensible, but 1,501 routes check only "logged in".

### Release condition
While `REGISTRATION_ENABLED=false` and the only account is the bootstrap OWNER, "authenticated" effectively means "the owner", so the 1,501 authenticated-only routes are not a
V1 exposure. **Do not create any non-OWNER user (invitation, registration, import) until items 1-5 are decided and enforced.**

## 6. Not changed
`connect_timeout` stays at 5 s; no startup retry, no pool recycling. No production or Neon access was made.
