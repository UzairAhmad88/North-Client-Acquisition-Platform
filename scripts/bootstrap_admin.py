"""Create the single first OWNER account of a freshly migrated database.

Run it yourself, on your own machine, from an interactive terminal:

    python scripts/bootstrap_admin.py --email you@example.com [--full-name "Your Name"] [--dry-run]

Design: docs/security/BOOTSTRAP_ADMIN_DESIGN.md (owner-approved decisions: role OWNER, password of at
least 16 characters, no breached-password check, no catalog seeding, direct Neon endpoint).

Safety properties
- The password is read twice with getpass. It is never an argument, environment variable, file or log line.
- Refuses to run unless stdin and stdout are interactive terminals.
- Refuses if ANY user already exists. The check and the insert run in one transaction that first takes a
  table lock, so two concurrent runs can never both succeed.
- Uses the application's own User model, ``hash_password`` and ``verify_password``. The stored hash is read
  back and verified before the transaction is committed.
- ``--dry-run`` performs every check and the insert, verifies it, then rolls back. Nothing is written.
- Output never contains the password, the hash, the database URL, user name or any secret. Only the host
  name and database name are shown, and all output passes through ``app.core.logging.redact``.

Exit codes: 0 ok | 1 unexpected failure (rolled back) | 2 users already exist | 3 stored hash failed
verification (rolled back) | 4 invalid input / non-interactive terminal / unsupported database | 5 confirmation mismatch
"""
from __future__ import annotations

import argparse
import getpass
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

_BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from sqlalchemy import func, inspect, select, text  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

OWNER_ROLE = "OWNER"
MIN_PASSWORD_LENGTH = 16
DEFAULT_FULL_NAME = "Platform Owner"

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USERS_EXIST = 2
EXIT_VERIFY_FAILED = 3
EXIT_INVALID = 4
EXIT_CONFIRM_MISMATCH = 5

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class BootstrapError(Exception):
    """A refusal with a safe, user-facing message and an exit code."""

    def __init__(self, message: str, exit_code: int):
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class BootstrapResult:
    user_id: str
    email: str
    role: str
    dry_run: bool


def _safe(message: str) -> str:
    from app.core.logging import redact

    return redact(message)


def _out(message: str, stream=None) -> None:
    print(_safe(message), file=stream or sys.stdout)


# --------------------------------------------------------------------------- validation
def validate_email(raw: str) -> str:
    from app.core.security import normalize_email

    email = normalize_email(raw or "")
    if len(email) > 255 or not _EMAIL_RE.match(email):
        raise BootstrapError("The email address is not valid.", EXIT_INVALID)
    return email


def validate_full_name(raw: str) -> str:
    name = (raw or "").strip()
    if len(name) < 2 or len(name) > 255:
        raise BootstrapError("The full name must be between 2 and 255 characters.", EXIT_INVALID)
    return name


def validate_password(password: str, email: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise BootstrapError(
            f"The password must be at least {MIN_PASSWORD_LENGTH} characters long.", EXIT_INVALID
        )
    local_part = email.split("@", 1)[0]
    if password.lower() == email or (len(local_part) >= 4 and local_part in password.lower()):
        raise BootstrapError("The password must not contain the email address or its name part.", EXIT_INVALID)
    if len(set(password)) < 6:
        raise BootstrapError("The password is too repetitive.", EXIT_INVALID)


# --------------------------------------------------------------------------- core transaction
def _take_lock(session: Session, dialect: str) -> None:
    """Serialise concurrent bootstrap runs. Must be the first statement of the transaction."""
    if dialect == "postgresql":
        # Blocks every concurrent writer to users, and a second SHARE ROW EXCLUSIVE lock (a second
        # bootstrap run). Plain reads are still allowed.
        session.execute(text("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"))
    elif dialect == "sqlite":
        # Disposable test databases only: take the write lock up front.
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    else:
        raise BootstrapError(f"Unsupported database dialect '{dialect}'.", EXIT_INVALID)


def bootstrap_owner(
    engine: Engine, *, email: str, full_name: str, password: str, dry_run: bool = False
) -> BootstrapResult:
    """Create the first OWNER user atomically. Raises ``BootstrapError`` on a refusal."""
    from app.core.security import hash_password, verify_password
    from app.models.user import User
    from app.security.containment import grant_platform_membership

    if "users" not in inspect(engine).get_table_names():
        raise BootstrapError("The 'users' table does not exist. Run the migrations first.", EXIT_FAILURE)

    session = Session(engine, autoflush=False, expire_on_commit=False)
    try:
        _take_lock(session, engine.dialect.name)

        existing = session.execute(select(func.count()).select_from(User)).scalar_one()
        if existing:
            raise BootstrapError("Refusing: users already exist. Nothing was written.", EXIT_USERS_EXIST)

        user = User(
            email=email,
            password_hash=hash_password(password),
            full_name=full_name,
            role=OWNER_ROLE,
            is_active=True,
            is_verified=True,
        )
        session.add(user)
        session.flush()
        # Data routes need an explicit platform-tenant membership; nothing assigns one implicitly.
        grant_platform_membership(session, user, OWNER_ROLE)

        stored = session.execute(select(User).where(User.id == user.id)).scalar_one()
        if stored.role != OWNER_ROLE or not verify_password(password, stored.password_hash):
            raise BootstrapError("The stored account failed verification. Nothing was written.", EXIT_VERIFY_FAILED)

        result = BootstrapResult(str(stored.id), stored.email, stored.role, dry_run)
        if dry_run:
            session.rollback()
        else:
            session.commit()
        return result
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


# --------------------------------------------------------------------------- command line
def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Create the first OWNER account. The password is prompted for, never passed as an argument."
    )
    p.add_argument("--email", required=True, help="Email address of the first administrator.")
    p.add_argument("--full-name", default=DEFAULT_FULL_NAME, help=f"Display name (default: {DEFAULT_FULL_NAME}).")
    p.add_argument("--dry-run", action="store_true", help="Run every check and a rolled-back insert; write nothing.")
    p.add_argument("--debug", action="store_true", help="Show a traceback on unexpected failure (redacted).")
    return p


def _require_interactive() -> None:
    if not (sys.stdin and sys.stdin.isatty() and sys.stdout and sys.stdout.isatty()):
        raise BootstrapError(
            "Refusing to run without an interactive terminal (no piping or automation).", EXIT_INVALID
        )


def _prompt_password(email: str, getpass_fn: Callable[[str], str]) -> str:
    first = getpass_fn("Password (min 16 characters, input hidden): ")
    second = getpass_fn("Repeat password: ")
    if first != second:
        raise BootstrapError("The two passwords do not match.", EXIT_INVALID)
    validate_password(first, email)
    return first


def _default_engine() -> Engine:
    """The application's own engine, but only when it really is the configured PostgreSQL database."""
    from app.core.config import settings

    url = (settings.database_url or "").strip().lower()
    if not url.startswith(("postgres://", "postgresql")):
        raise BootstrapError(
            "DATABASE_URL must point to PostgreSQL (use the direct, non-pooled Neon endpoint).", EXIT_INVALID
        )
    from app.core import database  # imports the application's engine

    if database.engine.dialect.name != "postgresql":
        raise BootstrapError("The configured PostgreSQL database was unreachable. Nothing was written.", EXIT_FAILURE)
    return database.engine


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    engine_factory: Callable[[], Engine] = _default_engine,
    getpass_fn: Callable[[str], str] = getpass.getpass,
    input_fn: Callable[[str], str] = input,
    require_interactive: Callable[[], None] = _require_interactive,
) -> int:
    args = _build_parser().parse_args(argv)
    try:
        require_interactive()
        email = validate_email(args.email)
        full_name = validate_full_name(args.full_name)
        password = _prompt_password(email, getpass_fn)

        engine = engine_factory()
        db_name = engine.url.database or ""
        _out(f"Target database: host={engine.url.host or 'local'} database={db_name or '?'} role={OWNER_ROLE}")
        if args.dry_run:
            _out("DRY RUN: nothing will be written.")
        else:
            typed = input_fn(f"Type the database name ({db_name}) to confirm creating the owner: ").strip()
            if typed != db_name:
                raise BootstrapError("Confirmation did not match. Nothing was written.", EXIT_CONFIRM_MISMATCH)

        result = bootstrap_owner(engine, email=email, full_name=full_name, password=password, dry_run=args.dry_run)
    except BootstrapError as exc:
        _out(f"ERROR: {exc}", sys.stderr)
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001 - never leak details; everything is rolled back
        _out(f"ERROR: unexpected failure ({type(exc).__name__}). Nothing was written.", sys.stderr)
        if args.debug:
            import traceback

            _out(traceback.format_exc(), sys.stderr)
        return EXIT_FAILURE
    finally:
        password = ""  # noqa: F841 - drop the reference early

    if result.dry_run:
        _out(f"Dry run OK: would create {result.role} {result.email} (id {result.user_id}). Rolled back.")
    else:
        _out(f"Created {result.role} {result.email} (id {result.user_id}).")
        _out("Public registration is unchanged and remains controlled by REGISTRATION_ENABLED.")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
