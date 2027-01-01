"""Test helper: a private-preview database with its pinned owner, signed in through the real login route.

The tenant is deliberately not slugged ``default-tenant``: the synthetic preview tenant is not.
"""
import secrets
import uuid

import pyotp
from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import auth_rate_limiter
from app.core.security import hash_password
from app.main import app
from app.models.base import Base
from app.models.business import Business
from app.models.contact import Contact
from app.models.lead import Lead
from app.models.security import Role, SecurityEvent, Tenant, UserRole, UserSession
from app.models.user import User
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

OWNER_EMAIL = "owner@example.com"


def start_preview(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'preview.db').as_posix()}",
                           connect_args={"check_same_thread": False, "timeout": 30})
    models = (User, Tenant, Role, UserRole, UserSession, SecurityEvent, Business, Contact, Lead)
    Base.metadata.create_all(engine, tables=[m.__table__ for m in models])
    session = sessionmaker(bind=engine, autoflush=False)
    owner, tenant, role = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    password, seed = secrets.token_urlsafe(24), pyotp.random_base32()
    with session() as db:
        db.add_all([
            User(id=owner, email=OWNER_EMAIL, full_name="Synthetic", role="OWNER",
                 password_hash=hash_password(password)),
            Tenant(id=tenant, name="Synthetic", slug="north-synthetic"),
            Role(id=role, name="OWNER", description="Synthetic"),
        ])
        db.commit()
        db.add(UserRole(user_id=owner, tenant_id=tenant, role_id=role))
        db.commit()

    def override():
        with session() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, override)
    for name, value in (("north_preview", True), ("north_owner_id", owner), ("north_tenant_id", tenant),
                        ("north_totp_secret", seed)):
        monkeypatch.setattr(settings, name, value)
    auth_rate_limiter.limiter.clear()
    client = TestClient(app, raise_server_exceptions=False)
    signed_in = client.post("/api/v1/auth/login", json={
        "email": OWNER_EMAIL, "password": password, "otp": pyotp.TOTP(seed).now()})
    assert signed_in.status_code == 200, signed_in.text
    token = signed_in.json()["data"]["token"]["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"

    class Preview:
        pass

    preview = Preview()
    preview.client, preview.session, preview.engine = client, session, engine
    preview.owner, preview.tenant, preview.token = owner, tenant, token
    return preview
