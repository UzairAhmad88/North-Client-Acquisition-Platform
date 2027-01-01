"""Temporary containment until records carry a tenant: data routes are for platform-tenant members.

Most tables have no tenant column, so a route cannot tell whose record it was asked for. Until they
can, everything except a user's own account and two static catalogs needs an explicit membership in
the platform tenant. This is not tenant isolation: inside the platform tenant records are shared, and
no other tenant can use the product's data features at all.
"""

from typing import Optional, Set

from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection

from app.core.config import settings
from app.core.exceptions import ForbiddenError
from app.models.security import Role, Tenant, UserRole
from app.models.user import User
from app.security.roles import CLIENT_ACCOUNT_ROLES, TENANT_ROLES, SystemRole
from app.security.tenant_scope import (
    PLACEHOLDER_TENANT_IDS,
    deny_tenant_access,
    enforce_claimed_tenants,
    normalize_tenant_id,
    tenant_roles,
)

PLATFORM_TENANT_SLUG = "default-tenant"

# Route templates below the API prefix. Changing either set is a security decision.
OWN_PROFILE_ROUTES = frozenset({("GET", "/auth/me")})
# Act only on the caller's own account, or return a fixed catalog. Any active membership will do.
ANY_MEMBER_ROUTES = frozenset({
    ("GET", "/security/sessions"),
    ("POST", "/security/sessions/revoke"),
    ("POST", "/security/sessions/revoke-all"),
    ("POST", "/security/mfa/setup"),
    ("POST", "/security/step-up"),
    ("GET", "/security/roles"),
    ("GET", "/security/permissions"),
})

# Internal roles that may change data. VIEWER, ANALYST, client and unknown role names are read-only.
READ_ONLY_ROLES = CLIENT_ACCOUNT_ROLES | {"VIEWER", "ANALYST"}
WRITE_ROLES = (frozenset(role.value for role in SystemRole) | TENANT_ROLES) - READ_ONLY_ROLES
# GET routes that save business records when something is missing or stale, so they need a write role like
# any other write. Some crash before saving today; they are listed so that fixing them cannot open them.
WRITING_GETS = frozenset(("GET", path) for path in (
    "/analytics/metrics",
    "/analytics/overview",
    "/predictive/forecasts",
    "/predictive/model-monitoring/drift",
    "/predictive/models",
    "/projects/{project_id}/handover",
    "/projects/{project_id}/health",
    "/scoring/businesses/{business_id}",
    "/scoring/leads/{lead_id}",
    "/support/clients/{client_account_id}/health",
))
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def platform_tenant_id(db: Session) -> Optional[str]:
    """The designated platform tenant. Looked up only: authorization never creates it.

    The private preview pins its one tenant by id. That names the tenant; it grants nothing, because the
    caller still needs a membership row in it.
    """
    if settings.north_preview:
        return str(settings.north_tenant_id) if settings.north_tenant_id else None
    found = db.scalar(select(Tenant.id).where(Tenant.slug == PLATFORM_TENANT_SLUG))
    return str(found) if found else None


def authorize_route(conn: HTTPConnection, db: Session, user: User, route: str, claimed: Set[str]) -> None:
    """Refuse the request unless this user may use this route. Runs before the route's own checks."""
    socket = conn.scope["type"] == "websocket"
    method = "WEBSOCKET" if socket else conn.scope["method"]
    if (method, route) in OWN_PROFILE_ROUTES and not claimed:
        return
    enforce_claimed_tenants(db, user, claimed)
    if (method, route) in ANY_MEMBER_ROUTES or (method, route) in OWN_PROFILE_ROUTES:
        return

    platform = platform_tenant_id(db)
    roles = set(tenant_roles(db, user).get(platform, [])) - CLIENT_ACCOUNT_ROLES
    named = {normalize_tenant_id(v) for v in claimed if v not in PLACEHOLDER_TENANT_IDS}
    if not roles or named - {platform}:
        deny_tenant_access(db, user, next(iter(named - {platform}), None))
    if socket:
        # The socket takes the identity from its query string, so it must be the caller's own.
        asked = conn.query_params.get("user_id", "")
        if normalize_tenant_id(asked) != str(user.id) or conn.query_params.get("tenant_id", "") != platform:
            raise ForbiddenError("Tenant access denied")
    elif (method not in _READ_METHODS or (method, route) in WRITING_GETS) and (
        not roles & WRITE_ROLES or user.role in READ_ONLY_ROLES
    ):
        raise ForbiddenError("Your role does not allow changes.")


def grant_platform_membership(db: Session, user: User, role_name: str) -> bool:
    """Explicitly add ``user`` to the platform tenant (operator scripts only). Does not commit.

    Returns False when the membership already exists. OWNER is for the platform owner account only.
    """
    if settings.north_preview:
        # A preview database holds exactly one tenant, provisioned on its own; a second one closes it.
        raise ValueError("Memberships in a private preview are provisioned separately.")
    if role_name not in TENANT_ROLES | {"OWNER"} or (role_name == "OWNER") != (user.role == "OWNER"):
        raise ValueError(f"Role {role_name} cannot be granted to this account.")
    tenant = db.scalar(select(Tenant).where(Tenant.slug == PLATFORM_TENANT_SLUG))
    if not tenant:
        tenant = Tenant(name="North's Primary Tenant", slug=PLATFORM_TENANT_SLUG, tenant_type="INTERNAL",
                        status="ACTIVE", config={})
        db.add(tenant)
        db.flush()
    role = db.scalar(select(Role).where(Role.name == role_name))
    if not role:
        role = Role(name=role_name, description=f"{role_name} role", is_internal=True)
        db.add(role)
        db.flush()
    if db.scalar(select(UserRole.id).where(UserRole.user_id == user.id, UserRole.role_id == role.id,
                                           UserRole.tenant_id == tenant.id)):
        return False
    db.add(UserRole(user_id=user.id, role_id=role.id, tenant_id=tenant.id))
    db.flush()
    return True
