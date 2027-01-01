"""Migration 072, text-id models and authorization on a migrated PostgreSQL 16."""

import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from test_pg_concurrency import URL, pg, pytestmark  # noqa: F401

import app.models  # noqa: F401
from app.api.deps import get_db
from app.core.security import create_access_token
from app.main import app as fastapi_app
from app.models.agent import AgentEvent, AgentRun, AIUsage
from app.models.security import Role, Tenant, UserRole
from app.models.user import User
from app.repositories.security import SecurityRepository

BACKEND = Path(__file__).resolve().parents[2] / "backend"


def _alembic(url: str, *args: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND,
        env={**os.environ, "DATABASE_URL": url},
        check=True,
        capture_output=True,
        timeout=150,
    )


def test_072_fills_existing_rows_and_is_reversible(pg):  # noqa: F811
    engine, factory = pg
    url = engine.url.render_as_string(hide_password=False)
    _alembic(url, "downgrade", "071")
    happened = datetime.now(timezone.utc) - timedelta(days=30)
    with factory() as db:
        run = AgentRun(workflow_id="w", task_id="t", agent_run_id="r", agent_name="a")
        db.add(run)
        # Flush, not commit: re-reading the run would load its events, which at 071
        # lack the columns the model selects.
        db.flush()
        run_id = run.id
        db.execute(
            text(
                "INSERT INTO agent_events (id, agent_run_id, event_type, message, payload, "
                "timestamp) VALUES (:id, :run, 'OLD', 'kept', '{}', :at)"
            ),
            {"id": uuid.uuid4(), "run": run_id, "at": happened},
        )
        db.execute(
            text(
                "INSERT INTO ai_usage (id, provider, model, agent_name, created_at) "
                "VALUES (:id, 'p', 'm', 'a', :at)"
            ),
            {"id": uuid.uuid4(), "at": happened},
        )
        db.commit()

    _alembic(url, "upgrade", "head")

    with factory() as db:
        event = db.scalars(select(AgentEvent)).one()
        usage = db.scalars(select(AIUsage)).one()
        assert event.message == "kept"
        assert event.created_at == event.updated_at == event.timestamp == happened
        assert usage.updated_at == usage.created_at == happened

    _alembic(url, "downgrade", "071")
    _alembic(url, "upgrade", "head")
    with factory() as db:
        assert db.execute(text("SELECT count(*) FROM agent_events")).scalar() == 1


def test_text_id_models_read_and_join_by_uuid(pg):  # noqa: F811
    _, factory = pg
    with factory() as db:
        repo = SecurityRepository(db)
        tenant = repo.get_or_create_default_tenant()
        assert isinstance(tenant.id, uuid.UUID)
        assert repo.get_or_create_default_tenant().id == tenant.id
        assert repo.get_tenant_by_id(str(tenant.id)).slug == "default-tenant"
        assert repo.get_tenant_by_id(str(uuid.uuid4())) is None
        user = User(email="ids@example.test", password_hash="x", full_name="I", is_active=True)
        role = Role(name="ADMIN-IDS", description="d")
        db.add_all([user, role])
        db.commit()
        repo.assign_user_role(user.id, role.id, tenant.id)
        assert repo.get_user_roles(user.id) == ["ADMIN-IDS"]
        stored = db.execute(text("SELECT id FROM tenants")).scalar()
        assert stored == str(tenant.id)
    with factory() as db:
        assert db.get(Tenant, uuid.UUID(stored)) is not None


def test_administration_denies_by_default_and_admits_admin(pg):  # noqa: F811
    _, factory = pg
    users = {}
    with factory() as db:
        for role in ("MEMBER", "VIEWER", "ADMIN"):
            users[role] = User(
                email=f"{role.lower()}@example.test",
                password_hash="x",
                full_name=role,
                role=role,
                is_active=True,
            )
        db.add_all(users.values())
        db.commit()
        platform_id = SecurityRepository(db).get_or_create_default_tenant().id
        for name, user in users.items():
            record = db.scalar(select(Role).where(Role.name == name))
            if not record:
                record = Role(name=name, description=name)
                db.add(record)
                db.commit()
            db.add(UserRole(user_id=user.id, role_id=record.id, tenant_id=platform_id))
        db.commit()
        headers = {
            role: {"Authorization": f"Bearer {create_access_token({'sub': str(u.id)})}"}
            for role, u in users.items()
        }

    def request_session():
        with factory() as db:
            yield db

    fastapi_app.dependency_overrides[get_db] = request_session
    try:
        client = TestClient(fastapi_app, raise_server_exceptions=False)
        url = "/api/v1/administration/overview"
        assert client.get(url).status_code == 401
        assert client.get(url, headers=headers["MEMBER"]).status_code == 403
        assert client.get(url, headers=headers["VIEWER"]).status_code == 403
        assert client.get(url, headers=headers["ADMIN"]).status_code == 200
    finally:
        fastapi_app.dependency_overrides.pop(get_db, None)
