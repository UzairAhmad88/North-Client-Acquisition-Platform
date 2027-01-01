"""Multi-Factor Authentication (MFA) & Step-Up Authentication Service."""

from datetime import datetime, timedelta, timezone
import secrets
from typing import List

import jwt
import pyotp

from app.core.config import settings

STEP_UP_MAX_AGE_MINUTES = 15


class MFAService:
    """Provides TOTP secret generation, verification, backup codes, and step-up auth tokens."""

    @staticmethod
    def generate_totp_secret() -> str:
        """Generate random base32 TOTP secret string."""
        return pyotp.random_base32()

    @staticmethod
    def generate_backup_codes(count: int = 8) -> List[str]:
        """Generate a set of single-use backup recovery codes."""
        return [f"{secrets.token_hex(4)}-{secrets.token_hex(4)}" for _ in range(count)]

    @staticmethod
    def verify_totp_code(secret: str, code: str, now: datetime | None = None) -> bool:
        """Only accept a current, six-digit authenticator code."""
        if not secret or not code or len(code) != 6 or not code.isascii() or not code.isdigit():
            return False
        try:
            return pyotp.TOTP(secret).verify(code, for_time=now)
        except (ValueError, TypeError):
            return False

    @staticmethod
    def create_step_up_token(user_id: str, tenant_id: str) -> str:
        """Issue short-lived step-up token valid for high-risk operations."""
        now = datetime.now(timezone.utc)
        payload = {
            "sub": user_id,
            "tenant_id": tenant_id,
            "type": "step_up",
            "iat": now,
            "exp": now + timedelta(minutes=STEP_UP_MAX_AGE_MINUTES),
        }
        return jwt.encode(payload, settings.secret_key, algorithm="HS256")

    @staticmethod
    def verify_step_up_token(token: str, user_id: str) -> bool:
        """Validate step-up authentication freshness."""
        try:
            payload = jwt.decode(token, settings.secret_key, algorithms=["HS256"])
            if payload.get("type") != "step_up":
                return False
            if payload.get("sub") != user_id:
                return False
            return True
        except Exception:
            return False
