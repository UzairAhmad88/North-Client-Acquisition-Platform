"""Registration control (Phase 15.1): off by default in production, explicit opt-in, no privilege input."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db
from app.core.config import Settings, settings
from app.core.rate_limit import auth_rate_limiter
from app.main import app
from app.models.base import Base
from app.models.user import User

_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
_Session = sessionmaker(bind=_engine, autoflush=False, autocommit=False)
client = TestClient(app)

PAYLOAD = {"email": "new.user@example.com", "password": "S0me-Test-Passw0rd", "full_name": "New User"}


def _override_db():
    db = _Session()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _db():
    app.dependency_overrides[get_db] = _override_db
    Base.metadata.create_all(bind=_engine, tables=[User.__table__])
    auth_rate_limiter.limiter.clear()
    yield
    Base.metadata.drop_all(bind=_engine, tables=[User.__table__])
    app.dependency_overrides.pop(get_db, None)


def _count_users() -> int:
    db = _Session()
    try:
        return db.query(User).count()
    finally:
        db.close()


# ---------- environment-specific defaults ----------
@pytest.mark.parametrize(
    "env,explicit,expected",
    [
        ("production", None, False),
        ("PRODUCTION", None, False),
        ("production", True, True),
        ("production", False, False),
        ("development", None, True),
        ("testing", None, True),
        ("development", False, False),
    ],
)
def test_registration_default_matrix(env, explicit, expected):
    cfg = Settings(_env_file=None, app_env=env, registration_enabled=explicit)
    assert cfg.registration_allowed is expected


def test_registration_enabled_parses_from_environment(monkeypatch):
    monkeypatch.setenv("REGISTRATION_ENABLED", "true")
    assert Settings(_env_file=None, app_env="production").registration_allowed is True
    monkeypatch.setenv("REGISTRATION_ENABLED", "false")
    assert Settings(_env_file=None, app_env="development").registration_allowed is False


# ---------- endpoint behaviour ----------
def test_registration_allowed_creates_lowest_role_user(monkeypatch):
    monkeypatch.setattr(settings, "registration_enabled", True)
    r = client.post("/api/v1/auth/register", json=PAYLOAD)
    assert r.status_code == 201
    assert r.json()["data"]["user"]["role"] == "MEMBER"


def test_registration_disabled_returns_403_and_creates_nothing(monkeypatch):
    monkeypatch.setattr(settings, "registration_enabled", False)
    r = client.post("/api/v1/auth/register", json=PAYLOAD)
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "REGISTRATION_DISABLED"
    assert _count_users() == 0


def test_production_default_is_disabled(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "registration_enabled", None)
    r = client.post("/api/v1/auth/register", json=PAYLOAD)
    assert r.status_code == 403 and _count_users() == 0


def test_production_with_explicit_opt_in_is_allowed(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "registration_enabled", True)
    assert client.post("/api/v1/auth/register", json=PAYLOAD).status_code == 201


def test_existing_users_can_still_log_in_when_registration_is_disabled(monkeypatch):
    monkeypatch.setattr(settings, "registration_enabled", True)
    assert client.post("/api/v1/auth/register", json=PAYLOAD).status_code == 201
    monkeypatch.setattr(settings, "registration_enabled", False)
    r = client.post("/api/v1/auth/login", json={"email": PAYLOAD["email"], "password": PAYLOAD["password"]})
    assert r.status_code == 200 and r.json()["data"]["token"]["access_token"]


@pytest.mark.parametrize("role", ["OWNER", "ADMIN", "SUPER_ADMIN"])
def test_role_in_request_body_is_ignored(monkeypatch, role):
    monkeypatch.setattr(settings, "registration_enabled", True)
    r = client.post("/api/v1/auth/register", json={**PAYLOAD, "role": role, "is_admin": True})
    assert r.status_code == 201
    assert r.json()["data"]["user"]["role"] == "MEMBER"
    db = _Session()
    try:
        assert db.query(User).one().role == "MEMBER"
    finally:
        db.close()


def test_disabled_registration_does_not_consume_rate_limit_budget(monkeypatch):
    monkeypatch.setattr(settings, "registration_enabled", False)
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "register_rate_limit_attempts", 2)
    for _ in range(5):
        assert client.post("/api/v1/auth/register", json=PAYLOAD).status_code == 403   # never 429
