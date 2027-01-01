"""A client-supplied tenant id is never authority: it must match the caller's server-side membership.

End to end through the real app, tokens and membership rows. Membership is a ``user_roles`` row in an
ACTIVE tenant; there is no membership status yet, so "inactive membership" cannot be expressed.
"""

import uuid

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.base import Base
from app.models.security import Role, SecurityEvent, Tenant, UserRole
from app.models.user import User
from app.repositories.security import SecurityRepository

API = settings.api_v1_prefix
ITEMS = f"{API}/knowledge/items"
ROLES = f"{API}/security/roles"
client = TestClient(app, raise_server_exceptions=False)


class World:
    """Tenants, members and tokens created for one test."""

    def __init__(self):
        with SessionLocal() as db:
            self.default = str(SecurityRepository(db).get_or_create_default_tenant().id)
            self.a = self._tenant(db, "ACTIVE")
            self.b = self._tenant(db, "ACTIVE")
            self.suspended = self._tenant(db, "SUSPENDED")

    def _tenant(self, db, status):
        tenant = Tenant(name="T", slug=f"iso-{uuid.uuid4().hex[:12]}", status=status, config={})
        db.add(tenant)
        db.commit()
        db.refresh(tenant)
        return str(tenant.id)

    def user(self, *memberships, role="MEMBER"):
        """A user with the given ``(tenant_id, role)`` memberships; ``role`` is ``users.role``."""
        with SessionLocal() as db:
            user = User(
                email=f"iso-{uuid.uuid4().hex[:12]}@example.com",
                password_hash=hash_password("not-used-in-these-tests-1234"),
                full_name="Iso",
                role=role,
                is_active=True,
                is_verified=True,
            )
            db.add(user)
            db.commit()
            for tenant_id, role_name in memberships:
                record = db.scalar(select(Role).where(Role.name == role_name))
                if not record:
                    record = Role(name=role_name, description=role_name)
                    db.add(record)
                    db.commit()
                db.add(UserRole(user_id=user.id, role_id=record.id, tenant_id=uuid.UUID(tenant_id)))
            db.commit()
            return {"Authorization": f"Bearer {create_access_token({'sub': str(user.id)})}"}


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
def world():
    return World()


def _item(code):
    return {"knowledge_code": code, "title": code, "content": f"secret {code}"}


def _create(headers, tenant_id, code):
    return client.post(ITEMS, params={"tenant_id": tenant_id}, headers=headers, json=_item(code))


def _list(headers, tenant_id=None, extra=None):
    params = {} if tenant_id is None else {"tenant_id": tenant_id}
    return client.get(ITEMS, params=params, headers={**headers, **(extra or {})})


def _code():
    return f"K-{uuid.uuid4().hex[:10]}"


# ------------------------------------------------------------------ cross-tenant data
def test_only_platform_members_reach_data_routes(world):
    """Containment: knowledge routes do not all scope by tenant, so other tenants are refused outright."""
    member = world.user((world.default, "MEMBER"))
    code = _code()
    assert _create(member, world.default, code).status_code == 201
    assert code in _list(member, world.default).text
    for tenant_id in (world.a, world.b):
        outsider = world.user((tenant_id, "MEMBER"))
        for named in (tenant_id, world.default, None):
            listed = _list(outsider, named)
            assert listed.status_code == 403 and code not in listed.text
        assert _create(outsider, tenant_id, _code()).status_code == 403


def test_cannot_write_into_another_tenant(world):
    a, b = world.user((world.a, "ADMIN")), world.user((world.b, "MEMBER"))
    planted = _code()
    assert _create(a, world.b, planted).status_code == 403
    assert planted not in _list(b, world.b).text


def test_user_without_membership_cannot_name_a_tenant(world):
    nobody = world.user()
    assert _list(nobody, world.a).status_code == 403


@pytest.mark.parametrize("value", ["not-a-tenant", "00000000-0000-4000-8000-000000000000", "other_tenant"])
def test_invalid_or_nonexistent_tenant_is_denied(world, value):
    a = world.user((world.a, "MEMBER"))
    assert _list(a, value).status_code == 403
    assert client.get(ROLES, headers={**a, "X-Tenant-ID": value}).status_code == 403


def test_suspended_tenant_is_inaccessible(world):
    member = world.user((world.suspended, "ADMIN"))
    assert _list(member, world.suspended).status_code == 403
    assert client.get(ROLES, headers={**member, "X-Tenant-ID": world.suspended}).status_code == 403
    assert client.get(ROLES, headers=member).status_code == 403  # no fallback to the default tenant
    assert _list(member).status_code == 403


@pytest.mark.parametrize("path", ["items", "roles"])
def test_unauthenticated_stays_401(world, path):
    url = ITEMS if path == "items" else ROLES
    for tenant_id in (world.a, world.b):
        response = client.get(url, params={"tenant_id": tenant_id}, headers={"X-Tenant-ID": tenant_id})
        assert response.status_code == 401


def test_conflicting_tenant_values_are_denied(world):
    both = world.user((world.default, "MEMBER"), (world.a, "MEMBER"), (world.b, "MEMBER"))
    assert _list(both, world.default, {"X-Tenant-ID": world.default}).status_code == 200
    assert _list(both, world.a, {"X-Tenant-ID": world.a}).status_code == 403
    assert _list(both, world.a, {"X-Tenant-ID": world.b}).status_code == 403
    body_b = {**_item(_code()), "tenant_id": world.b}
    mixed = client.post(ITEMS, params={"tenant_id": world.a}, headers=both, json=body_b)
    assert mixed.status_code == 403


@pytest.mark.parametrize("key", ["tenant_id", "tenantId"])
def test_tenant_id_in_a_nested_body_is_checked(world, key):
    a = world.user((world.a, "MEMBER"))
    body = {**_item(_code()), "metadata": [{key: world.b}]}
    assert client.post(ITEMS, headers=a, json=body).status_code == 403


def test_placeholder_tenant_keeps_working(world):
    """The shipped frontend sends these strings. They name a shared bucket, not an isolated tenant."""
    a = world.user((world.default, "MEMBER"))
    for value in (None, "default_tenant", "tenant-default"):
        assert _list(a, value).status_code == 200


# ------------------------------------------------------------------ X-Tenant-ID and roles
def test_forged_header_cannot_change_authorization(world):
    a_admin = world.user((world.a, "ADMIN"))
    assert client.get(ROLES, headers=a_admin).status_code == 200
    assert client.get(ROLES, headers={**a_admin, "X-Tenant-ID": world.a}).status_code == 200
    for target in (world.b, world.default):
        assert client.get(ROLES, headers={**a_admin, "X-Tenant-ID": target}).status_code == 403


def test_owner_has_no_cross_tenant_access_without_act_as(world):
    owner = world.user((world.default, "OWNER"), role="OWNER")
    assert client.get(ROLES, headers=owner).status_code == 200
    assert client.get(ROLES, headers={**owner, "X-Tenant-ID": world.b}).status_code == 403
    assert _list(owner, world.b).status_code == 403


@pytest.mark.parametrize(
    "path",
    ["security/users", "security/api-keys", "security/events", "security/metrics", "administration/overview"],
)
def test_platform_data_needs_the_default_tenant(world, path):
    tenant_admin = world.user((world.b, "ADMIN"), role="ADMIN")
    tenant_member = world.user((world.b, "MEMBER"))
    default_admin = world.user((world.default, "ADMIN"))
    no_membership = world.user(role="ADMIN")
    url = f"{API}/{path}"
    for headers in (tenant_admin, tenant_member, no_membership):
        assert client.get(url, headers=headers).status_code == 403
    assert client.get(url, headers=default_admin).status_code == 200


def test_roles_come_from_the_selected_tenant_only(world):
    mixed = world.user((world.default, "MEMBER"), (world.b, "ADMIN"))
    url = f"{API}/administration/overview"
    assert client.get(url, headers={**mixed, "X-Tenant-ID": world.default}).status_code == 403
    assert client.get(url, headers=mixed).status_code == 403  # two memberships: must select one


def test_denial_is_audited_without_naming_data(world):
    a = world.user((world.a, "MEMBER"))
    response = _list(a, world.b)
    assert response.status_code == 403
    assert world.b not in response.text
    with SessionLocal() as db:
        events = db.scalars(
            select(SecurityEvent).where(
                SecurityEvent.event_type == "CROSS_TENANT_ACCESS_ATTEMPT",
                SecurityEvent.tenant_id == world.b,
            )
        ).all()
    assert len(events) == 1


# ------------------------------------------------------------------ every mounted route
def _walk(routes, prefix=""):
    for route in routes:
        if type(route).__name__ == "_IncludedRouter":
            nested = prefix + (getattr(route.include_context, "prefix", "") or "")
            yield from _walk(route.original_router.routes, nested)
        elif isinstance(route, APIRoute):
            yield prefix + route.path, route


def _tenant_parameters(dependant):
    for kind in ("path", "query", "header"):
        for param in getattr(dependant, f"{kind}_params"):
            if "tenant" in param.alias.lower():
                yield kind, param.alias
    for sub in dependant.dependencies:
        yield from _tenant_parameters(sub)


def test_every_route_with_a_tenant_parameter_denies_a_foreign_tenant(world):
    a = world.user((world.a, "ADMIN"))
    checked, allowed = 0, []
    for path, route in _walk(app.routes):
        parameters = set(_tenant_parameters(route.dependant))
        if not path.startswith(f"{API}/") or not parameters:
            continue
        url, query, headers = path, {}, dict(a)
        for kind, name in parameters:
            if kind == "query":
                query[name] = world.b
            elif kind == "header":
                headers[name] = world.b
            else:
                url = url.replace("{%s}" % name, world.b)
        while "{" in url:
            start, end = url.index("{"), url.index("}")
            url = url[:start] + str(uuid.uuid4()) + url[end + 1:]
        for method in route.methods - {"HEAD", "OPTIONS"}:
            checked += 1
            status = client.request(method, url, params=query, headers=headers).status_code
            if status != 403:
                allowed.append((method, path, status))
    assert checked > 400, "route discovery found too few tenant-aware routes"
    assert allowed == []
