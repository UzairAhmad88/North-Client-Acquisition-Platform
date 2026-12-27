"""Production error handling (Phase 15.1): no stack traces/secrets to clients, redacted server logs."""
import logging

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.logging import RedactingFormatter, redact
from app.main import app

SECRET_URL = "postgresql+psycopg://app_user:SuperSecretPw123@db.example.internal:5432/north"
PROBE_PATHS = ["/__probe_boom", "/__probe_http"]


@pytest.fixture
def probe_client():
    async def boom():
        raise RuntimeError(f"could not connect using {SECRET_URL} (token=abcd1234efgh)")

    async def http_err():
        raise HTTPException(status_code=409, detail="conflict happened")

    app.add_api_route("/__probe_boom", boom, methods=["GET"])
    app.add_api_route("/__probe_http", http_err, methods=["GET"])
    yield TestClient(app, raise_server_exceptions=False)
    app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", None) not in PROBE_PATHS]


def test_unhandled_error_returns_controlled_500_without_internals(probe_client, caplog):
    with caplog.at_level(logging.ERROR):
        r = probe_client.get("/__probe_boom")
    assert r.status_code == 500
    body = r.json()
    assert body["error"]["code"] == "INTERNAL_ERROR"
    assert body["error"]["message"] == "An unexpected error occurred"
    assert body["error"]["request_id"]
    text = r.text
    for leaked in ("SuperSecretPw123", "app_user", "postgresql", "Traceback", "RuntimeError", "abcd1234efgh", ".py"):
        assert leaked not in text
    # diagnostics stay available server-side
    assert any("Unhandled exception" in rec.getMessage() for rec in caplog.records)
    assert any(rec.exc_info for rec in caplog.records)


def test_http_exception_is_mapped_without_stack(probe_client):
    r = probe_client.get("/__probe_http")
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONFLICT"
    assert "Traceback" not in r.text


def test_validation_error_does_not_echo_submitted_secrets():
    c = TestClient(app, raise_server_exceptions=False)
    r = c.post("/api/v1/auth/login", json={"email": "not-an-email", "password": "NeverEchoMe-42"})
    assert r.status_code == 422
    assert "NeverEchoMe-42" not in r.text and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_unauthenticated_access_is_a_clean_401():
    c = TestClient(app, raise_server_exceptions=False)
    r = c.get("/api/v1/auth/me")
    assert r.status_code == 401 and r.json()["error"]["code"] == "AUTH_REQUIRED"
    r2 = c.get("/api/v1/auth/me", headers={"Authorization": "Bearer not.a.jwt"})
    assert r2.status_code == 401 and "not.a.jwt" not in r2.text


# ---------- log redaction ----------
def test_redact_masks_credentials():
    out = redact(f"fail {SECRET_URL} Authorization: Bearer abcdefghijklmnop password=hunter2hunter2")
    assert "SuperSecretPw123" not in out and "abcdefghijklmnop" not in out and "hunter2hunter2" not in out
    assert "app_user:***@db.example.internal" in out and "Bearer ***" in out


def test_redacting_formatter_also_masks_tracebacks():
    try:
        raise RuntimeError(f"cannot reach {SECRET_URL}")
    except RuntimeError:
        import sys
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "Unhandled exception", None, sys.exc_info())
    formatted = RedactingFormatter("%(levelname)s %(message)s").format(record)
    assert "SuperSecretPw123" not in formatted
    assert "RuntimeError" in formatted and "cannot reach" in formatted       # still useful for debugging


# ---------- production startup guards ----------
SAFE = dict(app_env="production", secret_key="a" * 40, cors_origins=["https://app.example.com"],
            database_url="postgresql+psycopg://u:p@db.example.com:5432/n")


def test_debug_mode_is_refused_in_production():
    with pytest.raises(RuntimeError, match="DEBUG"):
        Settings(_env_file=None, debug=True, **SAFE).validate_production_safety()
    Settings(_env_file=None, debug=False, **SAFE).validate_production_safety()
    Settings(_env_file=None, debug=True, **{**SAFE, "app_env": "development"}).validate_production_safety()


@pytest.mark.parametrize("field", ["login_rate_limit_ip_attempts", "login_rate_limit_account_failures",
                                   "login_rate_limit_window_seconds", "register_rate_limit_attempts",
                                   "register_rate_limit_window_seconds"])
def test_nonpositive_rate_limit_settings_are_refused_in_production(field):
    with pytest.raises(RuntimeError, match=field.upper()):
        Settings(_env_file=None, **SAFE, **{field: 0}).validate_production_safety()


def test_negative_trusted_proxy_hops_refused_in_production():
    with pytest.raises(RuntimeError, match="TRUSTED_PROXY_HOPS"):
        Settings(_env_file=None, trusted_proxy_hops=-1, **SAFE).validate_production_safety()
