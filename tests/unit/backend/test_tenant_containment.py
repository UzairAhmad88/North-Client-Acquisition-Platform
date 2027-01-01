"""Temporary tenant containment (no schema change).

Most tables have no tenant column, so their records cannot be owned by a tenant. Until they can, every
API route that serves data is limited to explicit members of the platform tenant. This is containment,
not tenant isolation: inside the platform tenant records are shared.
"""

import hashlib
import hmac
import json
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
import sqlalchemy as sa
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.base import Base
from app.models.security import Role, Tenant, UserRole
from app.models.user import User
from app.repositories.security import SecurityRepository
from app.schemas.response import InboundEventRequest

API = settings.api_v1_prefix
client = TestClient(app, raise_server_exceptions=False)

# Routes a signed-in user outside the platform tenant may still reach: their own account and
# sessions, and two static catalogs. Changing this set is a security decision.
OPEN_TO_OTHER_TENANTS = {
    ("GET", "/auth/me"),
    ("GET", "/security/sessions"),
    ("POST", "/security/sessions/revoke"),
    ("POST", "/security/sessions/revoke-all"),
    ("POST", "/security/mfa/setup"),
    ("POST", "/security/step-up"),
    ("GET", "/security/roles"),
    ("GET", "/security/permissions"),
}
PUBLIC = {("POST", "/auth/login"), ("POST", "/auth/register"), ("POST", "/auth/logout"), ("POST", "/webhooks/{provider}")}


@pytest.fixture(autouse=True)
def _real_dependencies():
    saved = dict(app.dependency_overrides)
    app.dependency_overrides.clear()
    if engine.dialect.name == "sqlite":
        Base.metadata.create_all(bind=engine)
    yield
    app.dependency_overrides.clear()
    app.dependency_overrides.update(saved)


class World:
    def __init__(self):
        with SessionLocal() as db:
            self.platform = str(SecurityRepository(db).get_or_create_default_tenant().id)
            self.a = self._tenant(db, "ACTIVE")
            self.b = self._tenant(db, "ACTIVE")
            self.suspended = self._tenant(db, "SUSPENDED")

    def _tenant(self, db, status):
        tenant = Tenant(name="T", slug=f"ct-{uuid.uuid4().hex[:12]}", status=status, config={})
        db.add(tenant)
        db.commit()
        return str(tenant.id)

    def user(self, *memberships, role="MEMBER", active=True):
        with SessionLocal() as db:
            user = User(email=f"ct-{uuid.uuid4().hex[:12]}@example.com", full_name="Ct", role=role,
                        password_hash=hash_password("not-used-in-these-tests-1234"), is_active=active,
                        is_verified=True)
            db.add(user)
            db.commit()
            for tenant_id, role_name in memberships:
                record = db.scalar(select(Role).where(Role.name == role_name))
                if not record:
                    record = Role(name=role_name, description=role_name)
                    db.add(record)
                    db.commit()
                db.add(UserRole(user_id=user.id, role_id=record.id, tenant_id=uuid.UUID(tenant_id)))
            db.commit()
            return {"Authorization": f"Bearer {create_access_token({'sub': str(user.id)})}"}


@pytest.fixture
def world():
    return World()


# ------------------------------------------------------------------ rows for the unowned tables
def _value(column):
    kind = column.type
    if isinstance(kind, sa.Enum):
        return kind.enums[0]
    try:
        python = kind.python_type
    except NotImplementedError:
        python = str
    if python is str:
        text = uuid.uuid4().hex
        return text[: getattr(kind, "length", None) or 32]
    return {int: 1, float: 1.0, bool: False, Decimal: Decimal("1"), uuid.UUID: uuid.uuid4(), dict: {}, list: [],
            datetime: datetime.now(timezone.utc), date: date.today()}.get(python, uuid.uuid4().hex[:8])


def _insert(connection, table, made):
    """A minimal valid row, creating the required parents first. Returns its primary key."""
    if table.name in made:
        return made[table.name]
    values = {}
    for column in table.columns:
        if column.foreign_keys and not column.nullable:
            parent = next(iter(column.foreign_keys)).column.table
            values[column.name] = _insert(connection, parent, made)
        elif column.primary_key or (not column.nullable and column.default is None and column.server_default is None):
            values[column.name] = _value(column)
    connection.execute(table.insert().values(values))
    made[table.name] = values[next(iter(table.primary_key.columns)).name]
    return made[table.name]


RECORDS = ["businesses", "contacts", "leads", "projects", "contracts"]


@pytest.fixture
def records():
    made = {}
    with engine.begin() as connection:
        for name in RECORDS:
            _insert(connection, Base.metadata.tables[name], made)
    return made


def _snapshot(*names):
    with engine.connect() as connection:
        return {name: sorted(str(tuple(row)) for row in connection.execute(select(Base.metadata.tables[name])))
                for name in names}


def _counts():
    with engine.connect() as connection:
        existing = set(sa.inspect(connection).get_table_names())
        return {t.name: connection.scalar(select(func.count()).select_from(t))
                for t in Base.metadata.sorted_tables
                if t.name in existing and t.name not in ("security_events", "tenants")}


# ------------------------------------------------------------------ request bodies
def _domain(tenant_id, slug):
    return {"tenant_id": tenant_id, "name": slug, "slug": slug, "owner_team": "t",
            "lead_steward_email": "s@example.com"}


CONTENT_TYPES = [
    "application/json", "application/x-form+json", "application/form+json", "application/json; x=form",
    "application/vnd.platform+json", "application/vnd.form-data+json", "APPLICATION/X-FORM+JSON",
    "application/json;charset=utf-8;boundary=form", "text/plain", "form", "", None,
    "multipart/form-data; boundary=x", "application/x-www-form-urlencoded",
]


@pytest.mark.parametrize("content_type", CONTENT_TYPES)
def test_a_foreign_tenant_in_the_body_is_never_accepted(world, content_type):
    admin = world.user((world.platform, "ADMIN"))
    slug = f"ct-{uuid.uuid4().hex[:10]}"
    headers = dict(admin) if content_type is None else {**admin, "content-type": content_type}
    response = client.post(f"{API}/data-os/domains", headers=headers, content=json.dumps(_domain(world.b, slug)))
    assert response.status_code in (400, 403, 422), response.text
    listed = client.get(f"{API}/data-os/domains", headers=admin)
    assert listed.status_code == 200 and slug not in listed.text


@pytest.mark.parametrize("encoding", ["utf-16", "utf-32"])
def test_other_json_encodings_are_read_too(world, encoding):
    admin = world.user((world.platform, "ADMIN"))
    body = json.dumps(_domain(world.b, f"ct-{uuid.uuid4().hex[:10]}")).encode(encoding)
    headers = {**admin, "content-type": "application/x-form+json"}
    assert client.post(f"{API}/data-os/domains", headers=headers, content=body).status_code == 403


@pytest.mark.parametrize("key", ["tenant_id", "tenantId", "tenant_ids"])
def test_form_and_multipart_fields_are_checked(world, key):
    admin = world.user((world.platform, "ADMIN"))
    files = {"file": ("a.txt", b"hello", "text/plain")}
    assert client.post(f"{API}/files/upload", headers=admin, files=files, data={key: world.b}).status_code == 403
    assert client.post(f"{API}/businesses", headers=admin, data={key: world.b, "name": "x"}).status_code == 403


@pytest.mark.parametrize("where", ["header", "query", "nested"])
def test_a_foreign_tenant_elsewhere_is_refused_without_a_write(world, where):
    admin = world.user((world.platform, "ADMIN"))
    before = _counts()
    headers, params, body = dict(admin), {}, {"name": "Nope"}
    if where == "header":
        headers["X-Tenant-ID"] = world.b
    elif where == "query":
        params["tenant_id"] = world.b
    else:
        body["extra"] = [{"deeper": {"tenant_id": world.b}}]
    assert client.post(f"{API}/businesses", headers=headers, params=params, json=body).status_code == 403
    assert _counts() == before


# ------------------------------------------------------------------ records without a tenant column
def _record_calls(records):
    b, c, lead = records["businesses"], records["contacts"], records["leads"]
    project, contract = records["projects"], records["contracts"]
    return [
        ("GET", f"/businesses/{b}", None), ("PATCH", f"/businesses/{b}", {"name": "taken"}),
        ("DELETE", f"/businesses/{b}", None), ("PATCH", f"/contacts/{c}", {"name": "taken"}),
        ("DELETE", f"/contacts/{c}", None), ("GET", f"/leads/{lead}", None),
        ("PATCH", f"/leads/{lead}", {"title": "taken"}), ("DELETE", f"/leads/{lead}", None),
        ("GET", f"/projects/{project}", None), ("PATCH", f"/projects/{project}/status", {"status": "CANCELLED"}),
        ("GET", f"/contracts/{contract}", None), ("POST", f"/contracts/{contract}/approve", {}),
    ]


def _outsiders(world):
    return {
        "tenant A admin": world.user((world.a, "ADMIN"), role="ADMIN"),
        "tenant B member": world.user((world.b, "MEMBER")),
        "no membership": world.user(),
        "no membership, admin account": world.user(role="ADMIN"),
        "no membership, owner account": world.user(role="OWNER"),
        "suspended tenant": world.user((world.suspended, "ADMIN")),
        "disabled user": world.user((world.platform, "ADMIN"), active=False),
        "client role": world.user((world.platform, "CLIENT_ADMIN")),
    }


def test_outsiders_cannot_read_or_change_platform_records(world, records):
    before = _snapshot(*RECORDS)
    for who, headers in _outsiders(world).items():
        for method, path, body in _record_calls(records):
            status = client.request(method, API + path, headers=headers, json=body).status_code
            assert status in (401, 403), (who, method, path, status)
    assert _snapshot(*RECORDS) == before


def test_read_only_roles_read_but_never_write(world, records):
    viewer = world.user((world.platform, "VIEWER"))
    before = _snapshot(*RECORDS)
    assert client.get(f"{API}/businesses/{records['businesses']}", headers=viewer).status_code == 200
    for method, path, body in _record_calls(records):
        if method != "GET":
            assert client.request(method, API + path, headers=viewer, json=body).status_code == 403, (method, path)
    assert _snapshot(*RECORDS) == before


@pytest.mark.parametrize("role", ["ADMIN", "MEMBER", "FINANCE", "OWNER", "SALES"])
def test_platform_members_can_still_work(world, role):
    headers = world.user((world.platform, role), role="OWNER" if role == "OWNER" else "MEMBER")
    name = f"Co {uuid.uuid4().hex[:8]}"
    created = client.post(f"{API}/businesses", headers=headers, json={"name": name})
    assert created.status_code in (200, 201), created.text
    record = f"{API}/businesses/{created.json()['data']['id']}"
    assert client.get(record, headers=headers).status_code == 200
    assert client.patch(record, headers=headers, json={"name": name + " 2"}).status_code == 200
    assert client.delete(record, headers=headers).status_code == 200


@pytest.mark.parametrize("role", ["ANALYST", "NOT_A_ROLE"])
def test_other_read_only_and_unknown_roles_cannot_write(world, records, role):
    url = f"{API}/businesses/{records['businesses']}"
    assert client.patch(url, headers=world.user((world.platform, role)), json={"name": "x"}).status_code == 403


def test_a_viewer_account_cannot_write_through_a_member_row(world, records):
    contradictory = world.user((world.platform, "MEMBER"), role="VIEWER")
    url = f"{API}/businesses/{records['businesses']}"
    assert client.patch(url, headers=contradictory, json={"name": "taken"}).status_code == 403


@pytest.mark.parametrize("path", ["/projects/{id}/handover", "/predictive/forecasts"])
def test_reads_that_save_records_need_a_write_role(world, path):
    viewer = world.user((world.platform, "VIEWER"))
    assert client.get(API + path.format(id=uuid.uuid4()), headers=viewer).status_code == 403


def test_a_member_of_two_tenants_cannot_act_for_the_other_one(world, records):
    both = world.user((world.platform, "ADMIN"), (world.a, "ADMIN"))
    url = f"{API}/businesses/{records['businesses']}"
    assert client.get(url, headers=both).status_code == 200
    before = _snapshot("businesses")
    assert client.patch(url, headers={**both, "X-Tenant-ID": world.a}, json={"name": "taken"}).status_code == 403
    assert _snapshot("businesses") == before


def test_a_read_only_platform_role_gains_nothing_from_another_tenants_role(world, records):
    mixed = world.user((world.platform, "VIEWER"), (world.a, "ADMIN"))
    url = f"{API}/businesses/{records['businesses']}"
    assert client.patch(url, headers=mixed, json={"name": "taken"}).status_code == 403


def test_nobody_is_assigned_to_a_tenant_silently(world):
    from app.security.tenant_scope import tenant_roles

    headers = world.user(role="OWNER")
    with SessionLocal() as db:
        rows = db.scalar(select(func.count()).select_from(UserRole))
    assert client.get(f"{API}/businesses", headers=headers).status_code == 403
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(UserRole)) == rows
        from app.core.security import decode_access_token
        user = db.get(User, uuid.UUID(decode_access_token(headers["Authorization"][7:])["sub"]))
        assert tenant_roles(db, user) == {}


def test_concurrent_attempts_write_nothing(world, records):
    outsider = world.user((world.b, "ADMIN"))
    url = f"{API}/businesses/{records['businesses']}"
    before = _snapshot("businesses")
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda i: client.patch(url, headers=outsider, json={"name": f"n{i}"}).status_code, range(24)))
    assert codes == [403] * 24
    assert _snapshot("businesses") == before


# ------------------------------------------------------------------ realtime socket
def _socket(headers, tenant_id, user_id):
    url = f"{API}/ws/realtime?tenant_id={tenant_id}&user_id={user_id}&client_id=c"
    with client.websocket_connect(url, headers=headers) as socket:
        socket.send_json({"action": "ping"})
        return socket.receive_json()


def _subject(headers):
    from app.core.security import decode_access_token

    return decode_access_token(headers["Authorization"][7:])["sub"]


def test_socket_accepts_only_the_callers_own_identity(world):
    from starlette.testclient import WebSocketDenialResponse

    member, other = world.user((world.platform, "MEMBER")), world.user((world.platform, "MEMBER"))
    outsider = world.user((world.a, "MEMBER"))
    # The caller's own identity passes the check. The route itself is broken on its own (it passes a
    # database session to a class that takes none), so it fails there instead of answering.
    with pytest.raises(TypeError):
        _socket(member, world.platform, _subject(member))
    for headers, tenant_id, user_id in ((member, world.platform, _subject(other)),
                                        (outsider, world.a, _subject(outsider)),
                                        (outsider, world.platform, _subject(outsider))):
        with pytest.raises(WebSocketDenialResponse) as refused:
            _socket(headers, tenant_id, user_id)
        assert refused.value.status_code == 403


# ------------------------------------------------------------------ every mounted route
def _walk(routes, prefix=""):
    for route in routes:
        if type(route).__name__ == "_IncludedRouter":
            yield from _walk(route.original_router.routes, prefix + (getattr(route.include_context, "prefix", "") or ""))
        elif isinstance(route, APIRoute):
            yield prefix + route.path, route


def _operations():
    for path, route in _walk(app.routes):
        if path.startswith(API + "/"):
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                yield method, path


def _url(path):
    while "{" in path:
        start, end = path.index("{"), path.index("}")
        path = path[:start] + str(uuid.uuid4()) + path[end + 1:]
    return path


def _reachable(headers, operations):
    reached, checked = [], 0
    for method, path in operations:
        if (method, path[len(API):]) in PUBLIC | OPEN_TO_OTHER_TENANTS:
            continue
        checked += 1
        status = client.request(method, _url(path), headers=headers).status_code
        if status != 403:
            reached.append((method, path, status))
    return checked, reached


@pytest.mark.parametrize("who", ["tenant B admin", "no membership"])
def test_no_data_route_is_reachable_from_outside_the_platform_tenant(world, who):
    headers = world.user((world.b, "ADMIN"), role="ADMIN") if who == "tenant B admin" else world.user()
    before = _counts()
    checked, reached = _reachable(headers, _operations())
    assert checked > 1500, "route discovery found too few routes"
    assert reached == []
    assert _counts() == before


def test_no_write_route_is_reachable_by_a_viewer(world):
    viewer = world.user((world.platform, "VIEWER"))
    before = _counts()
    checked, reached = _reachable(viewer, [o for o in _operations() if o[0] != "GET"])
    assert checked > 700
    assert reached == []
    assert _counts() == before


# ------------------------------------------------------------------ how an account gets in
def test_the_grant_script_is_a_dry_run_until_told_otherwise(world):
    import importlib.util
    from pathlib import Path

    from app.core.security import decode_access_token

    path = Path(__file__).resolve().parents[3] / "scripts" / "grant_platform_membership.py"
    spec = importlib.util.spec_from_file_location("grant_platform_membership", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    headers = world.user(role="OWNER")
    with SessionLocal() as db:
        email = db.get(User, uuid.UUID(decode_access_token(headers["Authorization"][7:])["sub"])).email
    url = f"{API}/businesses"
    assert script.grant(engine, email=email, role="OWNER", apply=False).startswith("Dry run")
    assert client.get(url, headers=headers).status_code == 403
    with pytest.raises(ValueError):
        script.grant(engine, email=email, role="ADMIN", apply=True)
    assert script.grant(engine, email=email, role="OWNER", apply=True) == "Membership added."
    assert script.grant(engine, email=email, role="OWNER", apply=True) == "Already a member."
    assert client.get(url, headers=headers).status_code == 200


def test_the_grant_script_refuses_anything_but_postgresql(monkeypatch, capsys):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "scripts" / "grant_platform_membership.py"
    spec = importlib.util.spec_from_file_location("grant_platform_membership", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(settings, "database_url", "sqlite:///somewhere.db")
    assert script.main(["--email", "nobody@example.com", "--role", "ADMIN", "--apply"]) != 0
    assert "PostgreSQL" in capsys.readouterr().err


# ------------------------------------------------------------------ the public webhook
_SECRET = "containment-test-webhook-secret"


def _event(sender=None):
    return {"provider_event_id": f"evt-{uuid.uuid4().hex}", "recipient_address": "to@example.com",
            "sender_email": sender or f"wh-{uuid.uuid4().hex[:12]}@example.com", "body": "hello"}


def _sign(body, secret):
    raw = InboundEventRequest(**body).model_dump_json().encode("utf-8")
    return hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


@pytest.mark.parametrize("environment", ["development", "testing", "preview", "staging", "production"])
@pytest.mark.parametrize("configured", [None, _SECRET])
def test_an_anonymous_webhook_call_writes_nothing(monkeypatch, records, environment, configured):
    monkeypatch.setattr(settings, "app_env", environment)
    monkeypatch.setattr(settings, "webhook_signing_secret", configured)
    body = _event()
    before = _counts()
    attempts = [
        {},
        {"X-Signature": "deadbeef"},
        {"X-Signature": _sign(body, "webhook_secret_key")},  # the secret that used to be built in
        {"X-Signature": _sign(body, "")},
        {"X-Signature": b"\xe9\xe9"},
    ]
    for headers in attempts:
        response = client.post(f"{API}/webhooks/mock", json=body, headers=headers)
        assert response.status_code == 401, (headers, response.status_code, response.text)
    assert _counts() == before


def test_a_signed_webhook_from_a_configured_provider_is_processed(monkeypatch, records):
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "webhook_signing_secret", _SECRET)
    sender = f"wh-{uuid.uuid4().hex[:12]}@example.com"
    businesses = Base.metadata.tables["businesses"]
    with engine.begin() as connection:
        connection.execute(businesses.update().where(businesses.c.id == records["businesses"]).values(email=sender))
    body = _event(sender)
    before = _counts()["messages"]
    response = client.post(f"{API}/webhooks/mock", json=body, headers={"X-Signature": _sign(body, _SECRET)})
    assert response.status_code == 200, response.text
    assert _counts()["messages"] == before + 1


# ------------------------------------------------------------------ reading must not write
SAVING_GETS = [
    "/scoring/leads/{id}", "/scoring/businesses/{id}", "/projects/{id}/health", "/projects/{id}/handover",
    "/support/clients/{id}/health", "/predictive/forecasts", "/predictive/models",
    "/predictive/model-monitoring/drift", "/analytics/overview", "/analytics/metrics",
]


@pytest.mark.parametrize("path", SAVING_GETS)
def test_a_viewer_is_refused_on_a_get_that_saves_records(world, path):
    viewer = world.user((world.platform, "VIEWER"))
    response = client.get(f"{API}{path.format(id=uuid.uuid4())}", headers=viewer)
    assert response.status_code == 403, response.text


def test_nothing_a_viewer_can_read_writes_to_the_database(world, records):
    viewer = world.user((world.platform, "VIEWER"))
    ids = {"business_id": records["businesses"], "contact_id": records["contacts"], "lead_id": records["leads"],
           "project_id": records["projects"]}
    written = []

    def spy(conn, cursor, statement, parameters, context, executemany):
        found = re.match(r'\s*(?:INSERT INTO|UPDATE|DELETE FROM)\s+(?:public\.)?"?(\w+)', statement, re.I)
        # Refusals are logged, and a search records what was searched for. Neither is a business record.
        if found and found.group(1) not in ("security_events", "search_query_audit_records"):
            written.append((current, found.group(1)))

    sa.event.listen(sa.engine.Engine, "before_cursor_execute", spy)
    try:
        for current in sorted({path for method, path in _operations() if method == "GET"}):
            url = re.sub(r"\{(\w+)\}", lambda m: str(ids.get(m.group(1), uuid.uuid4())), current)
            client.get(url, headers=viewer)
    finally:
        sa.event.remove(sa.engine.Engine, "before_cursor_execute", spy)
    assert written == []


def test_the_gate_sees_every_route_under_its_mounted_path():
    """The access lists match on the path the gate reads. A prefix added at include time would hide from them."""
    hidden = [path for path, route in _walk(app.routes)
              if path.startswith(API + "/") and path != API + route.path.removeprefix(API)]
    assert hidden == []
