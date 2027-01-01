"""scripts/bootstrap_admin.py - isolated tests (Phase 15.1B).

Only disposable SQLite databases in pytest temp folders are used. No production or Neon connection exists
in this file; the PostgreSQL lock statement is checked against a recording session.
"""
import importlib.util
import logging
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.core.security import hash_password, verify_password
from app.models.base import Base
from app.models.security import Role, Tenant, UserRole
from app.models.user import User
from app.security.roles import SystemRole, get_role_permissions
from app.services.auth import AuthService

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "bootstrap_admin.py"
_spec = importlib.util.spec_from_file_location("bootstrap_admin_under_test", _SCRIPT)
ba = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = ba
_spec.loader.exec_module(ba)

EMAIL = "Owner.Person@Example.com"
GOOD_PW = "correct-horse-battery-staple-91"  # 30 chars, test-only value


@pytest.fixture
def engine(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'boot.db'}", connect_args={"check_same_thread": False, "timeout": 30})
    tables = [User.__table__, Tenant.__table__, Role.__table__, UserRole.__table__]
    Base.metadata.create_all(bind=eng, tables=tables)
    yield eng
    eng.dispose()


def _count(engine) -> int:
    with Session(engine) as s:
        return s.execute(select(func.count()).select_from(User)).scalar_one()


def _rows(engine):
    with Session(engine) as s:
        return list(s.execute(select(User)).scalars())


def _run(engine, *extra, pw=GOOD_PW, pw2=None, typed=None, email=EMAIL, interactive=True):
    """Drive main() with fake prompts. Returns the exit code."""
    answers = iter([pw, pw if pw2 is None else pw2])

    def fake_input(prompt):
        return typed if typed is not None else (engine.url.database or "")

    def gate():
        if not interactive:
            return ba._require_interactive()

    return ba.main(
        ["--email", email, *extra],
        engine_factory=lambda: engine,
        getpass_fn=lambda prompt: next(answers),
        input_fn=fake_input,
        require_interactive=gate,
    )


# ------------------------------------------------------------------ success paths
def test_owner_gets_an_explicit_platform_membership(engine):
    assert _run(engine) == 0
    with Session(engine) as s:
        row = s.execute(
            select(Tenant.slug, Role.name).join(UserRole, UserRole.tenant_id == Tenant.id)
            .join(Role, Role.id == UserRole.role_id)
        ).one()
    assert tuple(row) == ("default-tenant", "OWNER")


def test_dry_run_succeeds_and_writes_nothing(engine, capsys):
    assert _run(engine, "--dry-run") == 0
    assert _count(engine) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "Rolled back" in out


def test_creates_owner_in_disposable_database(engine):
    assert _run(engine) == 0
    (user,) = _rows(engine)
    assert user.email == "owner.person@example.com"  # normalised
    assert user.role == "OWNER"
    assert user.is_active and user.is_verified
    assert user.full_name == ba.DEFAULT_FULL_NAME


def test_custom_full_name_is_stored(engine):
    assert _run(engine, "--full-name", "Ada Owner") == 0
    assert _rows(engine)[0].full_name == "Ada Owner"


def test_owner_role_is_a_defined_unrestricted_role(engine):
    assert _run(engine) == 0
    role = _rows(engine)[0].role
    assert role == SystemRole.OWNER.value
    assert get_role_permissions(role) >= get_role_permissions("ADMIN")
    assert get_role_permissions(role) != get_role_permissions("ADMIN")


def test_password_is_verifiable_with_existing_hashing(engine):
    assert _run(engine) == 0
    stored = _rows(engine)[0].password_hash
    assert stored.startswith("pbkdf2_sha256$600000$")
    assert verify_password(GOOD_PW, stored)
    assert not verify_password(GOOD_PW + "x", stored)


def test_created_owner_can_authenticate_through_the_service(engine):
    assert _run(engine) == 0
    with Session(engine) as s:
        data = AuthService.authenticate_user(s, "OWNER.person@example.com", GOOD_PW)
        assert data.user.role == "OWNER"


# ------------------------------------------------------------------ input refusals
def test_wrong_password_confirmation_is_refused(engine, capsys):
    assert _run(engine, pw2=GOOD_PW + "!") == ba.EXIT_INVALID
    assert _count(engine) == 0
    assert "do not match" in capsys.readouterr().err


@pytest.mark.parametrize("pw", ["", "short", "a-15-char-passwd"[:15], "Abcdefgh1234567"])
def test_password_shorter_than_16_is_refused(engine, pw):
    assert len(pw) < 16
    assert _run(engine, pw=pw) == ba.EXIT_INVALID
    assert _count(engine) == 0


def test_exactly_16_characters_is_accepted(engine):
    pw = "Tr0ub4dor&3-xyzQ"
    assert len(pw) == 16
    assert _run(engine, pw=pw) == 0


def test_password_containing_email_name_is_refused(engine):
    assert _run(engine, pw="owner.person-and-more-1234") == ba.EXIT_INVALID
    assert _count(engine) == 0


def test_repetitive_password_is_refused(engine):
    assert _run(engine, pw="abababababababababab") == ba.EXIT_INVALID


@pytest.mark.parametrize("email", ["", "not-an-email", "a@b", "two@@example.com", "sp ace@example.com"])
def test_invalid_email_is_refused(engine, email):
    assert _run(engine, email=email) == ba.EXIT_INVALID
    assert _count(engine) == 0


def test_invalid_full_name_is_refused(engine):
    assert _run(engine, "--full-name", "x") == ba.EXIT_INVALID


def test_confirmation_mismatch_is_refused(engine):
    assert _run(engine, typed="wrong-name") == ba.EXIT_CONFIRM_MISMATCH
    assert _count(engine) == 0


def test_dry_run_needs_no_confirmation(engine):
    def boom(prompt):
        raise AssertionError("confirmation must not be requested for --dry-run")

    answers = iter([GOOD_PW, GOOD_PW])
    code = ba.main(["--email", EMAIL, "--dry-run"], engine_factory=lambda: engine,
                   getpass_fn=lambda p: next(answers), input_fn=boom, require_interactive=lambda: None)
    assert code == 0


def test_password_cannot_be_given_as_argument():
    with pytest.raises(SystemExit):
        ba.main(["--email", EMAIL, "--password", GOOD_PW], require_interactive=lambda: None)


def test_password_environment_variable_is_ignored(engine, monkeypatch):
    for name in ("BOOTSTRAP_PASSWORD", "ADMIN_PASSWORD", "PASSWORD"):
        monkeypatch.setenv(name, "env-supplied-password-should-never-be-used")
    assert _run(engine) == 0
    assert verify_password(GOOD_PW, _rows(engine)[0].password_hash)
    src = _SCRIPT.read_text(encoding="utf-8")
    assert "os.environ" not in src and "getenv" not in src


# ------------------------------------------------------------------ existing users / duplicates
def test_refuses_when_any_user_exists(engine, capsys):
    with Session(engine) as s:
        s.add(User(email="someone@else.com", password_hash=hash_password("x" * 20), full_name="Someone", role="MEMBER"))
        s.commit()
    assert _run(engine) == ba.EXIT_USERS_EXIST
    assert _count(engine) == 1
    assert "users already exist" in capsys.readouterr().err


def test_duplicate_email_is_refused_even_with_different_case(engine):
    with Session(engine) as s:
        s.add(User(email="owner.person@example.com", password_hash=hash_password("x" * 20), full_name="Dup", role="MEMBER"))
        s.commit()
    assert _run(engine) == ba.EXIT_USERS_EXIST
    assert _count(engine) == 1
    assert _rows(engine)[0].role == "MEMBER"  # untouched, not promoted


def test_second_run_after_success_is_refused(engine):
    assert _run(engine) == 0
    assert _run(engine, email="other@example.com") == ba.EXIT_USERS_EXIST
    assert _count(engine) == 1


def test_missing_users_table_is_a_clean_failure(tmp_path, capsys):
    eng = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")
    assert _run(eng) == ba.EXIT_FAILURE
    assert "migrations" in capsys.readouterr().err
    eng.dispose()


# ------------------------------------------------------------------ rollback
def test_failed_verification_rolls_back(engine, monkeypatch, capsys):
    monkeypatch.setattr("app.core.security.verify_password", lambda *a, **k: False)
    assert _run(engine) == ba.EXIT_VERIFY_FAILED
    assert _count(engine) == 0
    assert "failed verification" in capsys.readouterr().err


def test_exception_during_insert_rolls_back(engine, monkeypatch, capsys):
    def explode(self, *a, **k):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(Session, "flush", explode)
    assert _run(engine) == ba.EXIT_FAILURE
    monkeypatch.undo()  # the patched flush would also break the verification query
    assert _count(engine) == 0
    assert "unexpected failure (RuntimeError)" in capsys.readouterr().err


def test_exception_during_hashing_rolls_back(engine, monkeypatch):
    monkeypatch.setattr("app.core.security.hash_password", lambda pw: (_ for _ in ()).throw(ValueError("boom")))
    assert _run(engine) == ba.EXIT_FAILURE
    assert _count(engine) == 0


def test_commit_failure_leaves_no_row(engine, monkeypatch):
    def bad_commit(self):
        raise RuntimeError("commit failed")

    monkeypatch.setattr(Session, "commit", bad_commit)
    assert _run(engine) == ba.EXIT_FAILURE
    assert _count(engine) == 0


# ------------------------------------------------------------------ concurrency
def test_concurrent_attempts_create_exactly_one_owner(tmp_path):
    url = f"sqlite:///{tmp_path / 'race.db'}"
    setup = create_engine(url)
    Base.metadata.create_all(bind=setup, tables=[User.__table__, Tenant.__table__, Role.__table__, UserRole.__table__])
    setup.dispose()

    n = 5
    barrier = threading.Barrier(n)
    results, errors = [], []

    def attempt(i):
        eng = create_engine(url, connect_args={"timeout": 60})
        try:
            barrier.wait()
            ba.bootstrap_owner(eng, email=f"owner{i}@example.com", full_name="Race Owner", password=GOOD_PW)
            results.append(i)
        except ba.BootstrapError as exc:
            errors.append(exc.exit_code)
        except Exception as exc:  # pragma: no cover - would fail the assertions below
            errors.append(repr(exc))
        finally:
            eng.dispose()

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=240)

    check = create_engine(url)
    assert len(results) == 1, (results, errors)
    assert errors == [ba.EXIT_USERS_EXIST] * (n - 1)
    assert _count(check) == 1
    check.dispose()


class _RecordingSession:
    def __init__(self):
        self.sql = []

    def execute(self, stmt, *a, **k):
        self.sql.append(str(stmt))


def test_postgresql_takes_an_exclusive_enough_table_lock():
    rec = _RecordingSession()
    ba._take_lock(rec, "postgresql")
    assert rec.sql == ["LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE"]


def test_unknown_dialect_is_refused():
    with pytest.raises(ba.BootstrapError) as exc:
        ba._take_lock(_RecordingSession(), "mysql")
    assert exc.value.exit_code == ba.EXIT_INVALID


# ------------------------------------------------------------------ terminal / database guards
def test_non_interactive_terminal_is_refused_before_prompting(engine, capsys):
    def no_prompt(prompt):
        raise AssertionError("must not prompt on a non-interactive terminal")

    code = ba.main(["--email", EMAIL], engine_factory=lambda: engine, getpass_fn=no_prompt)  # real tty gate
    assert code == ba.EXIT_INVALID  # pytest's stdin is not a tty
    assert _count(engine) == 0
    assert "interactive terminal" in capsys.readouterr().err


def test_piped_stdin_is_refused(engine, monkeypatch):
    class Piped:
        def isatty(self):
            return False

    monkeypatch.setattr("sys.stdin", Piped())
    assert _run(engine, interactive=False) == ba.EXIT_INVALID
    assert _count(engine) == 0


def test_non_postgres_database_url_is_refused(monkeypatch, capsys):
    from app.core.config import settings

    monkeypatch.setattr(settings, "database_url", "sqlite:///./uzaii.db")
    answers = iter([GOOD_PW, GOOD_PW])
    code = ba.main(["--email", EMAIL], getpass_fn=lambda p: next(answers), require_interactive=lambda: None)
    assert code == ba.EXIT_INVALID
    assert "PostgreSQL" in capsys.readouterr().err


# ------------------------------------------------------------------ no leakage
def test_output_and_logs_never_contain_secrets(engine, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    assert _run(engine) == 0
    stored_hash = _rows(engine)[0].password_hash
    captured = capsys.readouterr()
    everything = captured.out + captured.err + caplog.text
    assert GOOD_PW not in everything
    assert stored_hash not in everything
    assert "pbkdf2" not in everything
    assert "password_hash" not in everything


def test_failure_output_never_contains_secrets(engine, monkeypatch, capsys, caplog):
    def explode(self, *a, **k):
        raise RuntimeError(f"db error for postgresql://user:{GOOD_PW}@host/db password={GOOD_PW}")

    monkeypatch.setattr(Session, "flush", explode)
    assert _run(engine, "--debug") == ba.EXIT_FAILURE
    captured = capsys.readouterr()
    assert GOOD_PW not in captured.out + captured.err + caplog.text


def test_main_prompts_use_hidden_input_only(engine):
    prompts = []
    answers = iter([GOOD_PW, GOOD_PW])

    def record(prompt):
        prompts.append(prompt)
        return next(answers)

    ba.main(["--email", EMAIL, "--dry-run"], engine_factory=lambda: engine, getpass_fn=record,
            input_fn=lambda p: "", require_interactive=lambda: None)
    assert len(prompts) == 2
    assert all(GOOD_PW not in p for p in prompts)
    assert "getpass.getpass" in _SCRIPT.read_text(encoding="utf-8")


def test_unreachable_postgresql_is_refused_instead_of_using_sqlite(monkeypatch, capsys):
    """Outside production the application falls back to SQLite; bootstrap must not write there."""
    from types import SimpleNamespace

    from app.core import database
    from app.core.config import settings

    monkeypatch.setattr(settings, "database_url", "postgresql+psycopg://nobody@127.0.0.1:1/none")
    monkeypatch.setattr(database, "engine", SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))
    answers = iter([GOOD_PW, GOOD_PW])
    code = ba.main(["--email", EMAIL], getpass_fn=lambda p: next(answers), require_interactive=lambda: None)
    assert code == ba.EXIT_FAILURE
    assert "unreachable" in capsys.readouterr().err
