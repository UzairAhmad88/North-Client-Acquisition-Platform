"""Tenant ids are VARCHAR(36) on PostgreSQL (migration 029); the models must say so.

The models declared native UUID, so PostgreSQL rejected ``tenants.id = <uuid>`` and the first
request that had to create the default tenant failed with a 500 instead of an authorization
answer. SQLite cannot show that, hence the column type check below.
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.base import Base
from app.models.security import Tenant
from app.models.user import User
from app.repositories.security import SecurityRepository
from platform_membership import join_platform

OVERVIEW = f"{settings.api_v1_prefix}/administration/overview"
client = TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def _real_dependencies():
    """Use the real database and auth dependencies, whatever other modules overrode."""
    saved = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    # A PostgreSQL database is migrated beforehand; only the throw-away SQLite one needs tables.
    if engine.dialect.name == "sqlite":
        Base.metadata.create_all(bind=engine)
    yield
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)


@pytest.fixture
def auth_headers():
    created = []

    def _factory(role: str) -> dict:
        with SessionLocal() as db:
            user = User(
                email=f"tenant-{uuid.uuid4().hex[:10]}@example.com",
                password_hash=hash_password("not-used-in-these-tests-1234"),
                full_name="Tenant Test",
                role=role,
                is_active=True,
                is_verified=True,
            )
            db.add(user)
            db.commit()
            join_platform(db, user)
            created.append(user.id)
            token = create_access_token({"sub": str(user.id), "role": role})
        return {"Authorization": f"Bearer {token}"}

    yield _factory
    with SessionLocal() as db:
        db.query(User).filter(User.id.in_(created)).delete()
        db.commit()


def _tenant_id_columns():
    tenants = Base.metadata.tables["tenants"]
    referencing = [
        fk.parent
        for table in Base.metadata.tables.values()
        for fk in table.foreign_keys
        if fk.target_fullname == "tenants.id"
    ]
    return [tenants.c.id, *referencing]


def test_tenant_id_columns_match_the_migrated_postgresql_type():
    columns = _tenant_id_columns()
    assert len(columns) > 1
    wrong = {
        str(c): c.type.compile(postgresql.dialect())
        for c in columns
        if c.type.compile(postgresql.dialect()) != "VARCHAR(36)"
    }
    assert wrong == {}


def test_tenant_round_trips_by_uuid():
    with SessionLocal() as db:
        tenant = Tenant(name="Round Trip", slug=f"round-trip-{uuid.uuid4().hex[:10]}", config={})
        db.add(tenant)
        db.commit()
        try:
            db.refresh(tenant)
            assert isinstance(tenant.id, uuid.UUID)
            repo = SecurityRepository(db)
            assert repo.get_tenant_by_id(str(tenant.id)).slug == tenant.slug
        finally:
            db.delete(tenant)
            db.commit()


@pytest.mark.parametrize("tenant_id", ["not-a-uuid", "", "00000000-0000-4000-8000-000000000000"])
def test_unknown_or_invalid_tenant_id_finds_nothing(tenant_id):
    with SessionLocal() as db:
        assert SecurityRepository(db).get_tenant_by_id(tenant_id) is None


@pytest.mark.parametrize("extra", [{}, {"X-Tenant-ID": "not-a-uuid"}], ids=["default", "bad-tenant"])
@pytest.mark.parametrize(
    ("role", "expected"),
    [("MEMBER", 403), ("VIEWER", 403), ("ADMIN", 200), ("OWNER", 200)],
)
def test_administration_overview_authorization(auth_headers, role, expected, extra):
    if extra:
        expected = 403  # a tenant header outside the user's membership is refused for every role
    response = client.get(OVERVIEW, headers={**auth_headers(role), **extra})
    assert response.status_code == expected, response.text


def test_administration_overview_requires_authentication():
    assert client.get(OVERVIEW).status_code == 401


@pytest.mark.parametrize(
    "column", ["roles.id", "user_roles.role_id", "security_events.id", "organizations.id"]
)
def test_identity_ids_match_the_migrated_postgresql_type(column):
    table, name = column.split(".")
    compiled = Base.metadata.tables[table].c[name].type.compile(postgresql.dialect())
    assert compiled == "VARCHAR(36)"
