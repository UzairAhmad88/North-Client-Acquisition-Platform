from typing import Callable, Optional, Set

import jwt
from fastapi import Depends, Header, Request
from starlette.requests import HTTPConnection
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import AppError, ForbiddenError, UnauthorizedError
from app.core.security import decode_access_token
from app.models.user import User
from app.repositories.security import SecurityRepository
from app.security.engine import AuthorizationEngine
from app.security.preview_unavailable import BROKEN_HANDLERS
from app.security.principals import AuthorizationContext, Principal, PrincipalStatus, PrincipalType, SecurityContext
from app.security.roles import get_role_permissions
from app.security.tenant_scope import (
    PLACEHOLDER_TENANT_IDS,
    claimed_tenant_values,
    deny_tenant_access,
    enforce_claimed_tenants,
    normalize_tenant_id,
    tenant_roles,
)
from app.services.auth import AuthService

security_scheme = HTTPBearer(auto_error=False)


# ``get_db`` is defined once, in app.core.database, and re-exported here so that existing imports
# (``from app.api.deps import get_db``) and dependency overrides keyed on this object keep working.


def get_request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "unknown")


def _user_from_bearer_token(db: Session, token: Optional[str]) -> User:
    if not token:
        raise UnauthorizedError("Authentication required")
    try:
        payload = decode_access_token(token)
    except jwt.ExpiredSignatureError:
        raise UnauthorizedError("Authentication token has expired")
    except jwt.PyJWTError:
        raise UnauthorizedError("Invalid authentication token")

    user = AuthService.get_user_from_token(db, payload)
    if settings.north_preview:
        from app.security.preview import check_session
        check_session(db, user, token, payload)
    return user


def get_current_user(
    db: Session = Depends(get_db),
    credentials: HTTPAuthorizationCredentials = Depends(security_scheme),
) -> User:
    if not credentials or not credentials.credentials:
        raise UnauthorizedError("Authentication required")
    return _user_from_bearer_token(db, credentials.credentials)


# Routes under the v1 prefix that are reachable WITHOUT a bearer token. Everything else is denied by
# default (see ``require_authenticated_by_default``). Add to this list only with an explicit security
# review; the unit tests pin its exact contents.
#   - login / register / logout: obviously pre-authentication (register is further gated by
#     REGISTRATION_ENABLED and rate limiting).
#   - inbound provider webhooks: authenticated by a payload signature, not a user token.
PUBLIC_API_ROUTES = frozenset(
    {
        ("POST", "/api/v1/auth/login"),
        ("POST", "/api/v1/auth/register"),
        ("POST", "/api/v1/auth/logout"),
        ("POST", "/api/v1/webhooks/{provider}"),
    }
)


def refuse_broken_preview_handler(route) -> None:
    """In the private preview, answer 503 for handlers that would otherwise crash with a 500."""
    if not settings.north_preview:
        return
    endpoint = getattr(route, "endpoint", None)
    module = getattr(endpoint, "__module__", "").rsplit(".", 1)[-1]
    if getattr(endpoint, "__name__", "") in BROKEN_HANDLERS.get(module, ()):
        raise AppError("FEATURE_UNAVAILABLE", "This feature is not available in the private preview.", 503)


def require_authenticated_by_default(
    conn: HTTPConnection,
    db: Session = Depends(get_db),
    claimed_tenants: Set[str] = Depends(claimed_tenant_values),
) -> None:
    """Deny-by-default authentication for every API v1 route (HTTP and WebSocket).

    Routes only need to add their own role / permission checks on top. A new router can therefore never
    be accidentally public: it must be listed in PUBLIC_API_ROUTES to be reachable without a token.
    """
    route = conn.scope.get("route")
    template = getattr(route, "path", None) or conn.scope.get("path", "")
    # ``route.path`` is relative to the router include prefix (e.g. "/auth/login"); the allowlist uses full paths.
    prefix = settings.api_v1_prefix
    if not template.startswith(prefix):
        template = prefix + template
    method = conn.scope.get("method", "WEBSOCKET")
    if (method, template) in PUBLIC_API_ROUTES:
        return
    scheme, _, token = conn.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        raise UnauthorizedError("Authentication required")
    user = _user_from_bearer_token(db, token.strip())
    enforce_claimed_tenants(db, user, claimed_tenants)
    refuse_broken_preview_handler(route)
    if settings.north_preview and method == "POST" and template.endswith((
        "/copilot", "/copilot/query", "/ai-review", "/inference/predict", "/churn/predict",
    )):
        # These legacy modules return prewritten answers without calling the AI router.
        raise AppError("AI_UNAVAILABLE", "AI is disabled in this private preview.", 503)


def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    if not current_user.is_active:
        raise UnauthorizedError("Account is inactive")
    return current_user


def get_security_context(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    x_tenant_id: Optional[str] = Header(None, alias="X-Tenant-ID"),
) -> SecurityContext:
    """Build ambient security context from authenticated user session.

    The tenant and the roles come from the user's membership. ``X-Tenant-ID`` can only select
    among the tenants the user already belongs to.
    """
    allowed = tenant_roles(db, current_user)
    if x_tenant_id is not None and x_tenant_id not in PLACEHOLDER_TENANT_IDS:
        resolved_tenant_id = normalize_tenant_id(x_tenant_id)
        if resolved_tenant_id not in allowed:
            deny_tenant_access(db, current_user, resolved_tenant_id)
    elif len(allowed) == 1:
        resolved_tenant_id = next(iter(allowed))
    else:
        deny_tenant_access(db, current_user, None)
    roles = allowed[resolved_tenant_id]

    permissions: Set[str] = set()
    for role in roles:
        permissions.update(get_role_permissions(role))

    principal_type = PrincipalType.CLIENT if any("CLIENT" in r for r in roles) else PrincipalType.USER

    principal = Principal(
        id=str(current_user.id),
        type=principal_type,
        tenant_id=resolved_tenant_id,
        email=current_user.email,
        display_name=current_user.full_name,
        status=PrincipalStatus.ACTIVE if current_user.is_active else PrincipalStatus.SUSPENDED,
    )

    return SecurityContext(
        principal=principal,
        tenant_id=resolved_tenant_id,
        roles=roles,
        permissions=permissions,
        is_authenticated=True,
        auth_method="TOKEN",
        ip_address=request.client.host if request.client else None,
        user_agent=request.headers.get("user-agent"),
        correlation_id=get_request_id(request),
    )


def require_default_tenant(
    db: Session = Depends(get_db),
    security_ctx: SecurityContext = Depends(get_security_context),
) -> SecurityContext:
    """For platform-wide data and settings, which belong to the default tenant only."""
    if settings.north_preview:
        if security_ctx.tenant_id != str(settings.north_tenant_id):
            raise ForbiddenError("Operation is limited to the preview tenant.")
        return security_ctx
    default_tenant = SecurityRepository(db).get_or_create_default_tenant()
    if security_ctx.tenant_id != str(default_tenant.id):
        raise ForbiddenError("Operation is limited to the platform tenant.")
    return security_ctx


def require_platform_owner(
    current_user: User = Depends(get_current_active_user),
    security_ctx: SecurityContext = Depends(require_default_tenant),
) -> SecurityContext:
    """For actions reserved to the platform OWNER, which ``users.role`` alone decides."""
    if current_user.role != "OWNER":
        raise ForbiddenError("Operation is limited to the platform owner.")
    return security_ctx


def require_permission(permission: str) -> Callable:
    """FastAPI dependency enforcing a granular permission check."""
    def _dependency(
        security_ctx: SecurityContext = Depends(get_security_context),
    ) -> SecurityContext:
        auth_ctx = AuthorizationContext(
            resource_type=permission.split(".")[0] if "." in permission else "system",
            action=permission,
            resource_tenant_id=security_ctx.tenant_id,
        )
        decision = AuthorizationEngine.evaluate(security_ctx, auth_ctx)
        if not decision.allowed:
            raise ForbiddenError(decision.message)
        return security_ctx

    return _dependency


def require_role(role: str) -> Callable:
    """FastAPI dependency enforcing a specific role requirement."""
    def _dependency(
        security_ctx: SecurityContext = Depends(get_security_context),
    ) -> SecurityContext:
        if not security_ctx.has_role(role) and not security_ctx.has_role("OWNER"):
            raise ForbiddenError(f"Operation requires '{role}' role.")
        return security_ctx

    return _dependency
