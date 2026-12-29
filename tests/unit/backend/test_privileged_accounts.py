"""Nobody but the platform OWNER can change an OWNER account, and API keys never exceed their creator."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.v1 import auth as auth_routes
from app.api.v1 import security as security_routes
from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.main import app
from app.models.base import Base
from app.models.security import APIKey, Role, SecurityEvent, UserRole, UserSession
from app.models.user import User
from app.repositories.security import SecurityRepository
from app.security.response.playbooks import PlaybookRegistry

REAL_AUTH_GATE = True  # opt out of the suite-wide bypass in tests/conftest.py

SEC = f"{settings.api_v1_prefix}/security"
client = TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def _real_dependencies():
    saved = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    if engine.dialect.name == "sqlite":
        Base.metadata.create_all(bind=engine)
    yield
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)


def _account(role, active=True):
    """OWNER lives in ``users.role``; every other role is a membership of the default tenant."""
    with SessionLocal() as db:
        tenant_id = SecurityRepository(db).get_or_create_default_tenant().id
        user = User(
            email=f"priv-{uuid.uuid4().hex[:12]}@example.com",
            password_hash="x",
            full_name=role,
            role="OWNER" if role == "OWNER" else "MEMBER",
            is_active=active,
        )
        db.add(user)
        db.commit()
        if role != "OWNER":
            record = db.scalar(select(Role).where(Role.name == role))
            if not record:
                record = Role(name=role, description=role)
                db.add(record)
                db.commit()
            db.add(UserRole(user_id=user.id, role_id=record.id, tenant_id=tenant_id))
            db.commit()
        return user.id, {"Authorization": f"Bearer {create_access_token({'sub': str(user.id)})}"}


def _active(user_id):
    with SessionLocal() as db:
        return db.get(User, user_id).is_active


def _session(user_id):
    with SessionLocal() as db:
        repo = SecurityRepository(db)
        return repo.create_session(
            user_id=user_id,
            tenant_id=repo.get_or_create_default_tenant().id,
            token_hash=uuid.uuid4().hex,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        ).id


def _revoked(session_id):
    with SessionLocal() as db:
        return db.get(UserSession, session_id).is_revoked


def _key(headers, scopes):
    return client.post(f"{SEC}/api-keys", headers=headers, json={"name": f"k-{uuid.uuid4().hex}", "scopes": scopes})


# ------------------------------------------------------------------ OWNER accounts
@pytest.mark.parametrize("role", ["ADMIN", "SECURITY", "MEMBER"])
def test_owner_cannot_be_suspended_or_reactivated_by_others(role):
    actor, headers = _account(role)
    owner, owner_headers = _account("OWNER")
    session = _session(owner)
    assert client.post(f"{SEC}/users/{owner}/suspend", headers=headers).status_code == 403
    assert _active(owner) and not _revoked(session)
    assert client.get(f"{SEC}/roles", headers=owner_headers).status_code == 200

    suspended, _ = _account("OWNER", active=False)
    assert client.post(f"{SEC}/users/{suspended}/activate", headers=headers).status_code == 403
    assert not _active(suspended)
    if role != "MEMBER":  # MEMBER is stopped earlier, by the permission check
        with SessionLocal() as db:
            denied = db.scalars(
                select(SecurityEvent.action).where(
                    SecurityEvent.principal_id == str(actor), SecurityEvent.result == "DENY"
                )
            ).all()
        assert sorted(denied) == ["user.activate", "user.suspend"]


def test_owner_keeps_control_of_accounts():
    _, headers = _account("OWNER")
    for target_role in ("OWNER", "ADMIN", "MEMBER"):
        target, _ = _account(target_role)
        assert client.post(f"{SEC}/users/{target}/suspend", headers=headers).status_code == 200
        assert not _active(target)
        assert client.post(f"{SEC}/users/{target}/activate", headers=headers).status_code == 200
        assert _active(target)


def test_admin_still_manages_ordinary_accounts():
    _, headers = _account("ADMIN")
    target, _ = _account("MEMBER")
    assert client.post(f"{SEC}/users/{target}/suspend", headers=headers).status_code == 200
    assert not _active(target)


@pytest.mark.parametrize("role", ["ADMIN", "SECURITY", "MEMBER"])
def test_sessions_can_only_be_revoked_by_their_user_or_the_owner(role):
    user, headers = _account(role)
    owner, owner_headers = _account("OWNER")
    theirs, own = _session(owner), _session(user)
    foreign = client.post(f"{SEC}/sessions/revoke", headers=headers, json={"session_id": str(theirs)})
    unknown = client.post(f"{SEC}/sessions/revoke", headers=headers, json={"session_id": str(uuid.uuid4())})
    assert foreign.status_code == unknown.status_code == 200
    assert foreign.json()["data"] == unknown.json()["data"] == {"revoked": False}
    assert not _revoked(theirs)

    mine = client.post(f"{SEC}/sessions/revoke", headers=headers, json={"session_id": str(own)})
    assert mine.json()["data"] == {"revoked": True} and _revoked(own)
    other = _session(user)
    by_owner = client.post(f"{SEC}/sessions/revoke", headers=owner_headers, json={"session_id": str(other)})
    assert by_owner.json()["data"] == {"revoked": True} and _revoked(other)

    client.post(f"{SEC}/sessions/revoke-all", headers=headers)
    assert not _revoked(theirs)


def test_no_route_changes_roles_passwords_mfa_or_deletes_users():
    """If one is ever added it needs the same OWNER protection, so it must show up here."""
    writes = {
        (method, route.path)
        for router in (auth_routes.router, security_routes.router)
        for route in router.routes
        for method in route.methods - {"GET", "HEAD", "OPTIONS"}
    }
    assert writes == {
        ("POST", "/auth/register"),
        ("POST", "/auth/login"),
        ("POST", "/auth/logout"),
        ("POST", "/security/users/invite"),
        ("POST", "/security/users/{user_id}/suspend"),
        ("POST", "/security/users/{user_id}/activate"),
        ("POST", "/security/sessions/revoke"),
        ("POST", "/security/sessions/revoke-all"),
        ("POST", "/security/mfa/setup"),
        ("POST", "/security/step-up"),
        ("POST", "/security/api-keys"),
        ("DELETE", "/security/api-keys/{key_id}"),
    }


def test_security_operations_playbooks_do_not_touch_an_owner():
    _, headers = _account("ADMIN")
    owner, owner_headers = _account("OWNER")
    session = _session(owner)
    names = list(PlaybookRegistry()._playbooks)
    assert names
    for name in names:
        body = {
            "alert_id": f"alt-{uuid.uuid4().hex}",
            "action_name": name,
            "requested_by": "a",
            "approved_by": "b",
            "parameters": {"actor_id": str(owner), "user_id": str(owner)},
        }
        client.post(f"{SEC}/remediation/execute", headers=headers, json=body)
    assert _active(owner) and not _revoked(session)
    assert client.get(f"{SEC}/roles", headers=owner_headers).status_code == 200


# ------------------------------------------------------------------ API keys
@pytest.mark.parametrize(
    ("role", "scopes", "expected"),
    [
        ("ADMIN", ["lead.read", "business.read"], 201),
        ("ADMIN", ["lead.read", "tenant.manage"], 403),
        ("ADMIN", ["contract.sign"], 403),
        ("ADMIN", ["price.change"], 403),
        ("SECURITY", ["tenant.manage"], 201),
        ("SECURITY", ["lead.read"], 403),
        ("OWNER", ["tenant.manage", "contract.sign"], 201),
        ("MEMBER", ["lead.read"], 403),
        ("OWNER", ["*"], 422),
        ("OWNER", ["lead.*"], 422),
        ("OWNER", ["LEAD.READ"], 422),
        ("OWNER", ["lead.read "], 422),
        ("OWNER", ["lead.read", "made.up"], 422),
        ("OWNER", [""], 422),
    ],
)
def test_api_key_scopes_are_known_and_within_the_creators_authority(role, scopes, expected):
    user, headers = _account(role)
    response = _key(headers, scopes)
    assert response.status_code == expected, response.text
    with SessionLocal() as db:
        stored = db.scalars(select(APIKey.scopes).where(APIKey.user_id == user)).all()
    assert stored == ([scopes] if expected == 201 else [])


def test_owner_api_key_cannot_be_revoked_by_others():
    _, owner_headers = _account("OWNER")
    _, admin_headers = _account("ADMIN")
    owner_key = _key(owner_headers, ["lead.read"]).json()["data"]["id"]
    admin_key = _key(admin_headers, ["lead.read"]).json()["data"]["id"]
    assert client.delete(f"{SEC}/api-keys/{owner_key}", headers=admin_headers).status_code == 403
    with SessionLocal() as db:
        assert db.get(APIKey, uuid.UUID(owner_key)).is_revoked is False
    assert client.delete(f"{SEC}/api-keys/{admin_key}", headers=admin_headers).json()["data"]["revoked"]
    assert client.delete(f"{SEC}/api-keys/{owner_key}", headers=owner_headers).json()["data"]["revoked"]


def test_api_keys_do_not_authenticate():
    _, headers = _account("OWNER")
    secret = _key(headers, ["user.read"]).json()["data"]["secret_key"]
    for attempt in ({"Authorization": f"Bearer {secret}"}, {"X-API-Key": secret}, {"Authorization": f"ApiKey {secret}"}):
        assert client.get(f"{SEC}/users", headers=attempt).status_code == 401
