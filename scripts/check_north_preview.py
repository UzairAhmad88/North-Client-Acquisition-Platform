"""Offline preview smoke and memory measurement. Run as a fresh Python process only."""

import logging
import os
from pathlib import Path
import secrets
import sys
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pyotp
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, update


def peak_mib() -> float:
    if sys.platform == "win32":
        import ctypes as ct
        from ctypes.wintypes import HANDLE

        get_process = ct.windll.kernel32.GetCurrentProcess
        get_process.restype = HANDLE
        counts = (ct.c_size_t * 11)()
        if not ct.windll.psapi.GetProcessMemoryInfo(
            HANDLE(get_process()), ct.byref(counts), ct.sizeof(counts)
        ):
            raise ct.WinError()
        return counts[1] / (1024 ** 2)
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 ** 2 if sys.platform == "darwin" else 1024)


def through_proxy(app, root, key, origin, payload, seed):
    """Run the actual TypeScript handler against a single loopback Uvicorn worker."""
    import json
    import socket
    import subprocess
    import threading
    import time
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(
        app, workers=1, limit_concurrency=12, access_log=False, proxy_headers=False,
        log_config=None, host="127.0.0.1", port=0,
    ))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            if time.time() % 30 > 25:
                time.sleep(30 - time.time() % 30 + 0.1)
            payload["otp"] = pyotp.TOTP(seed).now()
            stdin = json.dumps(dict(port=port, origin=origin, key=key, login=payload))
            env = {k: v for k, v in os.environ.items() if k.upper() in {
                "PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "USERPROFILE",
            }}
            result = subprocess.run(
                ["node", "--experimental-strip-types", "tests/integration/preview_session.mjs"],
                cwd=root, env=env, input=stdin, text=True, capture_output=True, timeout=35,
            )
            assert result.returncode == 0, "Preview proxy integration failed"
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    print("PASS TypeScript proxy to loopback Uvicorn login, cookie, four modules and revocation")


def run(folder, fixture=None):
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root / "backend"), str(root)]
    logging.disable(logging.CRITICAL)
    origin = "https://clientacquisitionplatform-synthetic.vercel.app"
    host = "ep-synthetic-pooler.example.neon.tech"
    owner, tenant = uuid.uuid4(), uuid.uuid4()
    seed = pyotp.random_base32()
    key = secrets.token_urlsafe(36)
    os.environ.update(
        APP_ENV="production", NORTH_PREVIEW="true", UZAII_ENV_FILE=str(Path(folder) / "missing"),
        NORTH_OWNER_ID=str(owner), NORTH_TENANT_ID=str(tenant), NORTH_TOTP_SECRET=seed,
        NORTH_PROXY_KEY=key, NORTH_DB_HOST=host, SECRET_KEY=secrets.token_urlsafe(36),
        DATABASE_URL=f"postgresql://north_app:{secrets.token_hex()}@{host}/neondb"
                     "?sslmode=verify-full&sslrootcert=system&channel_binding=require",
        DEBUG="false", RATE_LIMIT_ENABLED="true", TRUSTED_PROXY_HOPS="0",
        REAL_SEND="false", AI_ENABLED="false", REGISTRATION_ENABLED="false",
        DISCOVERY_ENABLED="false", OUTREACH_ENABLED="false", MESSAGING_ENABLED="false",
        WORKERS_ENABLED="false", CORS_ORIGINS=origin,
    )
    if fixture is None:
        engine = create_engine("sqlite:///" + str(Path(folder) / "smoke.db"))
        with patch("sqlalchemy.create_engine", return_value=engine) as factory:
            from app.main import app
            from app.core.database import SessionLocal
            from app.core.config import settings
    else:
        factory, provision, load_test = fixture
        from app.main import app
        from app.core.config import settings
    opts = factory.call_args.kwargs
    assert opts["pool_size"] == 2 and opts["max_overflow"] == 1
    assert opts["hide_parameters"] and opts["connect_args"]["prepare_threshold"] is None

    from app.core.db_urls import guard_migration_target
    direct = host.replace("-pooler", "")
    target = settings.database_url.replace(host, direct).replace("north_app", "neondb_owner")
    target = target.replace("postgresql:", "postgresql+psycopg:")
    guard_migration_target(target, direct)
    for url, pin in [(target, ""), (target, "different.invalid"), (target.replace(direct, host), host),
                     (target.replace("verify-full", "disable"), direct), (target + "&host=other", direct)]:
        try:
            guard_migration_target(url, pin)
        except RuntimeError:
            continue
        raise AssertionError("unexpected migration target accepted")

    from app.core.security import hash_password
    from app.models.base import Base
    from app.models.security import Tenant, Role, UserRole, UserSession
    from app.models.user import User

    for invalid in (dict(north_db_host="other.invalid"), dict(cors_origins=["*"]),
                    dict(database_url="sqlite://"), dict(registration_enabled=True),
                    dict(north_totp_secret=""), dict(real_send=True), dict(ai_enabled=True)):
        try:
            settings.model_copy(update=invalid).validate_production_safety()
        except RuntimeError:
            continue
        raise AssertionError("preview guard did not reject " + next(iter(invalid)))

    print("Registered tables", len(Base.metadata.tables), "startup peak MiB", round(peak_mib(), 1))
    if fixture is None:
        Base.metadata.create_all(engine)
    else:
        SessionLocal = provision(Base)
    password = secrets.token_urlsafe(24)
    email = "owner@example.com"
    role = uuid.uuid4()
    with SessionLocal() as db:
        db.add_all([
            User(id=owner, email=email, full_name="Synthetic Owner", role="OWNER",
                 password_hash=hash_password(password)),
            Tenant(id=tenant, name="Synthetic", slug="north-synthetic"),
            Role(id=role, name="OWNER", description="Synthetic only"),
        ])
        db.commit()

    with TestClient(app, raise_server_exceptions=False) as c:
        def check(expected, method, path, **kwargs):
            result = c.request(method, path, **kwargs)
            if result.status_code != expected:
                raise AssertionError(f"{method} {path.split('?')[0]} expected {expected} got {result.status_code}")
            return result

        check(200, "GET", "/health/live")
        check(404, "GET", "/api/v1/auth/me")
        c.headers.update({"x-north-preview": key, "origin": origin})
        for path in ("/docs", "/redoc", "/openapi.json"):
            check(404, "GET", path)
        check(200, "GET", "/health/ready")
        check(401, "GET", "/api/v1/auth/me")
        check(401, "GET", "/api/v1/auth/me", headers={"authorization": "Bearer invalid"})
        preflight = {"access-control-request-method": "POST", "access-control-request-headers": "authorization"}
        result = check(200, "OPTIONS", "/api/v1/auth/login", headers=preflight)
        assert result.headers.get("access-control-allow-origin") == origin
        check(403, "OPTIONS", "/api/v1/auth/login", headers={**preflight, "origin": "https://foreign.invalid"})
        check(403, "POST", "/api/v1/security/users/invite")
        check(403, "POST", "/api/v1/security/api-keys")
        payload = dict(email=email, password=password)
        check(403, "POST", "/api/v1/auth/register", json={**payload, "full_name": "Synthetic"})
        login = "/api/v1/auth/login"
        check(401, "POST", login, json={**payload, "password": secrets.token_urlsafe(21)})
        check(401, "POST", login, json={**payload, "otp": pyotp.TOTP(seed).now()})
        with SessionLocal() as db:
            db.add(UserRole(user_id=owner, tenant_id=tenant, role_id=role))
            db.commit()
        check(401, "POST", login, json=payload)
        moment = datetime.now(timezone.utc)
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment

        with patch("app.security.preview.datetime", Frozen):
            payload["otp"] = pyotp.TOTP(seed).at(moment)
            result = check(200, "POST", login, json=payload)
            check(401, "POST", login, json=payload)
        token = result.json()["data"]["token"]
        assert token["expires_in"] == 1800
        c.headers.update({"authorization": "Bearer " + token["access_token"]})
        check(200, "GET", "/api/v1/auth/me")
        check(403, "GET", "/api/v1/auth/me", headers={"x-tenant-id": str(uuid.uuid4())})
        with SessionLocal() as db:
            extra = Tenant(name="Isolation probe", slug="second-synthetic")
            db.add(extra)
            db.commit()
            check(401, "GET", "/api/v1/auth/me")
            db.delete(extra)
            db.commit()
        check(200, "GET", "/api/v1/auth/me")
        check(200, "GET", "/api/v1/dashboard/summary")
        # Tenant containment inside the preview profile.
        for path in ("businesses", "contacts", "leads"):
            check(200, "GET", "/api/v1/" + path)
        foreign = '{"name": "x", "tenant_id": "%s"}' % uuid.uuid4()
        for content_type in ("application/json", "application/vnd.x+json", "text/plain"):
            check(403, "POST", "/api/v1/businesses", content=foreign, headers={"content-type": content_type})
        check(403, "GET", "/api/v1/businesses?tenant_id=" + str(uuid.uuid4()))
        check(404, "POST", "/api/v1/webhooks/synthetic", json={})
        # The restricted preview role may not read the support tables; either way the route is matched.
        check(200 if fixture is None else 503, "GET", "/api/v1/support/incidents")
        for endpoint in (
            "ai-factory/copilot/query", "engineering-factory/copilot/query",
            "customer-experience/copilot", "revenue/copilot", "ai-factory/inference/predict",
            "engineering-factory/pull-requests/test/ai-review", "customer-experience/churn/predict",
        ):
            response = check(503, "POST", "/api/v1/" + endpoint, json={})
            assert response.json()["error"]["code"] == "AI_UNAVAILABLE"
        for operation in ("run", "run-agent"):
            check(503, "POST", f"/api/v1/research/jobs/{uuid.uuid4()}/{operation}")
        paths = ["/api/v1/" + module + "/overview" for module in (
            "ai-factory", "engineering-factory", "customer-experience", "revenue"
        )]
        paths.extend(["/api/v1/auth/me", "/health/ready"])
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda p: check(200, "GET", p), paths * 10))
        check(200, "POST", "/api/v1/auth/logout")
        check(401, "GET", "/api/v1/auth/me")
        with SessionLocal() as db:
            assert db.query(UserSession).one().is_revoked
            db.execute(update(UserSession).values(is_revoked=False, expires_at=moment - timedelta(seconds=1)))
            db.commit()
        check(401, "GET", "/api/v1/auth/me")
    if fixture or "--with-proxy" in sys.argv:
        with SessionLocal() as db:
            db.execute(update(User).where(User.id == owner).values(last_login_at=None))
            db.commit()
        if fixture:
            load_test(app, origin, key, payload, seed)
        else:
            through_proxy(app, root, key, origin, payload, seed)
    print("PASS preview guards, health, CORS, login, MFA, replay, tenant, four modules, logout, expiry")
    print("Peak MiB after 60 requests with concurrency 3", round(peak_mib(), 1))


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run with assertions enabled.")
    with tempfile.TemporaryDirectory(prefix="north-preview-") as folder:
        try:
            run(folder)
        except Exception as exc:
            import traceback
            frames = traceback.extract_tb(exc.__traceback__)
            print(type(exc).__name__, [(Path(f.filename).name, f.lineno) for f in frames[-6:]])
            if isinstance(exc, AssertionError) and " expected " in str(exc):
                print(str(exc))
            sys.exit(1)
