"""Preview sign-in: every refusal looks and costs the same, and a code works once.

Runs the real login route against this test's own database. In the PostgreSQL CI job the engine is
redirected to a disposable server, so concurrent reuse is exercised with real row locks too.
"""
import logging
import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pyotp
import pytest
from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import auth_rate_limiter
from app.core.security import hash_password
from app.main import app
from app.models.base import Base
from app.models.security import Role, SecurityEvent, Tenant, UserRole, UserSession
from app.models.user import User
from app.security import preview
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, update
from sqlalchemy.orm import sessionmaker

LOGIN = "/api/v1/auth/login"
OWNER_EMAIL = "owner@example.com"


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'signin.db').as_posix()}",
                           connect_args={"check_same_thread": False, "timeout": 30})
    # Only the tables sign-in touches: creating the whole catalog per test takes minutes.
    tables = [m.__table__ for m in (User, Tenant, Role, UserRole, UserSession, SecurityEvent)]
    Base.metadata.create_all(engine, tables=tables)
    session = sessionmaker(bind=engine, autoflush=False)
    owner, tenant, role = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    password, seed = secrets.token_urlsafe(24), pyotp.random_base32()
    with session() as db:
        db.add_all([
            User(id=owner, email=OWNER_EMAIL, full_name="Synthetic", role="OWNER",
                 password_hash=hash_password(password)),
            Tenant(id=tenant, name="Synthetic", slug=f"synthetic-{tenant.hex[:8]}"),
            Role(id=role, name="OWNER", description="Synthetic"),
        ])
        db.commit()
        db.add(UserRole(user_id=owner, tenant_id=tenant, role_id=role))
        db.commit()

    def override():
        with session() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, override)
    for name, value in (("north_preview", True), ("north_owner_id", owner),
                        ("north_tenant_id", tenant), ("north_totp_secret", seed), ("rate_limit_enabled", True)):
        monkeypatch.setattr(settings, name, value)

    moment = datetime.now(timezone.utc)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    monkeypatch.setattr(preview, "datetime", Frozen)
    auth_rate_limiter.limiter.clear()
    client = TestClient(app, raise_server_exceptions=False)
    totp = pyotp.TOTP(seed)

    class Env:
        def login(self, email=OWNER_EMAIL, pw=password, otp=None, reset=True):
            if reset:
                auth_rate_limiter.limiter.clear()
            return client.post(LOGIN, json={"email": email, "password": pw,
                                            "otp": totp.at(moment) if otp is None else otp})

        def sql(self, statement):
            with session() as db:
                db.execute(statement)
                db.commit()

    Env.engine, Env.password, Env.seed, Env.moment, Env.totp = engine, password, seed, moment, totp
    yield Env()
    auth_rate_limiter.limiter.clear()
    engine.dispose()


def _visible(response):
    """Everything a caller can observe, apart from the per-request id."""
    error = dict(response.json()["error"])
    error.pop("request_id")
    headers = sorted(k for k in response.headers if k != "x-request-id")
    return response.status_code, error, headers


def _wrong_code(env):
    valid = env.totp.at(env.moment)
    return str((int(valid) + 1) % 1_000_000).zfill(6)


REFUSALS = {
    "incorrect password": lambda env: env.login(pw="x" * 24),
    "incorrect code": lambda env: env.login(otp=_wrong_code(env)),
    "incorrect password and code": lambda env: env.login(pw="x" * 24, otp=_wrong_code(env)),
    "missing code": lambda env: env.login(otp=""),
    "expired code": lambda env: env.login(otp=env.totp.at(env.moment - timedelta(seconds=90))),
    "unknown user": lambda env: env.login(email="nobody@example.com"),
    "inactive user": lambda env: (env.sql(update(User).values(is_active=False)), env.login())[1],
    "inactive user, incorrect password": lambda env: (
        env.sql(update(User).values(is_active=False)), env.login(pw="x" * 24))[1],
}
EXPECTED = (401, {"code": "AUTH_REQUIRED", "message": "Invalid sign-in details"})


@pytest.mark.parametrize("case", REFUSALS)
def test_every_refusal_looks_the_same(env, case):
    response = REFUSALS[case](env)
    assert _visible(response)[:2] == EXPECTED
    assert _visible(response) == _visible(env.login(email="someone-else@example.com"))


def test_every_refusal_does_the_same_work(env, monkeypatch):
    hashes, statements = [], []
    real = preview.verify_password
    monkeypatch.setattr(preview, "verify_password", lambda *a: hashes.append(1) or real(*a))
    event.listen(env.engine, "before_cursor_execute",
                 lambda c, cur, statement, *a: statements.append(statement.split()[0]))
    work = {}
    for case, attempt in REFUSALS.items():
        env.sql(update(User).values(is_active="inactive" not in case))
        if "inactive" in case:
            attempt = lambda e, pw=None, c=case: e.login(pw="x" * 24) if "password" in c else e.login()
        hashes.clear()
        statements.clear()
        assert attempt(env).status_code == 401
        work[case] = (len(hashes), statements.count("SELECT"))
    assert len(set(work.values())) == 1, work
    assert next(iter(work.values()))[0] == 1


def test_successful_sign_in_then_the_code_cannot_be_reused(env):
    first = env.login()
    assert first.status_code == 200
    assert first.json()["data"]["token"]["access_token"]
    assert _visible(env.login())[:2] == EXPECTED


def test_concurrent_use_of_one_code_signs_in_once(env, monkeypatch):
    # The throttle would otherwise answer some of the racing requests before the replay check does.
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: env.login(reset=False), range(8)))
    assert sorted(r.status_code for r in results) == [200] + [401] * 7
    assert {_visible(r)[1]["message"] for r in results if r.status_code == 401} == {"Invalid sign-in details"}


@pytest.mark.parametrize("email", [OWNER_EMAIL, "nobody@example.com"])
def test_rate_limit_still_applies_alike(env, email):
    auth_rate_limiter.limiter.clear()
    codes = [env.login(email=email, pw="x" * 24, reset=False).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]


def test_nothing_secret_is_logged(env, caplog):
    caplog.set_level(logging.DEBUG)
    env.login(pw="wrong-password-value-123456")
    env.login(otp=_wrong_code(env))
    token = env.login().json()["data"]["token"]["access_token"]
    for secret in (env.password, "wrong-password-value-123456", env.seed, token,
                   env.totp.at(env.moment), _wrong_code(env)):
        assert secret not in "\n".join(
            r.getMessage() for r in caplog.records if not r.name.startswith("sqlalchemy"))
