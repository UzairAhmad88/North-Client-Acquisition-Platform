import os
import logging
from typing import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings

logger = logging.getLogger("app.database")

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


def _init_local_sqlite_schema(sqlite_engine) -> None:
    """Create ORM tables on a non-production SQLite engine (dev/test convenience)."""
    try:
        from app.models.base import Base
        import app.models  # noqa: F401
        Base.metadata.create_all(bind=sqlite_engine, checkfirst=True)
        logger.info("Local SQLite database initialized successfully.")
    except Exception as init_err:
        logger.error(f"SQLite table creation error: {init_err}")


_resolved_db_url = normalize_database_url(settings.database_url)

# Attempt primary DB connection; fail loudly in production if unreachable.
# In development/test, fall back explicitly to local SQLite for convenience.
try:
    connect_args = {}
    if _resolved_db_url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
    elif "psycopg" in _resolved_db_url:
        connect_args = {"connect_timeout": 5}
    test_engine = create_engine(
        _resolved_db_url,
        pool_pre_ping=True,
        connect_args=connect_args,
    )
    with test_engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    engine = test_engine
    logger.info("Connected to primary database backend.")
    if _resolved_db_url.startswith("sqlite") and settings.app_env.lower() != "production":
        _init_local_sqlite_schema(engine)
except Exception as e:
    if settings.app_env.lower() == "production":
        logger.critical(f"Primary database connection failed in production: {e}")
        raise RuntimeError(
            "Unable to connect to the configured production database. Refusing SQLite fallback."
        ) from e
    logger.warning(
        f"Primary database unreachable in {settings.app_env} mode ({e}); "
        "falling back to local SQLite database: sqlite:///./uzaii.db"
    )
    engine = create_engine("sqlite:///./uzaii.db", connect_args={"check_same_thread": False})
    try:
        from app.models.base import Base
        import app.models  # noqa: F401
        Base.metadata.create_all(bind=engine, checkfirst=True)
        logger.info("Local SQLite database initialized successfully.")
    except Exception as init_err:
        logger.error(f"SQLite table creation error: {init_err}")

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_db_health(db: Session) -> bool:
    try:
        result = db.execute(text("SELECT 1")).scalar()
        return result == 1
    except Exception:
        return False
