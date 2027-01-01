import os
import time
import logging
import json
from contextlib import contextmanager
from functools import partial
from typing import Any, Callable, Generator

from app.core.exceptions import AppError
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.db_urls import normalize_database_url

logger = logging.getLogger("app.database")

def _init_local_sqlite_schema(sqlite_engine) -> None:
    """Create ORM tables on a non-production SQLite engine (dev/test convenience)."""
    try:
        from app.models.base import Base
        import app.models  # noqa: F401
        Base.metadata.create_all(bind=sqlite_engine, checkfirst=True)
        logger.info("Local SQLite database initialized successfully.")
    except Exception as init_err:
        logger.error("SQLite table creation error (%s)", type(init_err).__name__)


_resolved_db_url = normalize_database_url(settings.database_url)

# Attempt primary DB connection; fail loudly in production if unreachable.
# In development/test, fall back explicitly to local SQLite for convenience.
try:
    connect_args = {}
    if _resolved_db_url.startswith("sqlite"):
        connect_args = {"check_same_thread": False}
    elif _resolved_db_url.startswith("postgresql+psycopg:"):
        connect_args = {"connect_timeout": 10, "prepare_threshold": None}
    pool_options = {}
    if settings.north_preview:
        pool_options = dict(pool_size=2, max_overflow=1, pool_timeout=8, pool_recycle=300)
        if os.name == "nt":
            import certifi
            connect_args["sslrootcert"] = certifi.where()
    test_engine = create_engine(
        _resolved_db_url,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args=connect_args,
        **pool_options,
    )
    for attempt in range(3 if settings.north_preview else 1):
        try:
            with test_engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            break
        except Exception:
            if not settings.north_preview or attempt == 2:
                raise
            time.sleep(1 + attempt)
    engine = test_engine
    logger.info("Connected to primary database backend.")
    if _resolved_db_url.startswith("sqlite") and settings.app_env.lower() != "production":
        _init_local_sqlite_schema(engine)
except Exception:
    if settings.app_env.lower() == "production":
        logger.critical("Primary database connection failed in production.")
        raise RuntimeError(
            "Unable to connect to the configured production database. Refusing SQLite fallback."
        ) from None
    logger.warning(
        f"Primary database unreachable in {settings.app_env} mode; "
        "falling back to local SQLite database: sqlite:///./uzaii.db"
    )
    engine = create_engine("sqlite:///./uzaii.db", connect_args={"check_same_thread": False})
    try:
        from app.models.base import Base
        import app.models  # noqa: F401
        Base.metadata.create_all(bind=engine, checkfirst=True)
        logger.info("Local SQLite database initialized successfully.")
    except Exception as init_err:
        logger.error("SQLite table creation error (%s)", type(init_err).__name__)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db() -> Generator[Session, None, None]:
    """The ONE request-scoped session dependency for mounted V1 routes.

    Ownership: this dependency creates the session and always closes it. Services and repositories
    never create sessions. If the request raises, uncommitted work is rolled back before the session
    is closed, so a failed request cannot leave a partial transaction behind. Services commit their
    own unit of work on success (see DATABASE_SESSION_ARCHITECTURE.md).
    """
    db = SessionLocal()
    try:
        yield db
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """Session for code that runs outside a request (scripts, workers).

    Commits on success, rolls back on any exception, always closes.
    """
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def release_session(db: Session) -> Any:
    """End a caller's transaction before slow external work and return its bind.

    Call it directly, on the calling thread: a request session is never handed to a
    worker thread. The rollback is one short round trip.

    Refuses to run when the session holds unflushed changes, which a rollback would
    silently discard. The caller must also have nothing flushed and uncommitted.
    """
    if db.new or db.dirty or db.deleted:
        raise RuntimeError("release_session: the session has uncommitted changes")
    bind = db.get_bind()
    db.rollback()
    return bind


def _run_unit(bind: Any, work: Callable[..., Any], args: tuple) -> Any:
    session = Session(
        bind=bind, autoflush=False, autocommit=False, expire_on_commit=False
    )
    try:
        return work(session, *args)
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def _reject_sessions(values: Any) -> None:
    """Runtime backstop: a Session must not be handed to a worker thread."""
    for value in values:
        if isinstance(value, partial):
            _reject_sessions([value.func, *value.args, *value.keywords.values()])
        elif isinstance(value, Session) or isinstance(
            getattr(value, "__self__", None), Session
        ):
            raise TypeError(
                "A Session cannot be passed to a unit of work; it creates its own."
            )


async def run_unit_of_work(bind: Any, work: Callable[..., Any], *args: Any) -> Any:
    """Run one synchronous unit of work from async code.

    The session is created, used, rolled back on error and closed inside one worker
    thread. ``work(session, *args)`` commits itself; anything uncommitted is discarded.
    Return plain values or already-loaded objects: the session is closed afterwards.
    """
    _reject_sessions([work, *args])
    return await run_in_threadpool(_run_unit, bind, work, args)


class ConcurrentModificationError(AppError):
    """Inputs changed while external work was running; nothing was written."""

    def __init__(self, message: str):
        super().__init__(
            code="CONCURRENT_MODIFICATION", message=message, status_code=409
        )


def fingerprint(value: Any) -> str:
    """Order-independent form of plain data (list queries have no ORDER BY)."""

    def stable(item: Any) -> Any:
        if isinstance(item, dict):
            return {key: stable(item[key]) for key in item}
        if isinstance(item, (list, tuple)):
            return sorted((stable(x) for x in item), key=str)
        return item

    return json.dumps(stable(value), sort_keys=True, default=str)


def lock_row(db: Session, model: Any, key: Any) -> None:
    """SELECT ... FOR UPDATE on the bare id (PostgreSQL; SQLite ignores it)."""
    db.execute(select(model.id).where(model.id == key).with_for_update())


@contextmanager
def one_commit(db: Session) -> Generator[None, None, None]:
    """Make everything inside the block one transaction.

    Repositories commit after each row; here their ``commit`` only flushes, and the
    block commits once at the end. An exception commits nothing.
    """
    db.commit = db.flush  # type: ignore[method-assign]
    try:
        yield
    finally:
        del db.commit
    db.commit()


def load_detached(db: Session, model: Any, key: Any) -> Any:
    """Load an object and its direct relationships, to be returned detached."""
    obj = db.get(model, key)
    for relationship in inspect(model).relationships:
        getattr(obj, relationship.key)
    return obj


def _apply_step(
    db: Session,
    read: Callable[[Session], Any],
    data: Any,
    lock: tuple,
    write: Callable[[Session, Any], None],
    result: Any,
) -> None:
    lock_row(db, *lock)
    if fingerprint(read(db)) != fingerprint(data):
        raise ConcurrentModificationError(
            "The record or its inputs changed while this was running; "
            "nothing was written."
        )
    with one_commit(db):
        write(db, result)


async def run_external_step(
    db: Session,
    *,
    read: Callable[[Session], Any],
    call: Callable[[Any], Any],
    lock: tuple,
    write: Callable[[Session, Any], None],
) -> tuple:
    """Read, await external work with nothing open, then revalidate and write once.

    The caller must have nothing uncommitted on ``db``. ``read`` returns plain data.
    Returns ``(bind, result)``.
    """
    bind = release_session(db)
    data = await run_unit_of_work(bind, read)
    result = await call(data)
    await run_unit_of_work(bind, _apply_step, read, data, lock, write, result)
    return bind, result


def check_db_health(db: Session) -> bool:
    try:
        result = db.execute(text("SELECT 1")).scalar()
        return result == 1
    except Exception:
        return False
