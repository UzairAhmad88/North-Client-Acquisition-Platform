"""Pure connection checks. Importing this module must never open a database."""

import re

from sqlalchemy.engine import make_url


def normalize_database_url(url: str) -> str:
    """Normalize managed Postgres URLs (postgres://, postgresql://) for psycopg v3."""
    if not url:
        return url
    cleaned = url.strip()
    if cleaned.startswith("postgres://"):
        return "postgresql+psycopg://" + cleaned[len("postgres://"):]
    if cleaned.startswith("postgresql://") and "+psycopg" not in cleaned and "+asyncpg" not in cleaned:
        return "postgresql+psycopg://" + cleaned[len("postgresql://"):]
    return cleaned


def guard_migration_target(url: str, expected_host: str) -> None:
    """Require a separately verified, direct host for an online Neon operation."""
    try:
        target = make_url(url)
    except Exception:
        raise RuntimeError("Invalid database configuration.") from None
    host = (target.host or "").lower().rstrip(".")
    if not expected_host and not host.endswith(".neon.tech") and not target.query.get("host"):
        return  # Existing loopback / disposable CI configuration.
    if not (
        target.drivername == "postgresql+psycopg"
        and target.host == expected_host
        and re.fullmatch(r"ep-[a-z0-9-]+[.][a-z0-9.-]+[.]neon[.]tech", expected_host)
        and not expected_host.split(".")[0].endswith("-pooler")
        and target.database == "neondb" and target.username == "neondb_owner"
        and target.port in {None, 5432}
        and dict(target.query) == {"sslmode": "verify-full", "sslrootcert": "system",
                                   "channel_binding": "require"}
    ):
        raise RuntimeError("Refusing migration. Verify the direct north-dev host, owner and TLS settings.")
