"""Login/registration rate limiting (Phase 15.1): enforcement, reset, no lockout, no enumeration."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.api.deps import get_db
from app.core.config import settings
from app.core.rate_limit import AuthRateLimiter, SlidingWindowLimiter, auth_rate_limiter, client_ip
from app.main import app
from app.models.base import Base
from app.models.user import User

_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
_Session = sessionmaker(bind=_engine, autoflush=False, autocommit=False)
client = TestClient(app)

EMAIL = "limited.user@example.com"
PASSWORD = "Correct-Horse-9"


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def _override_db():
    db = _Session()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def clock(monkeypatch):
    c = FakeClock()
    monkeypatch.setattr(auth_rate_limiter, "limiter", SlidingWindowLimiter(clock=c))
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "registration_enabled", True)
    monkeypatch.setattr(settings, "trusted_proxy_hops", 0)
    monkeypatch.setattr(settings, "login_rate_limit_ip_attempts", 30)
    monkeypatch.setattr(settings, "login_rate_limit_account_failures", 5)
    monkeypatch.setattr(settings, "login_rate_limit_window_seconds", 300)
    monkeypatch.setattr(settings, "register_rate_limit_attempts", 5)
    monkeypatch.setattr(settings, "register_rate_limit_window_seconds", 3600)
    return c


@pytest.fixture(autouse=True)
def _db():
    app.dependency_overrides[get_db] = _override_db
    Base.metadata.create_all(bind=_engine, tables=[User.__table__])
    yield
    Base.metadata.drop_all(bind=_engine, tables=[User.__table__])
    app.dependency_overrides.pop(get_db, None)


def _register(email=EMAIL, headers=None):
    return client.post("/api/v1/auth/register",
                       json={"email": email, "password": PASSWORD, "full_name": "Limited User"}, headers=headers)


def _login(email=EMAIL, password=PASSWORD, headers=None):
    return client.post("/api/v1/auth/login", json={"email": email, "password": password}, headers=headers)


# ---------- SlidingWindowLimiter ----------
def test_window_counts_expires_and_resets():
    c = FakeClock()
    lim = SlidingWindowLimiter(clock=c)
    assert [lim.hit("k", 10) for _ in range(3)] == [1, 2, 3]
    assert lim.count("k", 10) == 3 and lim.count("other", 10) == 0
    assert lim.retry_after("k", 10, limit=3) >= 1
    c.advance(10.01)
    assert lim.count("k", 10) == 0                       # expires by itself (no permanent state)
    lim.hit("k", 10)
    lim.reset("k")
    assert lim.count("k", 10) == 0


def test_limiter_is_bounded():
    lim = SlidingWindowLimiter(clock=FakeClock(), max_keys=100)
    for i in range(500):
        lim.hit(f"k{i}", 60)
    assert len(lim._events) <= 100


# ---------- client IP resolution ----------
def _req(peer="10.0.0.9", xff=None):
    headers = [(b"x-forwarded-for", xff.encode())] if xff is not None else []
    return Request({"type": "http", "headers": headers, "client": (peer, 1234), "method": "POST", "path": "/"})


def test_forwarded_header_is_ignored_without_trusted_proxy():
    assert client_ip(_req(xff="1.2.3.4"), 0) == "10.0.0.9"


def test_trusted_hops_use_nth_address_from_the_right():
    assert client_ip(_req(xff="6.6.6.6, 203.0.113.7"), 1) == "203.0.113.7"          # left entry is spoofable
    assert client_ip(_req(xff="6.6.6.6, 203.0.113.7, 198.51.100.2"), 2) == "203.0.113.7"


@pytest.mark.parametrize("xff,hops", [("203.0.113.7", 2), ("not-an-ip", 1), ("", 1)])
def test_bad_or_short_forwarded_headers_fall_back_to_peer(xff, hops):
    assert client_ip(_req(xff=xff), hops) == "10.0.0.9"


def test_missing_header_and_missing_client():
    assert client_ip(_req(), 1) == "10.0.0.9"
    r = Request({"type": "http", "headers": [], "client": None, "method": "POST", "path": "/"})
    assert client_ip(r, 0) == "unknown"


# ---------- login ----------
def test_normal_logins_are_not_limited(clock):
    assert _register().status_code == 201
    for _ in range(10):
        assert _login().status_code == 200


def test_failed_logins_are_limited_per_ip_and_email_then_recover(clock):
    assert _register().status_code == 201
    for _ in range(5):
        assert _login(password="wrong-password").status_code == 401
    blocked = _login(password="wrong-password")
    assert blocked.status_code == 429
    body = blocked.json()["error"]
    assert body["code"] == "RATE_LIMITED" and body["request_id"]
    assert int(blocked.headers["Retry-After"]) >= 1
    assert _login().status_code == 429                    # even the right password waits (temporary)
    clock.advance(301)                                    # window passes: NOT a permanent lockout
    assert _login().status_code == 200


def test_successful_login_clears_failure_counter(clock):
    assert _register().status_code == 201
    for _ in range(4):
        assert _login(password="wrong-password").status_code == 401
    assert _login().status_code == 200
    for _ in range(4):
        assert _login(password="wrong-password").status_code == 401      # budget was reset
    assert _login(password="wrong-password").status_code == 401           # 5th failure still allowed
    assert _login(password="wrong-password").status_code == 429


def test_throttling_is_identical_for_unknown_and_existing_emails(clock):
    assert _register().status_code == 201
    seen = {"known": [], "unknown": []}
    for _ in range(7):
        r = _login(email=EMAIL, password="wrong-password")
        seen["known"].append((r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]))
    for _ in range(7):
        r = _login(email="nobody.here@example.com", password="wrong-password")
        seen["unknown"].append((r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]))
    assert seen["known"] == seen["unknown"]
    assert [s[0] for s in seen["known"]] == [401] * 5 + [429] * 2


def test_other_accounts_and_other_ips_are_not_affected(clock):
    assert _register().status_code == 201
    assert _register(email="second.user@example.com").status_code == 201
    for _ in range(6):
        _login(password="wrong-password")
    assert _login().status_code == 429
    assert _login(email="second.user@example.com").status_code == 200      # attacker cannot lock others out


def test_ip_wide_limit(clock, monkeypatch):
    monkeypatch.setattr(settings, "login_rate_limit_ip_attempts", 3)
    for _ in range(3):
        assert _login(email="a@example.com", password="x").status_code == 401
    assert _login(email="b@example.com", password="x").status_code == 429


def test_spoofed_forwarded_header_cannot_evade_limit_without_trusted_proxy(clock):
    for i in range(5):
        _login(password="x", headers={"X-Forwarded-For": f"9.9.9.{i}"})
    assert _login(password="x", headers={"X-Forwarded-For": "8.8.8.8"}).status_code == 429


def test_trusted_proxy_separates_real_clients(clock, monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    for _ in range(6):
        _login(password="x", headers={"X-Forwarded-For": "spoof, 203.0.113.50"})
    assert _login(password="x", headers={"X-Forwarded-For": "spoof, 203.0.113.50"}).status_code == 429
    assert _login(password="x", headers={"X-Forwarded-For": "spoof, 203.0.113.51"}).status_code == 401


def test_rate_limit_can_be_disabled(clock, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    for _ in range(40):
        assert _login(password="x").status_code == 401


# ---------- registration ----------
def test_registration_attempts_are_limited_then_recover(clock):
    for i in range(5):
        assert _register(email=f"user{i}@example.com").status_code == 201
    r = _register(email="user99@example.com")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    clock.advance(3601)
    assert _register(email="user99@example.com").status_code == 201


def test_registration_limit_is_per_ip(clock, monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    for i in range(5):
        assert _register(email=f"a{i}@example.com", headers={"X-Forwarded-For": "x, 203.0.113.1"}).status_code == 201
    assert _register(email="a9@example.com", headers={"X-Forwarded-For": "x, 203.0.113.1"}).status_code == 429
    assert _register(email="b1@example.com", headers={"X-Forwarded-For": "x, 203.0.113.2"}).status_code == 201


def test_policy_object_is_independent_of_global_state(clock):
    mine = AuthRateLimiter(SlidingWindowLimiter(clock=clock))
    req = _req()
    for _ in range(5):
        mine.check_register(req)
    from app.core.exceptions import RateLimitedError
    with pytest.raises(RateLimitedError):
        mine.check_register(req)
