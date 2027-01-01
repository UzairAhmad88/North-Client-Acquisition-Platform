"""Test helper: data routes need an explicit membership in the platform tenant."""

import uuid

from sqlalchemy import select

from app.core.security import create_access_token
from app.models.security import Role, UserRole
from app.models.user import User
from app.repositories.security import SecurityRepository


def join_platform(db, user, role_name=None):
    role_name = role_name or user.role
    tenant_id = SecurityRepository(db).get_or_create_default_tenant().id
    record = db.scalar(select(Role).where(Role.name == role_name))
    if not record:
        record = Role(name=role_name, description=role_name)
        db.add(record)
        db.commit()
    db.add(UserRole(user_id=user.id, role_id=record.id, tenant_id=tenant_id))
    db.commit()


def platform_headers(db, role="ADMIN"):
    """A real token for a new platform member, so that requests pass the real authorization gate."""
    user = User(email=f"pm-{uuid.uuid4().hex[:12]}@example.com", full_name="Platform Member",
                password_hash="unused-token-only", role=role, is_active=True)
    db.add(user)
    db.commit()
    join_platform(db, user)
    return {"Authorization": f"Bearer {create_access_token({'sub': str(user.id)})}"}
