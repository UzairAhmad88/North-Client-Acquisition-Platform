"""Single synthetic owner with explicit membership, replay prevention and durable logout."""

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import UnauthorizedError
from app.core.security import create_access_token, hash_password, verify_password
from app.models.security import SecurityEvent, UserSession
from app.models.user import User
from app.schemas.auth import AuthResponseData, AuthToken, UserResponse
from app.security.tenant_scope import tenant_roles
from app.security.audit import SecurityEventType, SecuritySeverity
from app.security.mfa import MFAService

LIFETIME = timedelta(minutes=30)
# Every refused sign-in gets this one answer. An unknown account still costs one password hash.
REFUSAL = "Invalid sign-in details"
_UNKNOWN_ACCOUNT_HASH = hash_password(secrets.token_urlsafe(32))


def _member(db: Session, user: User) -> bool:
    # Read the membership first, so that an inactive account costs the same queries as an active one.
    roles = tenant_roles(db, user).get(str(settings.north_tenant_id), [])
    return user.id == settings.north_owner_id and user.is_active and user.role == "OWNER" and "OWNER" in roles


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _record(db: Session, event: SecurityEventType, principal_id: str, *, allowed: bool = True) -> None:
    """Add a sign-in or logout event to the caller's transaction. Nothing the client typed goes in it."""
    db.add(SecurityEvent(
        event_type=event.value, principal_id=principal_id, tenant_id=str(settings.north_tenant_id),
        severity=(SecuritySeverity.INFO if allowed else SecuritySeverity.MEDIUM).value,
        result="ALLOW" if allowed else "DENY", reason_code="SUCCESS" if allowed else "REFUSED",
        occurred_at=datetime.now(timezone.utc),
    ))


def _refuse(db: Session, user: User | None) -> None:
    _record(db, SecurityEventType.LOGIN_FAILURE, str(user.id) if user else "anonymous", allowed=False)
    db.commit()
    raise UnauthorizedError(REFUSAL)


def issue_session(db: Session, user: User | None, password: str, code: str) -> AuthResponseData:
    """Sign in the pinned owner. Password, account and code are all checked before anything is refused."""
    now = datetime.now(timezone.utc)
    password_ok = verify_password(password, user.password_hash if user else _UNKNOWN_ACCOUNT_HASH)
    owner = db.get(User, settings.north_owner_id, populate_existing=True)
    member = owner is not None and _member(db, owner)
    code_ok = MFAService.verify_totp_code(settings.north_totp_secret, code, now)
    if not (user and user.id == settings.north_owner_id and password_ok and len(password) >= 16
            and member and code_ok):
        _refuse(db, user)

    # Consume this time step atomically, including concurrent login attempts.
    step = now.replace(second=now.second // 30 * 30, microsecond=0)
    claimed = db.execute(
        update(User).where(
            User.id == user.id, User.is_active.is_(True),
            User.last_login_at.is_(None) | (User.last_login_at < step),
        ).values(last_login_at=now).execution_options(synchronize_session=False)
    )
    if claimed.rowcount != 1:
        _refuse(db, user)
    token = create_access_token(
        {"sub": str(user.id), "role": user.role, "type": "access",
         "tenant_id": str(settings.north_tenant_id), "jti": str(uuid.uuid4())},
        expires_delta=LIFETIME,
    )
    db.add(UserSession(
        user_id=user.id, tenant_id=settings.north_tenant_id, token_hash=_digest(token),
        is_mfa_authenticated=True, expires_at=now + LIFETIME, last_seen_at=now,
    ))
    _record(db, SecurityEventType.LOGIN_SUCCESS, str(user.id))
    db.commit()
    return AuthResponseData(
        user=UserResponse.model_validate(user),
        token=AuthToken(access_token=token, expires_in=int(LIFETIME.total_seconds())),
    )


def check_session(db: Session, user: User, token: str, claims: dict) -> None:
    if (claims.get("type") != "access" or not claims.get("exp")
            or claims.get("tenant_id") != str(settings.north_tenant_id)
            or not _member(db, user)):
        raise UnauthorizedError("Invalid session")
    session_id = db.scalar(select(UserSession.id).where(
        UserSession.token_hash == _digest(token), UserSession.user_id == user.id,
        UserSession.tenant_id == settings.north_tenant_id, UserSession.is_revoked.is_(False),
        UserSession.is_mfa_authenticated.is_(True),
        UserSession.expires_at > datetime.now(timezone.utc),
    ))
    if not session_id:
        raise UnauthorizedError("Session expired or revoked")


def revoke_session(db: Session, token: str) -> None:
    user_id = db.scalar(select(UserSession.user_id).where(UserSession.token_hash == _digest(token)))
    revoked = db.execute(update(UserSession).where(
        UserSession.token_hash == _digest(token), UserSession.is_revoked.is_(False),
    ).values(is_revoked=True, revoked_at=datetime.now(timezone.utc), revocation_reason="logout"))
    if revoked.rowcount == 1:
        _record(db, SecurityEventType.LOGOUT, str(user_id))
    db.commit()
