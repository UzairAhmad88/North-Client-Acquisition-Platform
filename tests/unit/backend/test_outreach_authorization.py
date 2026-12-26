"""Phase 13.8 — Authorization enforcement tests for outreach approve/send routes.

This deliberately builds a minimal standalone FastAPI app mounting only the
outreach router, instead of importing the full `app.main` (which mounts
~250 domain routers). Two independent, pre-existing issues made that
impractical for a clean, network-free test:

1. backend/app/core/config.py resolves its `.env` file relative to the
   current working directory, not to the config module's own location. When
   pytest runs from the repo root (as it does for this whole suite), that
   means `Settings()` cannot find backend/.env and silently falls back to
   its field defaults -- including a fake localhost:5432 DATABASE_URL -- so
   `app.core.database`'s primary connection attempt fails and it falls back
   to a local SQLite file. This explains why every existing TestClient-based
   test in this suite (e.g. test_auth.py) has, in practice, never actually
   reached Neon when run via pytest, despite importing app.main.
2. Several API route modules under backend/app/api/v1 (e.g.
   autonomous_data_knowledge_os.py) import their dependencies as
   `backend.app....` (an absolute import rooted at the repo root) while the
   rest of the codebase uses `app....` (rooted at backend/). When both
   `backend/` and the repo root are on sys.path at once -- which is exactly
   the Dockerfile's PYTHONPATH=/app/backend:/app, and exactly how pytest
   ends up running here -- Python imports and executes some model modules
   twice under two different module names, registering their SQLAlchemy
   tables onto the same shared Base.metadata twice and causing
   `Base.metadata.create_all()` to fail with "index ... already exists" as
   soon as `app.main` (which imports every router) is imported. This is a
   second, separate pre-existing defect from the security_events collision
   this phase was scoped to fix; it is out of this phase's explicit scope to
   resolve across every affected router file, so this test avoids it by not
   importing app.main at all.

Forcing DATABASE_URL to an in-memory SQLite URL before any app.* import, and
mounting only the outreach router, means this file makes no network call of
any kind (not even the accidental localhost:5432 attempt from issue 1) and
does not trip issue 2. Request-handling data lives entirely in a second,
separate isolated in-memory SQLite database via FastAPI dependency
overrides, the same pattern test_auth.py already uses.
"""

import os
import sys
import uuid
from pathlib import Path

import pytest

root_dir = Path(__file__).resolve().parent.parent.parent.parent
backend_dir = root_dir / "backend"
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))
if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))

# Force app.core.database's own module-level engine to an isolated in-memory
# SQLite database *before* app.main is imported, so this test never attempts
# a Neon connection and never falls back to the shared on-disk uzaii.db file
# (whose accumulated state from other runs is not this test's concern).
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("APP_ENV", "development")

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db
from app.api.v1 import outreach as outreach_router_module
from app.core.exceptions import AppError
from app.models.base import Base
from app.models.business import Business
from app.models.lead import Lead
from app.repositories.outreach import OutreachDraftRepository

# A minimal app mounting only the outreach router -- not app.main's full
# ~250-router app -- see module docstring for why.
app = FastAPI()
app.include_router(outreach_router_module.router, prefix="/api/v1")


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message}})

TEST_DATABASE_URL = "sqlite:///:memory:"
engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def setup_db():
    app.dependency_overrides[get_db] = override_get_db
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)
    app.dependency_overrides.pop(get_db, None)


client = TestClient(app)


def _make_draft():
    db = TestingSessionLocal()
    try:
        biz = Business(name="Theta LLC", normalized_name="theta llc", email="contact@theta.com")
        db.add(biz)
        db.commit()
        lead = Lead(title="Theta Lead", business_id=biz.id)
        db.add(lead)
        db.commit()
        draft = OutreachDraftRepository.create_draft(
            db,
            {
                "lead_id": lead.id,
                "business_id": biz.id,
                "channel": "EMAIL",
                "subject": "Hello Theta",
                "body": "Theta body.",
                "version": 1,
                "approval_status": "PENDING_APPROVAL",
            },
        )
        return draft.id
    finally:
        db.close()


def test_unauthorized_request_cannot_approve_draft():
    draft_id = _make_draft()
    response = client.post(f"/api/v1/outreach/drafts/{draft_id}/approve")
    assert response.status_code == 401


def test_unauthorized_request_cannot_reject_draft():
    draft_id = _make_draft()
    response = client.post(f"/api/v1/outreach/drafts/{draft_id}/reject", json={"reason": "test"})
    assert response.status_code == 401


def test_unauthorized_request_cannot_send_draft():
    draft_id = _make_draft()
    response = client.post(f"/api/v1/outreach/drafts/{draft_id}/send")
    assert response.status_code == 401


def test_invalid_bearer_token_cannot_approve_or_send():
    draft_id = _make_draft()
    headers = {"Authorization": "Bearer not-a-real-token"}
    approve_resp = client.post(f"/api/v1/outreach/drafts/{draft_id}/approve", headers=headers)
    send_resp = client.post(f"/api/v1/outreach/drafts/{draft_id}/send", headers=headers)
    assert approve_resp.status_code == 401
    assert send_resp.status_code == 401


def test_nonexistent_random_draft_still_requires_auth_first():
    """Even a bogus draft id must fail on auth before any DRAFT_NOT_FOUND logic runs."""
    random_id = uuid.uuid4()
    response = client.post(f"/api/v1/outreach/drafts/{random_id}/send")
    assert response.status_code == 401
