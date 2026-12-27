# Design: `scripts/bootstrap_admin.py` (NOT IMPLEMENTED - awaiting owner review)

Status: **IMPLEMENTED in Phase 15.1B** as `scripts/bootstrap_admin.py` with the owner-approved decisions (role OWNER, password >= 16
characters, no breached-password check, no catalog seeding, Neon direct endpoint, owner runs it). Where this design said 12 characters
and `--role`, the implementation uses 16 and a fixed OWNER role. Operating instructions: `BOOTSTRAP_ADMIN_RUNBOOK.md`. Original design follows.

## Purpose
Create the single first administrator account of a freshly migrated database, without ever sending a password
through chat, files, shell history or logs, and without opening public registration.

## Facts this design is built on (verified in code)
- `users` table (`app/models/user.py`): `email` unique + indexed, `password_hash`, `full_name`, `is_active` (default true),
  `is_verified` (default false), `role` (string, default `MEMBER`), `last_login_at`.
- Hashing: `app.core.security.hash_password` (PBKDF2-HMAC-SHA256, 600,000 iterations, random 16-byte salt) and
  `verify_password`; emails are normalized by `normalize_email` (strip + lower).
- Roles (`app/security/roles.py`): `OWNER` = unrestricted (includes ROLE_MANAGE, TENANT_MANAGE, PRICE_CHANGE, CONTRACT_SIGN,
  AI_KILL_SWITCH, AI_MODEL_PROMOTE ...). `ADMIN` = operational administration and a strict subset of OWNER (it has USER_MANAGE but
  not ROLE_MANAGE/TENANT_MANAGE). `MEMBER` (the registration default) is not a defined role and carries zero permissions.
- Authorization reads the `user_roles` table first and falls back to `users.role` (`get_security_context`), so a `users.role`
  value alone is sufficient. A default tenant is created lazily on the first authenticated request.
- Existing helpers: `UserRepository.create(...)` (commits internally), `app.core.database.SessionLocal`. `scripts/seed.py` refuses to
  run in production, so it cannot be reused.

## Interface
```
python scripts/bootstrap_admin.py --email owner@example.com --full-name "First Owner" [--role OWNER] [--dry-run]
```
- `--email` required. `--full-name` required (min 2 chars, as in `RegisterRequest`). `--role` default per decision 1 below; only
  `OWNER` or `ADMIN` are accepted. `--dry-run` runs every check and a rolled-back insert, writes nothing.
- The password is NEVER an argument or environment variable. It is read with `getpass.getpass()` twice (entry + confirmation),
  minimum 12 characters (stricter than the API's 8), rejected if equal to the email local part, and never echoed.
- The database is chosen only by the operator's own environment (`DATABASE_URL`, direct - non-pooled - Neon endpoint recommended).
  The script prints only the database host name and database name (never user, password or full URL) and requires typing the
  database name to confirm before writing.

## Algorithm (single transaction)
1. Parse and validate arguments; `normalize_email`; validate email format and role allow-list.
2. Refuse unless stdin is an interactive terminal (no piping a password in).
3. Load settings; connect with a short timeout; show host/dbname; require typed confirmation (skipped only under `--dry-run`).
4. `BEGIN`; take a table lock that blocks concurrent inserts (`LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE` on PostgreSQL).
5. `SELECT count(*) FROM users`; if greater than zero -> exit code 2 "refusing: users already exist" (nothing written).
6. Hash with `hash_password`; insert one row (`role` as chosen, `is_active=true`, `is_verified=true` - the operator verified themselves).
7. Re-read the row; `verify_password(entered, stored_hash)` must be true, else rollback and exit 3.
8. `COMMIT` (or `ROLLBACK` under `--dry-run`). Any exception -> `ROLLBACK`, generic message, exit 1; the exception text is passed through
   `app.core.logging.redact` before printing, and the traceback is suppressed unless `--debug` is given.
9. Success output: user id, normalized email, role, and "Created. Registration remains controlled by REGISTRATION_ENABLED." No hash, no password.

Exit codes: 0 created; 1 unexpected failure (rolled back); 2 users already exist; 3 verification failed (rolled back);
4 invalid input or non-interactive terminal; 5 confirmation mismatch.

## Guarantees and non-goals
- No path can set a privileged role through public registration (`RegisterRequest` has no role field; tests prove extra fields are ignored).
- Idempotent safety: running twice is harmless (second run exits 2). Concurrent runs are serialized by the lock in step 4.
- The password never touches disk, logs, process arguments or the shell history; the hash is the only credential persisted.
- Not covered: password rotation, adding further users (use an authenticated admin API once available), MFA, recovery. A forgotten password
  requires a separate, reviewed `reset_password` tool (out of scope).

## Test plan (to be written with the implementation, isolated SQLite and a disposable PostgreSQL in CI)
Refuses when any user exists; refuses non-interactive stdin; mismatched confirmation; short/weak password; unknown role; duplicate/normalized email;
rollback on injected failure (zero rows); `--dry-run` leaves zero rows; output never contains the password or hash (captured stdout/stderr/log);
created user can log in through the API and holds the expected permission set; 2 concurrent runs create exactly one user.
Building-block tests that already exist: `tests/unit/backend/test_admin_role_model.py` (hash format, email uniqueness + rollback, OWNER login and permissions,
registration cannot yield privileged roles).

## Decisions required from the owner
1. Role for the first account: **OWNER (recommended)** - only OWNER can manage roles and tenants; ADMIN cannot grant roles, so an ADMIN-only first account could not
   delegate or fix roles later. Alternative: ADMIN (least privilege) plus a later controlled promotion path.
2. Minimum password length (proposed 12) and whether to add a breached-password check (would add a dependency).
3. Whether the first run should also seed the service catalog (existing `seed_catalog` helper) or keep that a separate step.
4. Confirm the operator runs it on their own machine against the direct Neon endpoint, and that no automation or CI runs it.
