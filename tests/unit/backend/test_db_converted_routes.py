"""Regression tests for routes converted to the synchronous session model (Phase 15.2B-1).

Before this phase these routes returned HTTP 500 (async database API awaited on a synchronous Session,
or a missing attribute). Each test uses a real authenticated request against the application's test
database. The default-deny credential gate is active, as in every module.
"""
import uuid

import pytest
from app.api.deps import get_db
from app.core.database import SessionLocal
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.user import User
from platform_membership import join_platform
from fastapi.testclient import TestClient

client = TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def _real_db_dependency():
    """Other modules may leave a dependency override behind; these tests need the real session."""
    saved = dict(app.dependency_overrides)
    app.dependency_overrides.pop(get_db, None)
    try:
        yield
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(saved)


@pytest.fixture
def auth_headers():
    db = SessionLocal()
    try:
        user = User(
            email=f"converted-{uuid.uuid4().hex[:10]}@example.com",
            password_hash=hash_password("not-used-in-these-tests-1234"),
            full_name="Converted Routes",
            role="OWNER",
            is_active=True,
            is_verified=True,
        )
        db.add(user)
        db.commit()
        join_platform(db, user)
        user_id = user.id
    finally:
        db.close()
    token = create_access_token({"sub": str(user_id), "role": "OWNER"})
    yield {"Authorization": f"Bearer {token}"}
    db = SessionLocal()
    try:
        db.query(User).filter(User.id == user_id).delete()
        db.commit()
    finally:
        db.close()


# ---------------------------------------------------------------- previously failing (500) GET routes
_STAGE3_SIGNATURE = "Stage 3 defect (service signature / missing method), not an async-sync issue"
_STAGE1_FIXED = [
    "/api/v1/projects",
    "/api/v1/support/incidents",
]
_STAGE3_OPEN = [
    pytest.param(p, marks=pytest.mark.xfail(strict=True, reason=_STAGE3_SIGNATURE))
    for p in [
        "/api/v1/support/requests",
        "/api/v1/support/warranties",
        "/api/v1/support/maintenance-plans",
        "/api/v1/support/work-orders",
        "/api/v1/support/knowledge-articles",
        "/api/v1/support/opportunities",
    ]
]


@pytest.mark.parametrize("path", _STAGE1_FIXED + _STAGE3_OPEN)
def test_converted_list_routes_return_200(path, auth_headers):
    response = client.get(path, headers=auth_headers)
    assert response.status_code == 200, response.text
    assert response.json() is not None


def test_project_detail_missing_returns_404_not_500(auth_headers):
    response = client.get(f"/api/v1/projects/{uuid.uuid4()}", headers=auth_headers)
    assert response.status_code == 404, response.text


def test_project_agent_missing_project_returns_404_before_any_agent_call(auth_headers):
    """The database read runs in a worker thread; the 404 comes from that read, not from the agent."""
    response = client.post(f"/api/v1/projects/{uuid.uuid4()}/run-agent", headers=auth_headers)
    # The application's exception handler returns a generic 404 body; the status is what matters here.
    assert response.status_code == 404, response.text


# ---------------------------------------------------------------- authentication still enforced
@pytest.mark.parametrize("path", ["/api/v1/projects", "/api/v1/support/requests"])
def test_converted_routes_still_require_a_token(path):
    assert client.get(path).status_code == 401


# ---------------------------------------------------------------- file upload (read changed to sync)
@pytest.mark.xfail(strict=True, reason="Stage 2 defect: handler reads current_user.tenant_id, which User does not have (T1)")
def test_file_upload_reads_content_synchronously(auth_headers):
    """The handler reads the spooled upload synchronously. The route is blocked by the tenancy defect (T1)."""
    files = {"file": ("note.txt", b"hello world", "text/plain")}
    response = client.post("/api/v1/files/upload", headers=auth_headers, files=files)
    assert response.status_code != 500, response.text
