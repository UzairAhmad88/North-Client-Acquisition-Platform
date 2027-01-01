"""Only the platform OWNER invites (decision D9), and no invitation or registration creates an OWNER.

Real tokens, membership rows and database. The client-portal acceptance runs on a real async session
at service level: its HTTP route awaits the synchronous session and fails before writing anything.
"""

import asyncio
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token
from app.main import app
from app.models.base import Base
from app.models.business import Business
from app.models.client import ClientAccount, ClientInvitation, ClientMember
from app.models.security import Role, SecurityEvent, Tenant, UserRole
from app.models.user import User
from app.repositories.security import SecurityRepository
from app.services.client import ClientService
from platform_membership import join_platform

API = settings.api_v1_prefix
INVITE = f"{API}/security/users/invite"
CLIENT_INVITE = f"{API}/client/invitations"
ACCEPT = f"{API}/client/invitations/accept"
client = TestClient(app, raise_server_exceptions=False)


def _email():
    return f"inv-{uuid.uuid4().hex[:12]}@example.com"


@pytest.fixture(autouse=True)
def _real_dependencies():
    saved = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    if engine.dialect.name == "sqlite":
        Base.metadata.create_all(bind=engine)
    yield
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)


@pytest.fixture
def tenants():
    with SessionLocal() as db:
        default = SecurityRepository(db).get_or_create_default_tenant()
        other = Tenant(name="Other", slug=f"inv-{uuid.uuid4().hex[:12]}", config={})
        db.add(other)
        db.commit()
        return {"default": default.id, "other": other.id}


def _member(tenant_id, role, email=None):
    """A user whose only membership is ``role`` in ``tenant_id``: (user id, headers)."""
    with SessionLocal() as db:
        record = db.scalar(select(Role).where(Role.name == role))
        if not record:
            record = Role(name=role, description=role)
            db.add(record)
        user = User(
            email=email or _email(), password_hash="x", full_name=role, role="MEMBER", is_active=True
        )
        db.add(user)
        db.commit()
        db.add(UserRole(user_id=user.id, role_id=record.id, tenant_id=tenant_id))
        db.commit()
        return user.id, {"Authorization": f"Bearer {create_access_token({'sub': str(user.id)})}"}


def _owner():
    """The platform OWNER as bootstrap creates it: ``users.role`` and a platform-tenant membership."""
    with SessionLocal() as db:
        user = User(email=_email(), password_hash="x", full_name="Owner", role="OWNER", is_active=True)
        db.add(user)
        db.commit()
        join_platform(db, user)
        return user.id, {"Authorization": f"Bearer {create_access_token({'sub': str(user.id)})}"}


def _inviter(tenant_id, role):
    return _owner() if role == "OWNER" else _member(tenant_id, role)


def _user(email):
    with SessionLocal() as db:
        return db.scalar(select(User).where(User.email == email))


def _invite(headers, role, **extra):
    email = _email()
    body = {"email": email, "full_name": "Invited", "role": role, **extra}
    return client.post(INVITE, headers=headers, json=body), email


# ------------------------------------------------------------------ /security/users/invite
@pytest.mark.parametrize("inviter", ["OWNER", "ADMIN", "SECURITY"])
def test_nobody_can_invite_an_owner(tenants, inviter):
    actor, headers = _inviter(tenants["default"], inviter)
    response, email = _invite(headers, "OWNER")
    assert response.status_code == 403, response.text
    assert _user(email) is None
    with SessionLocal() as db:
        event = db.scalar(
            select(SecurityEvent).where(
                SecurityEvent.principal_id == str(actor), SecurityEvent.result == "DENY"
            )
        )
        assert event is not None and event.action == "user.invite"


@pytest.mark.parametrize(
    ("inviter", "role", "expected"),
    [("OWNER", role, 201) for role in ("ADMIN", "MEMBER", "FINANCE")]
    + [("OWNER", role, 403) for role in ("SECURITY", "DEVELOPER", "SALES")]
    + [
        (inviter, role, 403)
        for inviter in ("ADMIN", "SECURITY", "MEMBER", "FINANCE")
        for role in ("ADMIN", "MEMBER", "FINANCE")
    ],
)
def test_only_the_owner_invites_and_only_tenant_roles(tenants, inviter, role, expected):
    _, headers = _inviter(tenants["default"], inviter)
    response, email = _invite(headers, role)
    assert response.status_code == expected, response.text
    created = _user(email)
    assert (created.role if created else None) == (role if expected == 201 else None)
    if created:
        with SessionLocal() as db:
            rows = db.execute(
                select(Role.name, UserRole.tenant_id)
                .join(UserRole, UserRole.role_id == Role.id)
                .where(UserRole.user_id == created.id)
            ).all()
        assert [tuple(row) for row in rows] == [(role, tenants["default"])]


@pytest.mark.parametrize(
    "role", ["owner", " OWNER", "OWNER ", "Owner", "ОWNER", "SUPERUSER", "", "CLIENT_OWNER", "OWNER,MEMBER"]
)
def test_forged_role_strings_are_refused(role):
    _, headers = _owner()
    response, email = _invite(headers, role)
    assert response.status_code == 403, response.text
    assert _user(email) is None


def test_omitted_role_gets_the_least_privilege():
    _, headers = _owner()
    email = _email()
    response = client.post(INVITE, headers=headers, json={"email": email, "full_name": "Invited"})
    assert response.status_code == 201, response.text
    assert _user(email).role == "MEMBER"


def test_invitation_is_bound_to_the_inviters_tenant(tenants):
    _, headers = _owner()
    other = str(tenants["other"])
    in_body, email = _invite(headers, "MEMBER", tenant_id=other)
    assert in_body.status_code == 403 and _user(email) is None
    in_header, email = _invite({**headers, "X-Tenant-ID": other}, "MEMBER")
    assert in_header.status_code == 403 and _user(email) is None

    _, foreign_admin = _member(tenants["other"], "ADMIN")
    response, email = _invite(foreign_admin, "MEMBER")
    assert response.status_code == 403 and _user(email) is None


def test_an_owner_membership_row_is_not_platform_ownership(tenants):
    _, headers = _member(tenants["default"], "OWNER")
    response, email = _invite(headers, "MEMBER")
    assert response.status_code == 403 and _user(email) is None
    assert client.get(f"{API}/administration/overview", headers=headers).status_code == 403


def test_creating_invitations_needs_authentication():
    response, email = _invite({}, "MEMBER")
    assert response.status_code == 401 and _user(email) is None
    body = {"client_account_id": str(uuid.uuid4()), "email": _email()}
    assert client.post(CLIENT_INVITE, json=body).status_code == 401
    assert client.post(ACCEPT, json={"raw_token": "x"}).status_code == 401


# ------------------------------------------------------------------ registration
def test_registration_ignores_a_role(monkeypatch):
    monkeypatch.setattr(settings, "registration_enabled", True)
    email = _email()
    body = {"email": email, "password": "Str0ng-Passw0rd!", "full_name": "Reg", "role": "OWNER"}
    response = client.post(f"{API}/auth/register", json=body)
    assert response.status_code == 201, response.text
    assert _user(email).role == "MEMBER"


def test_role_claim_in_the_token_is_not_authority(tenants):
    user_id, _ = _member(tenants["default"], "MEMBER")
    token = create_access_token({"sub": str(user_id), "role": "OWNER"})
    response, email = _invite({"Authorization": f"Bearer {token}"}, "MEMBER")
    assert response.status_code == 403 and _user(email) is None


# ------------------------------------------------------------------ /client/invitations
def _account():
    with SessionLocal() as db:
        business = Business(name="Client Co", normalized_name=f"client co {uuid.uuid4().hex[:8]}")
        db.add(business)
        db.commit()
        account = ClientAccount(business_id=business.id, name="Client Co", status="ACTIVE")
        db.add(account)
        db.commit()
        return account.id


def _with_service(*steps):
    """Run each ``step(service)`` in its own committed async session, all at once."""
    url = engine.url
    if url.get_backend_name() == "sqlite":
        url = url.set(drivername="sqlite+aiosqlite")

    async def one(async_engine, step):
        async with AsyncSession(async_engine, expire_on_commit=False) as session:
            result = await step(ClientService(session))
            await session.commit()
            return result

    async def run():
        async_engine = create_async_engine(url)
        try:
            return await asyncio.gather(*(one(async_engine, s) for s in steps), return_exceptions=True)
        finally:
            await async_engine.dispose()

    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        return runner.run(run())


def _issue(account_id, email, role="CLIENT_MEMBER"):
    creator, _ = _owner()
    (result,) = _with_service(lambda s: s.generate_invitation(account_id, email, role, creator))
    return result


def _accept(token, *user_ids):
    with SessionLocal() as db:
        users = [db.get(User, user_id) for user_id in user_ids]
    return _with_service(*((lambda s, u=u: s.accept_invitation(token, u)) for u in users))


def _members(account_id):
    with SessionLocal() as db:
        return db.execute(
            select(ClientMember.user_id, ClientMember.role).where(
                ClientMember.client_account_id == account_id
            )
        ).all()


def test_client_invitation_keeps_its_role_and_account(tenants):
    account, email = _account(), _email()
    invitation, token = _issue(account, email.upper(), "CLIENT_REVIEWER")
    expires_at = invitation.expires_at
    if expires_at.tzinfo is None:  # SQLite drops the timezone
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    lifetime = expires_at - datetime.now(timezone.utc)
    assert timedelta(hours=47) < lifetime <= timedelta(hours=48)
    assert invitation.token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert len(token) >= 43  # 256 random bits

    invitee, _ = _member(tenants["default"], "MEMBER", email)
    (member,) = _accept(token, invitee)
    assert (member.client_account_id, member.role) == (account, "CLIENT_REVIEWER")
    assert [tuple(m) for m in _members(account)] == [(invitee, "CLIENT_REVIEWER")]


def test_client_invitation_is_single_use_even_concurrently(tenants):
    account, email = _account(), _email()
    _, token = _issue(account, email)
    invitee, _ = _member(tenants["default"], "MEMBER", email)
    results = _accept(token, invitee, invitee, invitee)
    assert sum(isinstance(r, ClientMember) for r in results) == 1, results
    (again,) = _accept(token, invitee)
    assert isinstance(again, ValueError)
    assert len(_members(account)) == 1


def test_client_invitation_is_refused_for_another_email(tenants):
    account, email = _account(), _email()
    _, token = _issue(account, email)
    stranger, _ = _member(tenants["default"], "MEMBER")
    (result,) = _accept(token, stranger)
    assert isinstance(result, ValueError)
    assert _members(account) == []
    invitee, _ = _member(tenants["default"], "MEMBER", email)
    (accepted,) = _accept(token, invitee)  # the failed attempt did not burn the token
    assert isinstance(accepted, ClientMember)


def test_expired_client_invitation_is_refused(tenants):
    account, email = _account(), _email()
    invitation, token = _issue(account, email)
    with SessionLocal() as db:
        db.get(ClientInvitation, invitation.id).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    invitee, _ = _member(tenants["default"], "MEMBER", email)
    (result,) = _accept(token, invitee)
    assert isinstance(result, ValueError)
    assert _members(account) == []


def test_client_invitation_service_refuses_other_creators(tenants):
    account = _account()
    creator, _ = _member(tenants["default"], "ADMIN")
    (result,) = _with_service(lambda s: s.generate_invitation(account, _email(), "CLIENT_MEMBER", creator))
    assert getattr(result, "status_code", None) == 403, result


@pytest.mark.parametrize("role", ["OWNER", "ADMIN", "client_owner", "SUPERUSER", ""])
def test_client_invitation_only_carries_client_roles(role):
    account = _account()
    result = _issue(account, _email(), role)
    assert getattr(result, "status_code", None) == 403, result
    with SessionLocal() as db:
        count = select(func.count()).select_from(ClientInvitation)
        assert db.scalar(count.where(ClientInvitation.client_account_id == account)) == 0


def test_stored_internal_role_is_not_honoured_at_acceptance(tenants):
    account, email = _account(), _email()
    invitation, token = _issue(account, email)
    with SessionLocal() as db:
        db.get(ClientInvitation, invitation.id).role = "OWNER"
        db.commit()
    invitee, _ = _member(tenants["default"], "MEMBER", email)
    (result,) = _accept(token, invitee)
    assert isinstance(result, ValueError)
    assert _members(account) == []


def test_client_invitation_routes_check_permission_and_tenant(tenants):
    account = str(_account())
    body = {"client_account_id": account, "email": _email()}
    _, member = _member(tenants["default"], "MEMBER")
    _, foreign_admin = _member(tenants["other"], "ADMIN")
    _, admin = _member(tenants["default"], "ADMIN")
    _, security = _member(tenants["default"], "SECURITY")
    for headers in (member, foreign_admin, admin, security):
        assert client.post(CLIENT_INVITE, headers=headers, json=body).status_code == 403

    foreign = client.post(ACCEPT, headers=foreign_admin, json={"raw_token": "x"})
    assert foreign.status_code == 403
    substituted = {"raw_token": "x", "role": "CLIENT_OWNER", "tenant_id": str(tenants["other"])}
    assert client.post(ACCEPT, headers=member, json=substituted).status_code == 403
