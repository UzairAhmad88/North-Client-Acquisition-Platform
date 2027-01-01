"""The private preview and the tenant containment together.

Nothing here replaces the user lookup or the gate: the owner signs in through the real login route.
"""
import json
import uuid

import pytest
from app.api.v1.preview import router as preview_router
from app.api.v1.router import router as full_router
from app.core.security import create_access_token
from app.models.business import Business
from app.models.security import Role, Tenant, UserRole, UserSession
from app.models.user import User
from app.security.containment import grant_platform_membership
from sqlalchemy import delete, func, select, update

from tests.unit.backend.preview_env import start_preview
from tests.unit.backend.test_tenant_containment import _walk

BUSINESS = {"name": "Synthetic Co"}


@pytest.fixture
def preview(tmp_path, monkeypatch):
    env = start_preview(tmp_path, monkeypatch)
    yield env
    env.engine.dispose()


def _businesses(preview) -> int:
    with preview.session() as db:
        return db.scalar(select(func.count()).select_from(Business))


def _run(preview, statement):
    with preview.session() as db:
        db.execute(statement)
        db.commit()


def test_owner_reads_and_writes_in_the_pinned_tenant_whatever_its_slug(preview):
    created = preview.client.post("/api/v1/businesses", json=BUSINESS)
    assert created.status_code == 201, created.text
    assert preview.client.get("/api/v1/businesses").status_code == 200
    assert _businesses(preview) == 1


def test_owner_passes_the_platform_only_check(preview):
    assert preview.client.get("/api/v1/administration/settings").status_code != 403


def test_without_the_membership_row_the_live_session_is_refused(preview):
    _run(preview, delete(UserRole))
    assert preview.client.post("/api/v1/businesses", json=BUSINESS).status_code == 401
    assert _businesses(preview) == 0


def test_a_second_tenant_closes_the_preview(preview):
    with preview.session() as db:
        db.add(Tenant(name="Second", slug="default-tenant"))
        db.commit()
    assert preview.client.get("/api/v1/businesses").status_code == 401


@pytest.mark.parametrize("content_type", [
    "application/json", "application/vnd.synthetic+json", "text/plain", "APPLICATION/JSON; x=form",
    "application/json; boundary=form", None,
])
def test_a_foreign_tenant_in_the_body_writes_nothing(preview, content_type):
    headers = {"content-type": content_type} if content_type else {}
    response = preview.client.post("/api/v1/businesses", headers=headers,
                                   content=json.dumps({**BUSINESS, "tenant_id": str(uuid.uuid4())}))
    assert response.status_code == 403, response.text
    assert _businesses(preview) == 0


@pytest.mark.parametrize("kwargs", [
    {"headers": {"x-tenant-id": str(uuid.uuid4())}},
    {"params": {"tenant_id": str(uuid.uuid4())}},
])
def test_a_foreign_tenant_in_header_or_query_is_refused(preview, kwargs):
    assert preview.client.get("/api/v1/businesses", **kwargs).status_code == 403


def test_another_member_of_the_tenant_cannot_use_a_plain_token(preview):
    with preview.session() as db:
        other = User(email="admin@example.com", full_name="Other", role="ADMIN", password_hash="unused")
        role = Role(name="ADMIN", description="Synthetic")
        db.add_all([other, role])
        db.commit()
        db.add(UserRole(user_id=other.id, tenant_id=preview.tenant, role_id=role.id))
        db.commit()
        token = create_access_token({"sub": str(other.id), "type": "access", "tenant_id": str(preview.tenant)})
    response = preview.client.get("/api/v1/businesses", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_an_owner_token_without_a_session_is_refused(preview):
    token = create_access_token({"sub": str(preview.owner), "type": "access", "tenant_id": str(preview.tenant),
                                 "jti": str(uuid.uuid4())})
    assert preview.client.get("/api/v1/businesses",
                              headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_a_session_without_mfa_is_refused(preview):
    _run(preview, update(UserSession).values(is_mfa_authenticated=False))
    assert preview.client.get("/api/v1/businesses").status_code == 401


@pytest.mark.parametrize("path", ["/api/v1/auth/logout", "/api/v1/security/sessions/revoke-all"])
def test_logout_and_revocation_end_access(preview, path):
    assert preview.client.get("/api/v1/businesses").status_code == 200
    ended = preview.client.post(path, json={})
    assert ended.status_code == 200, ended.text
    assert preview.client.post("/api/v1/businesses", json=BUSINESS).status_code == 401
    assert _businesses(preview) == 0


def _paths(router):
    paths = {(method, path) for path, route in _walk(router.routes) for method in route.methods}
    assert len(paths) > 100  # an empty list would pass the checks below without looking at anything
    return paths


def test_the_preview_mounts_every_route_under_the_same_path_as_the_full_app():
    """A path that differs would slip past the containment lists, which are written against the full app."""
    assert _paths(preview_router) - _paths(full_router) == set()


def test_the_preview_mounts_no_webhook():
    assert [path for _, path in _paths(preview_router) if "webhook" in path] == []


def test_the_membership_script_cannot_add_a_second_tenant_to_a_preview(preview):
    with preview.session() as db:
        with pytest.raises(ValueError):
            grant_platform_membership(db, db.get(User, preview.owner), "OWNER")
        assert db.scalars(select(Tenant.slug)).all() == ["north-synthetic"]
