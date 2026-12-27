"""Role model facts (Phase 15.1) and the building blocks the admin-bootstrap design relies on.

These tests describe the EXISTING permission model; they do not change it. The bootstrap script
itself is intentionally not implemented yet (design awaiting owner review).
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db
from app.core.config import settings
from app.core.security import hash_password, normalize_email, verify_password
from app.main import app
from app.models.base import Base
from app.models.user import User
from app.repositories.user import UserRepository
from app.security.permissions import SystemPermissions
from app.security.roles import ROLE_PERMISSIONS_MAP, SystemRole, get_role_permissions

_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
_Session = sessionmaker(bind=_engine, autoflush=False, autocommit=False)


def _use(session):
    def _dep():
        yield session
    return _dep


@pytest.fixture
def db():
    Base.metadata.create_all(bind=_engine, tables=[User.__table__])
    s = _Session()
    yield s
    s.close()
    Base.metadata.drop_all(bind=_engine, tables=[User.__table__])


# ---------- role model ----------
def test_owner_is_the_highest_privilege_role_and_strictly_contains_admin():
    owner = get_role_permissions("OWNER")
    admin = get_role_permissions("ADMIN")
    assert admin < owner                                  # proper subset
    every_other = [r for r in ROLE_PERMISSIONS_MAP if r != "OWNER"]
    assert all(get_role_permissions(r) <= owner for r in every_other)


def test_admin_lacks_the_sensitive_owner_only_permissions():
    missing = get_role_permissions("OWNER") - get_role_permissions("ADMIN")
    for p in (SystemPermissions.ROLE_MANAGE, SystemPermissions.TENANT_MANAGE, SystemPermissions.PRICE_CHANGE,
              SystemPermissions.CONTRACT_SIGN, SystemPermissions.AI_KILL_SWITCH, SystemPermissions.AI_MODEL_PROMOTE):
        assert p in missing
    assert SystemPermissions.USER_MANAGE in get_role_permissions("ADMIN")      # can manage users, not roles


def test_default_registration_role_has_no_permissions():
    assert "MEMBER" not in {r.value for r in SystemRole}                  # not a defined role...
    assert get_role_permissions("MEMBER") == set()                       # ...so it carries zero permissions
    assert get_role_permissions("DOES_NOT_EXIST") == set()               # unknown roles fail closed


# ---------- bootstrap design: building blocks (no script exists yet) ----------
def test_password_hash_format_and_verification():
    h = hash_password("Bootstrap-Test-Pw-1")
    assert h.startswith("pbkdf2_sha256$600000$") and "Bootstrap-Test-Pw-1" not in h
    assert verify_password("Bootstrap-Test-Pw-1", h) and not verify_password("wrong", h)
    assert hash_password("Bootstrap-Test-Pw-1") != h                      # per-user random salt


def test_email_uniqueness_is_enforced_by_the_database(db):
    UserRepository.create(db, normalize_email(" Admin@Example.com "), hash_password("x" * 12), "Owner")
    with pytest.raises(IntegrityError):
        UserRepository.create(db, normalize_email("admin@example.COM"), hash_password("y" * 12), "Dup")
    db.rollback()                                                         # rollback leaves exactly one row
    assert db.query(User).count() == 1


def test_owner_user_gets_owner_permissions_and_can_log_in(db, monkeypatch):
    UserRepository.create(db, "boot@example.com", hash_password("Bootstrap-Test-Pw-1"), "Boot Owner", role="OWNER")
    app.dependency_overrides[get_db] = _use(db)
    try:
        monkeypatch.setattr(settings, "rate_limit_enabled", False)
        r = TestClient(app).post("/api/v1/auth/login", json={"email": "boot@example.com", "password": "Bootstrap-Test-Pw-1"})
        assert r.status_code == 200 and r.json()["data"]["user"]["role"] == "OWNER"
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert SystemPermissions.ROLE_MANAGE in get_role_permissions(db.query(User).one().role)


def test_public_registration_cannot_produce_privileged_roles(db, monkeypatch):
    monkeypatch.setattr(settings, "registration_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    app.dependency_overrides[get_db] = _use(db)
    try:
        r = TestClient(app).post("/api/v1/auth/register", json={
            "email": "sneaky@example.com", "password": "Sneaky-Passw0rd", "full_name": "Sneaky", "role": "OWNER"})
        assert r.status_code == 201
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert db.query(User).one().role == "MEMBER"
