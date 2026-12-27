"""Deny-by-default authentication for API v1, role gates added in Phase 15.1B, and the /health/deep contract.

Background (found by the Phase 15.1B route audit): ~79% of API routes had no authentication dependency at all,
so any anonymous caller could read and write them. ``require_authenticated_by_default`` is now attached to the
whole v1 router; only the routes in ``PUBLIC_API_ROUTES`` are reachable without a bearer token.
"""
import uuid
from datetime import timedelta

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api.deps import PUBLIC_API_ROUTES
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.user import User

REAL_AUTH_GATE = True  # opt out of the suite-wide bypass in tests/conftest.py

PREFIX = settings.api_v1_prefix
client = TestClient(app, raise_server_exceptions=False)


# ------------------------------------------------------------------ helpers
@pytest.fixture(autouse=True)
def _clean_dependency_overrides():
    """Other modules leave dependency overrides (e.g. get_db) on the shared app; this module needs the real ones."""
    saved = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    try:
        yield
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)


def _iter_routes(routes, prefix=""):
    for r in routes:
        if type(r).__name__ == "_IncludedRouter":
            yield from _iter_routes(r.original_router.routes, prefix + (getattr(r.include_context, "prefix", "") or ""))
        elif isinstance(r, APIRoute):
            yield prefix + r.path, sorted(r.methods - {"HEAD", "OPTIONS"})


def _v1_routes():
    return [(p, m) for p, ms in _iter_routes(app.routes) if p.startswith(PREFIX + "/") for m in ms]


def _fill(path: str) -> str:
    out = path
    while "{" in out:
        s, e = out.index("{"), out.index("}")
        out = out[:s] + str(uuid.uuid4()) + out[e + 1:]
    return out


def _make_user(role: str, active: bool = True) -> tuple[User, str]:
    db = SessionLocal()
    try:
        user = User(
            email=f"deny-{uuid.uuid4().hex[:10]}@example.com",
            password_hash=hash_password("not-used-in-these-tests-1234"),
            full_name="Deny Test",
            role=role,
            is_active=active,
            is_verified=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user, create_access_token({"sub": str(user.id), "role": role})
    finally:
        db.close()


def _delete_user(user_id) -> None:
    db = SessionLocal()
    try:
        db.query(User).filter(User.id == user_id).delete()
        db.commit()
    finally:
        db.close()


@pytest.fixture
def make_user():
    created = []

    def _factory(role: str, active: bool = True):
        user, token = _make_user(role, active)
        created.append(user.id)
        return user, {"Authorization": f"Bearer {token}"}

    yield _factory
    for uid in created:
        _delete_user(uid)


# ------------------------------------------------------------------ the allowlist
def test_public_allowlist_is_exactly_the_reviewed_set():
    assert PUBLIC_API_ROUTES == {
        ("POST", f"{PREFIX}/auth/login"),
        ("POST", f"{PREFIX}/auth/register"),
        ("POST", f"{PREFIX}/auth/logout"),
        ("POST", f"{PREFIX}/webhooks/{{provider}}"),
    }


def test_every_allowlisted_route_really_exists():
    existing = {(m, p) for p, m in _v1_routes()}
    assert PUBLIC_API_ROUTES <= existing


def test_every_v1_route_rejects_anonymous_requests():
    routes = [(p, m) for p, m in _v1_routes() if (m, p) not in PUBLIC_API_ROUTES]
    assert len(routes) > 1000  # guards against the walker silently finding nothing
    leaks = []
    for path, method in routes:
        resp = client.request(method, _fill(path), json={} if method in ("POST", "PUT", "PATCH", "DELETE") else None)
        if resp.status_code != 401:
            leaks.append((method, path, resp.status_code))
    assert not leaks, f"{len(leaks)} routes reachable anonymously, e.g. {leaks[:5]}"


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": ""},
    {"Authorization": "Bearer"},
    {"Authorization": "Bearer "},
    {"Authorization": "Basic dXNlcjpwYXNz"},
    {"Authorization": "Bearer not.a.jwt"},
    {"Authorization": "Token abc"},
])
def test_malformed_credentials_are_rejected_on_a_formerly_open_route(headers):
    r = client.get(f"{PREFIX}/kpis", headers=headers)
    assert r.status_code == 401


def test_expired_token_is_rejected():
    token = create_access_token({"sub": str(uuid.uuid4()), "role": "OWNER"}, expires_delta=timedelta(seconds=-5))
    assert client.get(f"{PREFIX}/kpis", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_token_for_a_nonexistent_user_is_rejected():
    token = create_access_token({"sub": str(uuid.uuid4()), "role": "OWNER"})
    assert client.get(f"{PREFIX}/kpis", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_valid_token_reaches_a_formerly_open_route(make_user):
    _, headers = make_user("MEMBER")
    r = client.get(f"{PREFIX}/kpis", headers=headers)
    assert r.status_code not in (401, 403)


def test_responses_for_anonymous_callers_do_not_leak_details():
    r = client.get(f"{PREFIX}/executive/overview")
    assert r.status_code == 401
    assert "data" not in r.json() or r.json().get("data") in (None, {})


# ------------------------------------------------------------------ public routes stay public
def test_login_is_reachable_without_a_token():
    r = client.post(f"{PREFIX}/auth/login", json={"email": "nobody@example.com", "password": "wrong-password-123"})
    assert r.status_code == 401
    assert "Invalid email or password" in r.text  # the credential check ran, not the token gate


def test_register_is_reachable_without_a_token_but_still_policy_controlled():
    r = client.post(f"{PREFIX}/auth/register", json={})
    assert r.status_code == 422  # validation, i.e. past the token gate


def test_logout_is_reachable_without_a_token():
    assert client.post(f"{PREFIX}/auth/logout").status_code == 200


def test_webhook_route_is_not_blocked_by_the_token_gate():
    r = client.post(f"{PREFIX}/webhooks/mock", json={})
    assert r.status_code == 422  # body validation, not 401


# ------------------------------------------------------------------ websocket
def test_websocket_requires_authentication():
    url = f"{PREFIX}/ws/realtime?tenant_id={uuid.uuid4()}&user_id={uuid.uuid4()}&client_id=x"
    with pytest.raises(Exception):
        with client.websocket_connect(url):
            pass


# ------------------------------------------------------------------ role gates added in 15.1B
@pytest.mark.parametrize("path", ["/administration/overview", "/administration/feature-flags", "/administration/system-controls"])
def test_administration_requires_admin_role(make_user, path):
    _, member = make_user("MEMBER")
    _, viewer = make_user("VIEWER")
    _, sales = make_user("SALES")
    assert client.get(f"{PREFIX}{path}").status_code == 401
    for headers in (member, viewer, sales):
        assert client.get(f"{PREFIX}{path}", headers=headers).status_code == 403


def test_administration_allows_admin_and_owner(make_user):
    _, admin = make_user("ADMIN")
    _, owner = make_user("OWNER")
    for headers in (admin, owner):
        r = client.get(f"{PREFIX}/administration/overview", headers=headers)
        assert r.status_code not in (401, 403), r.text


def test_administration_writes_are_also_gated(make_user):
    _, member = make_user("MEMBER")
    r = client.post(f"{PREFIX}/administration/system-controls/{uuid.uuid4()}/activate", headers=member, json={})
    assert r.status_code == 403


def test_contract_approve_requires_permission(make_user):
    url = f"{PREFIX}/contracts/{uuid.uuid4()}/approve"
    _, member = make_user("MEMBER")
    _, viewer = make_user("VIEWER")
    _, owner = make_user("OWNER")
    assert client.post(url).status_code == 401
    assert client.post(url, headers=member).status_code == 403
    assert client.post(url, headers=viewer).status_code == 403
    assert client.post(url, headers=owner).status_code not in (401, 403)  # 404: no such contract


def test_contract_sign_is_authenticated_only_pending_owner_decision(make_user):
    """contract.sign is CRITICAL (needs MFA + step-up, which do not exist yet), so it is deliberately NOT permission-gated."""
    url = f"{PREFIX}/contracts/{uuid.uuid4()}/sign"
    _, owner = make_user("OWNER")
    assert client.post(url).status_code == 401
    assert client.post(url, headers=owner).status_code not in (401, 403)


# ------------------------------------------------------------------ webhook signature (production only)
_WEBHOOK_BODY = {"provider_event_id": "evt-1", "recipient_address": "to@example.com", "body": "hello"}


def test_webhook_in_production_requires_signature(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "webhook_signing_secret", "configured-secret-value")
    r = client.post(f"{PREFIX}/webhooks/mock", json=_WEBHOOK_BODY)
    assert r.status_code == 401


def test_webhook_in_production_without_configured_secret_fails_closed(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "webhook_signing_secret", None)
    r = client.post(f"{PREFIX}/webhooks/mock", json=_WEBHOOK_BODY, headers={"X-Signature": "deadbeef", "X-Timestamp": "1"})
    assert r.status_code == 401


def test_webhook_in_production_rejects_bad_signature(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "webhook_signing_secret", "configured-secret-value")
    r = client.post(f"{PREFIX}/webhooks/mock", json=_WEBHOOK_BODY, headers={"X-Signature": "deadbeef", "X-Timestamp": "1"})
    assert r.status_code == 401


def test_webhook_hardcoded_secret_is_not_used_in_production(monkeypatch):
    import inspect

    from app.api.v1 import webhooks

    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "webhook_signing_secret", None)
    # A signature made with the old hardcoded development secret must not be accepted.
    r = client.post(f"{PREFIX}/webhooks/mock", json=_WEBHOOK_BODY, headers={"X-Signature": "x", "X-Timestamp": "1"})
    assert r.status_code == 401
    assert 'None if in_production else "webhook_secret_key"' in inspect.getsource(webhooks)


# ------------------------------------------------------------------ /health/deep
def test_deep_health_requires_authentication_and_leaks_nothing():
    r = client.get("/health/deep")
    assert r.status_code == 401
    body = r.text.lower()
    for word in ("postgres", "redis", "component", "latency", "database"):
        assert word not in body


def test_deep_health_forbidden_for_non_admins(make_user):
    _, member = make_user("MEMBER")
    assert client.get("/health/deep", headers=member).status_code == 403


def test_deep_health_returns_report_for_admin(make_user):
    _, admin = make_user("ADMIN")
    r = client.get("/health/deep", headers=admin)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["total_components"] == 8
    assert data["status"] == "HEALTHY"
    assert "PostgreSQL Database" in data["components"]
    assert data["components"]["PostgreSQL Database"]["status"].upper() == "HEALTHY"


def test_deep_health_never_echoes_database_error_text(make_user):
    from app.api.deps import get_db
    from app.core.database import SessionLocal as _SL

    _, owner = make_user("OWNER")
    secret_dsn = "postgresql://appuser:S3cretPw!@ep-hidden-host.example.invalid/prod"
    real_get_db = app.dependency_overrides.get(get_db)

    # FastAPI caches get_db per request, so one override serves authentication AND the probe: delegate to the
    # real session but fail only the literal probe statement.
    def wrapped_db():
        s = _SL()
        original = s.execute

        def execute(stmt, *a, **k):
            if str(stmt).strip().upper() == "SELECT 1":
                raise Exception(f"connection to {secret_dsn} refused")
            return original(stmt, *a, **k)

        s.execute = execute
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = wrapped_db
    try:
        r = client.get("/health/deep", headers=owner)
    finally:
        if real_get_db is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = real_get_db
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "UNAVAILABLE"  # used to crash: ServiceHealthStatus.CRITICAL does not exist
    db_check = r.json()["data"]["components"]["PostgreSQL Database"]
    assert db_check["status"].upper() == "UNAVAILABLE"
    assert db_check["message"] == "Database probe failed."
    assert "S3cretPw" not in r.text and "example.invalid" not in r.text and "appuser" not in r.text


def test_liveness_and_readiness_stay_public_and_minimal():
    assert client.get("/health").status_code == 200
    assert client.get("/health/live").json() == {"data": {"status": "alive"}}
