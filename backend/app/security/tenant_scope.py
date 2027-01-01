"""Which tenants an authenticated user may act in, and which tenants a request names.

A tenant id sent by a client (header, path, query, body or form field) is never authority: it has to
match a tenant the server already knows the user belongs to. Membership is a ``user_roles`` row in an
ACTIVE tenant; a user without one belongs to no tenant. There is no platform act-as yet, so OWNER gets
no cross-tenant access either.

This is containment, not full tenant isolation: tables without a tenant column are not scoped at all,
which is why ``app.security.containment`` limits who may reach them.
"""

import json
import uuid
from typing import Any, Dict, List, Optional, Set

from python_multipart.multipart import parse_options_header
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection, Request

from app.core.config import settings
from app.core.exceptions import AppError, ForbiddenError
from app.models.security import Role, Tenant, UserRole
from app.models.user import User
from app.repositories.security import SecurityRepository
from app.security.audit import SecurityEventType, SecuritySeverity

# Strings the routes use as their default and the shipped frontend sends. They name no tenant row.
PLACEHOLDER_TENANT_IDS = frozenset({"default_tenant", "tenant-default"})

# The only two media types the framework reads as form fields. Every other body is tried as JSON.
_FORM_MEDIA_TYPES = frozenset({b"multipart/form-data", b"application/x-www-form-urlencoded"})


def normalize_tenant_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return value


def _is_tenant_key(key: str) -> bool:
    return key.lower().replace("_", "").replace("-", "").endswith(("tenantid", "tenantids"))


def _values_in_body(body: Any) -> Set[str]:
    found: Set[str] = set()
    pending = [body]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if _is_tenant_key(str(key)):
                    values = value if isinstance(value, list) else [value]
                    found.update(str(v) for v in values if v is not None)
                pending.append(value)
        elif isinstance(node, list):
            pending.extend(node)
    return found


async def _values_in_request_body(request: Request) -> Set[str]:
    """Tenant ids in the body, read the way a route could read it.

    Whatever the Content-Type says, a body that parses as JSON is checked: the framework accepts more
    JSON media types than a test on the header text can list. Forms are read with the framework's own
    parser, chosen by the exact media type.
    """
    media_type, _ = parse_options_header(request.headers.get("content-type"))
    try:
        if media_type.lower() in _FORM_MEDIA_TYPES:
            form = await request.form()
            return {value for key, value in form.multi_items() if _is_tenant_key(key) and isinstance(value, str)}
        body = await request.body()
        return _values_in_body(json.loads(body)) if body else set()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return set()  # not JSON: request validation rejects it if a JSON body was required
    except Exception:
        raise AppError(code="INVALID_BODY", message="The request body could not be read.", status_code=400)


async def claimed_tenant_values(conn: HTTPConnection) -> Set[str]:
    """Every tenant id the client put anywhere in the request."""
    found = set(conn.headers.getlist("x-tenant-id"))
    for source in (conn.path_params.items(), conn.query_params.multi_items()):
        found.update(str(value) for key, value in source if _is_tenant_key(key))
    if isinstance(conn, Request):
        found |= await _values_in_request_body(conn)
    return found


def tenant_roles(db: Session, user: User) -> Dict[str, List[str]]:
    """``{tenant_id: role names}`` for the ACTIVE tenants this user may act in."""
    rows = db.execute(
        select(Tenant.id, Tenant.status, Role.name)
        .select_from(UserRole)
        .join(Tenant, Tenant.id == UserRole.tenant_id)
        .join(Role, Role.id == UserRole.role_id)
        .where(UserRole.user_id == user.id)
    ).all()
    if settings.north_preview:
        # Some V1 tables have no tenant column. Refuse the entire profile if it stops
        # being a dedicated, single-tenant database, even for a platform owner.
        if db.scalars(select(Tenant.id).limit(2)).all() != [settings.north_tenant_id]:
            return {}
        rows = [row for row in rows if row[0] == settings.north_tenant_id]
    roles: Dict[str, List[str]] = {}
    for tenant_id, status, role_name in rows:
        if role_name == "OWNER" and user.role != "OWNER":
            continue  # OWNER is a platform role: a membership row cannot grant it
        if status == "ACTIVE":
            roles.setdefault(str(tenant_id), []).append(role_name)
    return roles


def deny_tenant_access(db: Session, user: User, tenant_id: Optional[str]) -> None:
    """Record the attempt and refuse it without saying whether the tenant exists."""
    SecurityRepository(db).record_security_event(
        event_type=SecurityEventType.CROSS_TENANT_ACCESS_ATTEMPT.value,
        severity=SecuritySeverity.HIGH.value,
        principal_id=str(user.id),
        tenant_id=(tenant_id or "")[:100],
        result="DENY",
        reason_code="TENANT_MISMATCH",
    )
    raise ForbiddenError("Tenant access denied")


def enforce_claimed_tenants(db: Session, user: User, claimed: Set[str]) -> None:
    """Refuse a request that names a tenant the user does not belong to, or two tenants at once."""
    allowed = tenant_roles(db, user)
    named = {normalize_tenant_id(v) for v in claimed if v not in PLACEHOLDER_TENANT_IDS}
    if not allowed:
        deny_tenant_access(db, user, next(iter(named), None))
    foreign = sorted(named - set(allowed))
    if foreign or len(named) > 1:
        deny_tenant_access(db, user, (foreign or sorted(named))[0])
