"""Controlled test environment (see docs/deployment/ENVIRONMENT_LOADING.md).

Runs before any test module is imported, so ``app.core.config.Settings`` is built
from this controlled environment and never from a developer's ``backend/.env``
(which may contain production credentials).

Rules enforced here:
  * ``backend/`` and the repo root are on ``sys.path`` -- canonical imports are ``app.*``.
  * dotfile loading is disabled (``UZAII_ENV_FILE`` points at a missing path).
  * ``APP_ENV`` is a non-production value and ``SECRET_KEY`` is a test-only key.
  * ``DATABASE_URL`` is a throw-away SQLite file unless the caller supplied a
    loopback/SQLite URL (e.g. CI's disposable Postgres). Any other host is replaced.
Secrets and URLs are never printed.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (_REPO_ROOT / "backend", _REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

os.environ["UZAII_ENV_FILE"] = str(Path(tempfile.gettempdir()) / "uzaii-tests-no-such.env")

if os.environ.get("APP_ENV", "").lower() in ("", "production", "prod"):
    os.environ["APP_ENV"] = "testing"

if len(os.environ.get("SECRET_KEY", "")) < 32:
    os.environ["SECRET_KEY"] = "pytest-only-secret-key-not-for-production-0000"

os.environ["REAL_SEND"] = "false"

# Auth rate limiting is exercised explicitly (and only) by tests that enable it; the rest of the
# suite logs in / registers many times from the same test-client address.
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")


def _is_safe_test_db(url: str) -> bool:
    if not url:
        return False
    if url.lower().startswith("sqlite"):
        return True
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


if not _is_safe_test_db(os.environ.get("DATABASE_URL", "")):
    _db_dir = Path(tempfile.mkdtemp(prefix="uzaii-pytest-"))
    os.environ["DATABASE_URL"] = f"sqlite:///{(_db_dir / 'test.db').as_posix()}"


# CI only: send tests' own SQLite engines to a disposable PostgreSQL (see pg_redirect.py).
if os.environ.get("UZAII_PG_REDIRECT_URL"):
    if not _is_safe_test_db(os.environ["UZAII_PG_REDIRECT_URL"]):
        raise RuntimeError("UZAII_PG_REDIRECT_URL must point at a loopback database")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import pg_redirect  # noqa: F401


# --- Default-deny API authentication (Phase 15.1B) --------------------------------------------------
# Every /api/v1 route now requires a bearer token (``require_authenticated_by_default``). The bulk of the
# suite tests business logic of those routes, not authentication, so the gate is switched off for it.
# A test module opts back in to the REAL gate by defining ``REAL_AUTH_GATE = True`` at module level
# (see tests/unit/backend/test_api_default_deny_auth.py, which also walks every route anonymously).
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _default_auth_gate_bypass(request):
    if getattr(request.module, "REAL_AUTH_GATE", False):
        yield
        return
    from app.api.deps import require_authenticated_by_default
    from app.main import app

    app.dependency_overrides[require_authenticated_by_default] = lambda: None
    try:
        yield
    finally:
        app.dependency_overrides.pop(require_authenticated_by_default, None)
