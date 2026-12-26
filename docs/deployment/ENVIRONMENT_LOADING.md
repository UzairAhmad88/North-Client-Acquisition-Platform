# Environment loading and import rules

## Canonical Python import root
Backend code is imported as `app.*`. `backend/` is the import root:
- Docker: `WORKDIR /app/backend`, `PYTHONPATH=/app/backend:/app`, `uvicorn app.main:app`.
- Tests: `tests/conftest.py` puts `backend/` and the repo root on `sys.path`.
- Sibling top-level packages (`agents`, `workers`, `integrations`) are imported by name from the repo root.

`backend.app.*` must not be used. `backend/` has no `__init__.py`, so `backend.app.x` and `app.x` are two different module objects for the same file; this double-executed model modules and registered SQLAlchemy tables/indexes twice. `tests/unit/backend/test_import_normalization.py` enforces this.

## Settings file resolution (`backend/app/core/config.py`)
1. Real environment variables always win.
2. Dotfile: `UZAII_ENV_FILE` if set, otherwise `backend/.env` (anchored to the source file, **not** the working directory, so behaviour does not depend on where the process starts). A missing file is ignored.
3. Field defaults.

`backend/.env` is gitignored and may hold real credentials. It is for local development only; production hosts use their dashboard variables (see `ENV_CONTRACT.md`).

## Tests (`tests/conftest.py`)
Runs before any app import and:
- sets `UZAII_ENV_FILE` to a non-existent path, so no dotfile (and no production credential) is ever read;
- forces `APP_ENV=testing` if unset/production, a test-only `SECRET_KEY`, and `REAL_SEND=false`;
- keeps `DATABASE_URL` only if it is SQLite or a loopback host (CI's disposable Postgres); anything else is replaced by a throw-away SQLite file in the OS temp dir.
Neither URLs nor secrets are printed. On a non-production SQLite engine `app.core.database` creates the ORM tables; in production SQLite is rejected by `validate_production_safety()` and an unreachable database raises instead of falling back.

To run against a specific dotfile locally: `UZAII_ENV_FILE=path/to/file pytest ...`.
