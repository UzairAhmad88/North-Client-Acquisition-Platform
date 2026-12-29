"""Behavioural tests for the database session lifecycle (Phase 15.2B-1).

These tests exercise real code paths: the request dependency, the context manager used outside
requests, dependency overrides, and an end-to-end failed request that must roll back uncommitted work.
"""

import pytest
from app.api import deps
from app.core import database
from app.core.database import get_db, session_scope
from app.models.base import Base
from app.models.user import User
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool


class _FakeSession:
    def __init__(self, log):
        self.log = log
        self.closed = False
        self.rolled_back = 0
        self.committed = 0

    def rollback(self):
        self.rolled_back += 1

    def commit(self):
        self.committed += 1

    def close(self):
        self.closed = True
        self.log.append(self)


@pytest.fixture
def fake_sessions(monkeypatch):
    log = []
    monkeypatch.setattr(database, "SessionLocal", lambda: _FakeSession(log))
    return log


# ---------------------------------------------------------------- single dependency
def test_there_is_one_request_session_dependency():
    assert deps.get_db is database.get_db


def test_request_dependency_closes_session_on_success(fake_sessions):
    gen = get_db()
    session = next(gen)
    with pytest.raises(StopIteration):
        next(gen)
    assert session.closed is True
    assert session.rolled_back == 0


def test_request_dependency_rolls_back_and_closes_on_exception(fake_sessions):
    gen = get_db()
    session = next(gen)
    with pytest.raises(RuntimeError, match="boom"):
        gen.throw(RuntimeError("boom"))
    assert session.rolled_back == 1
    assert session.closed is True


def test_each_request_gets_its_own_session(fake_sessions):
    first = next(get_db())
    second = next(get_db())
    assert first is not second


# ---------------------------------------------------------------- session_scope (non-request code)
def test_session_scope_commits_on_success(fake_sessions):
    with session_scope() as session:
        pass
    assert session.committed == 1
    assert session.rolled_back == 0
    assert session.closed is True


def test_session_scope_rolls_back_and_reraises(fake_sessions):
    with pytest.raises(ValueError), session_scope() as session:
        raise ValueError("bad input")
    assert session.committed == 0
    assert session.rolled_back == 1
    assert session.closed is True


# ---------------------------------------------------------------- dependency override
def test_dependency_override_replaces_the_session_for_a_route():
    probe = FastAPI()
    seen = {}

    def fake_dep():
        yield "override-session"

    @probe.get("/probe")
    def route(db=Depends(get_db)):  # noqa: B008  # noqa: B008
        seen["db"] = db
        return {"ok": True}

    probe.dependency_overrides[get_db] = fake_dep
    assert TestClient(probe).get("/probe").status_code == 200
    assert seen["db"] == "override-session"


# ---------------------------------------------------------------- end-to-end rollback (real SQLite)
@pytest.fixture
def real_sqlite(monkeypatch, tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'lifecycle.db'}",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine, tables=[User.__table__])
    monkeypatch.setattr(database, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    yield engine
    engine.dispose()


def test_failed_request_leaves_no_partial_write(real_sqlite):
    probe = FastAPI()

    @probe.post("/write-then-fail")
    def write_then_fail(db: Session = Depends(get_db)):  # noqa: B008  # noqa: B008
        db.add(User(email="partial@example.com", password_hash="x", full_name="Partial", role="MEMBER"))
        db.flush()  # written to the transaction but never committed
        raise RuntimeError("failure after flush")

    client = TestClient(probe, raise_server_exceptions=False)
    assert client.post("/write-then-fail").status_code == 500

    with Session(real_sqlite) as check:
        count = check.execute(select(func.count()).select_from(User)).scalar_one()
    assert count == 0


def test_successful_request_without_commit_is_rolled_back_on_close(real_sqlite):
    """Work that a route forgot to commit is not persisted (session close discards it)."""
    probe = FastAPI()

    @probe.post("/write-no-commit")
    def write_no_commit(db: Session = Depends(get_db)):  # noqa: B008  # noqa: B008
        db.add(User(email="nocommit@example.com", password_hash="x", full_name="No Commit", role="MEMBER"))
        db.flush()
        return {"ok": True}

    assert TestClient(probe).post("/write-no-commit").status_code == 200
    with Session(real_sqlite) as check:
        count = check.execute(select(func.count()).select_from(User)).scalar_one()
    assert count == 0


# ---------------------------------------------------------------- application shutdown
def test_application_shutdown_disposes_the_engine(monkeypatch):
    from app.main import app

    calls = []
    monkeypatch.setattr(database.engine, "dispose", lambda *a, **k: calls.append(True))
    with TestClient(app):
        pass
    assert calls == [True]
