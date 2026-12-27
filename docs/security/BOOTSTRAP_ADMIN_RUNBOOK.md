# Runbook: create the first OWNER account (`scripts/bootstrap_admin.py`)

Status: implemented and tested against disposable SQLite databases only (`tests/unit/backend/test_bootstrap_admin.py`).
It has **never** been run against Neon or any production database. The owner runs it personally; no coding agent,
CI job or automation may run it, and no credential is ever shared in chat.

Approved decisions (owner): role **OWNER**; password **>= 16 characters**; no breached-password dependency; **no** service
catalog seeding; Neon **direct** (non-pooled) endpoint; owner executes it.

## What it does
1. Refuses unless stdin and stdout are interactive terminals (no pipes, no automation).
2. Reads the password twice with hidden `getpass` input. There is no password argument and no environment variable.
   Rejected: shorter than 16 characters, mismatch, containing the email name part, or trivially repetitive.
3. Connects through the application's own engine (`DATABASE_URL`) and **refuses anything that is not PostgreSQL**.
4. Prints only the host and database name, then (unless `--dry-run`) asks you to type the database name to confirm.
5. In ONE transaction: `LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE` (serialises concurrent runs) -> refuse if any user exists ->
   insert one `OWNER` user using the application's `User` model and `hash_password` (PBKDF2-HMAC-SHA256, 600,000 iterations) ->
   read the row back and `verify_password` -> commit. Any failure rolls back; `--dry-run` always rolls back.
6. Prints the new user id, email and role. It never prints the password, the hash or the database URL.

Exit codes: `0` ok, `1` unexpected failure or database unreachable / not migrated (rolled back), `2` users already exist,
`3` stored hash failed verification (rolled back), `4` invalid input / non-interactive terminal / not PostgreSQL, `5` confirmation mismatch.

## Validation limits (read before trusting the concurrency guarantee)
- No production account was created and no production or Neon database was touched while building or testing this script.
- Tests ran on disposable SQLite files. The 5-thread concurrency test uses SQLite's write lock (`BEGIN IMMEDIATE`); **it does not prove
  PostgreSQL behaviour.** For PostgreSQL only the exact statement (`LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE`) is verified, against a
  recording session. A real PostgreSQL-backed concurrency integration test is **not implemented** and remains an open validation gap.
  (The practical risk is low: it is a one-time, single-operator run, and a second run is also refused by the "users already exist" check.)

## Before you run it
- The database must already be migrated (`users` table exists, Alembic revision 071). The script does not migrate.
- Get the **direct** (non-pooled) connection string from the Neon console: the host must **not** contain `-pooler`. Do not paste the string anywhere except the masked prompt below.
- Work from a clean checkout of `main` that contains this script, in an **interactive** PowerShell 7 window you opened yourself
  (not through Claude, whose shell is not a terminal and would be refused).
- `APP_ENV=production` is **not** needed (it would demand unrelated production secrets). Leave `APP_ENV` unset.
- Known side effect: if the database cannot be reached, the application module falls back to an empty local `uzaii.db` in the current
  folder before the script refuses (exit 1). It is git-ignored and harmless; delete it.

## Steps (PowerShell 7)
```powershell
cd "D:\Agents Doc Dov\Agen Dev\uzaii-develop-by-norths"
.\.venv\Scripts\Activate.ps1
$env:DATABASE_URL = Read-Host "Neon DIRECT connection string" -MaskInput   # session-only, not stored in history
python scripts/bootstrap_admin.py --email YOUR_REAL_EMAIL --full-name "Your Name" --dry-run
```
Check the printed `host=` is the Neon direct host (no `-pooler`) and `database=` is the intended database, and that it says
`Dry run OK`. Then run it for real (same command without `--dry-run`), type the database name when asked, and finally:
```powershell
Remove-Item Env:DATABASE_URL
```

## After it succeeds
- Keep `REGISTRATION_ENABLED=false` set explicitly on the backend host (production already defaults to off).
- The password exists only in your password manager. If it is lost there is currently **no recovery tool** (a reviewed
  `reset_password` script is out of scope); do not build recovery until the owner approves a design.
- Do not create any non-OWNER user until the permission gaps listed in `PHASE_15_1B_AUTHORIZATION_AUDIT.md` are closed.
- Record the user id in your own notes; do not paste it, the email or any log into chat if it contains secrets.
