import os
from pathlib import Path
from typing import List, Optional, Union

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# Environment-file resolution (see docs/deployment/ENVIRONMENT_LOADING.md).
# Anchored to this file, NOT the working directory, so behaviour is identical
# whether the process starts from the repo root, backend/, or a test runner.
# UZAII_ENV_FILE overrides the location; pointing it at a missing path disables
# dotfile loading entirely (real environment variables still apply).
_DEFAULT_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
ENV_FILE = os.environ.get("UZAII_ENV_FILE") or str(_DEFAULT_ENV_FILE)


class Settings(BaseSettings):
    app_name: str = "Uzaii Develop By North's"
    app_env: str = "development"
    app_version: str = "0.1.0"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    secret_key: str = "change-me-to-a-secure-32-character-secret-key-in-production"
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/uzaii"
    redis_url: str = "redis://localhost:6379/0"
    cors_origins: Union[str, List[str]] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3001",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]

    # Informational mirror of the REAL_SEND env var for admin/diagnostic display.
    # The enforced safety gate lives in integrations.email.service.EmailProviderService,
    # which reads REAL_SEND directly -- this field does not itself control sending.
    real_send: bool = False
    ai_enabled: bool = True
    ai_provider: str = "gemini"
    discovery_enabled: bool = True
    outreach_enabled: bool = True
    messaging_enabled: bool = False
    workers_enabled: bool = True

    ai_api_key: str = ""
    gemini_api_key: str = ""
    mistral_api_key: str = ""
    hf_token: str = ""
    serper_api_key: str = ""
    search_provider: str = ""
    search_api_key: str = ""
    admin_email: str = ""

    # --- Authentication hardening (Phase 15.1) ---
    # REGISTRATION_ENABLED: unset -> disabled in production, enabled elsewhere.
    # Set explicitly to true/false to override in any environment.
    registration_enabled: Optional[bool] = None

    # Shared secret for inbound provider webhooks (X-Signature). The webhook endpoint rejects every request,
    # in every environment, unless this is set AND the request carries a valid signature.
    webhook_signing_secret: Optional[str] = None

    # In-process rate limiting for /auth/login and /auth/register (see app.core.rate_limit).
    rate_limit_enabled: bool = True
    login_rate_limit_ip_attempts: int = 30        # all login attempts per client IP per window
    login_rate_limit_account_failures: int = 5    # failed logins per (client IP, email) per window
    login_rate_limit_window_seconds: int = 300
    register_rate_limit_attempts: int = 5         # registration attempts per client IP per window
    register_rate_limit_window_seconds: int = 3600
    # Number of reverse proxies in front of the app that append to X-Forwarded-For.
    # 0 (default): never trust forwarded headers, use the socket peer address.
    trusted_proxy_hops: int = 0

    @field_validator("cors_origins", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Union[str, List[str]]) -> List[str]:
        if isinstance(v, str) and not v.startswith("["):
            return [i.strip() for i in v.split(",") if i.strip()]
        elif isinstance(v, (list, str)):
            return v  # type: ignore[return-value]
        raise ValueError(v)

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore")

    @property
    def registration_allowed(self) -> bool:
        """Effective registration switch: explicit setting wins, otherwise off in production."""
        if self.registration_enabled is not None:
            return self.registration_enabled
        return self.app_env.lower() != "production"

    def validate_production_safety(self) -> None:
        """Fail fast on insecure defaults when running in production."""
        if self.app_env.lower() == "production":
            weak_keys = {
                "",
                "change-me",
                "change-me-to-a-secure-32-character-secret-key-in-production",
            }
            if self.secret_key.strip() in weak_keys or len(self.secret_key.strip()) < 32:
                raise RuntimeError(
                    "Production startup blocked: SECRET_KEY must be set to a strong "
                    "secret of at least 32 characters."
                )
            if "*" in self.cors_origins:
                raise RuntimeError(
                    "Production startup blocked: CORS_ORIGINS cannot contain '*' "
                    "when allow_credentials=True."
                )
            if self.debug:
                raise RuntimeError(
                    "Production startup blocked: DEBUG must be false in production "
                    "(debug mode can expose stack traces)."
                )
            if self.trusted_proxy_hops < 0:
                raise RuntimeError("Production startup blocked: TRUSTED_PROXY_HOPS must be >= 0.")
            for _name in (
                "login_rate_limit_ip_attempts",
                "login_rate_limit_account_failures",
                "login_rate_limit_window_seconds",
                "register_rate_limit_attempts",
                "register_rate_limit_window_seconds",
            ):
                if getattr(self, _name) < 1:
                    raise RuntimeError(f"Production startup blocked: {_name.upper()} must be >= 1.")
            db_url = (self.database_url or "").strip()
            if not db_url:
                raise RuntimeError(
                    "Production startup blocked: DATABASE_URL must be configured "
                    "and non-empty in production."
                )
            if db_url.lower().startswith("sqlite"):
                raise RuntimeError(
                    "Production startup blocked: SQLite DATABASE_URL is not permitted "
                    "in production. Configure a managed PostgreSQL DATABASE_URL."
                )


settings = Settings()
settings.validate_production_safety()
