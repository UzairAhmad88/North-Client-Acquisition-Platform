"""Row locks, concurrent writes and rollback on a real, migrated PostgreSQL 16.

``UZAII_PG_CONCURRENCY_URL`` names a loopback database already migrated to head. It
is only used as a template: every test gets its own copy and drops it afterwards.
Ordering comes from barriers, events and ``pg_blocking_pids``, never from sleeps.
"""

import asyncio
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import pytest
from agents.core.registry import global_registry
from integrations.signature.service import SignatureService
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from workers.tasks import qualification as qualification_task

import app.models  # noqa: F401
from app.core.database import lock_row, run_unit_of_work
from app.core.exceptions import AppError
from app.models.agent import AgentEvent, AgentRun
from app.models.contract import Contract, ContractSection, ContractSignature, ContractVersion
from app.models.estimate import ProjectEstimate
from app.models.lead import Lead
from app.models.proposal import Proposal
from app.models.qualification import LeadQualification
from app.services import contract as contract_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "unit" / "backend"))
from test_db_generation_paths import _base, _chain  # noqa: E402

URL = os.environ.get("UZAII_PG_CONCURRENCY_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="needs a disposable migrated PostgreSQL")
WAIT = 30
ContractService = contract_module.ContractService


@pytest.fixture
def pg():
    url = make_url(URL)
    assert urlparse(URL).hostname in ("localhost", "127.0.0.1"), "loopback only"
    name = f"c_{uuid.uuid4().hex[:12]}"
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}" TEMPLATE "{url.database}"'))
    engine = create_engine(
        url.set(database=name),
        pool_size=5,
        max_overflow=10,
        connect_args={"options": "-c lock_timeout=20s -c statement_timeout=30s"},
    )
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    try:
        yield engine, factory
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()


def _count(factory, model):
    with factory() as session:
        return session.scalar(select(func.count()).select_from(model))


def _idle_in_transaction(engine):
    with engine.connect() as connection:
        return connection.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND state LIKE 'idle in transaction%'"
            )
        )


def _assert_unlocked(factory, model, key):
    with factory() as db:
        db.execute(select(model.id).where(model.id == key).with_for_update(nowait=True))
        db.rollback()


def _wait_until_blocked(engine, pid):
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        with engine.connect() as connection:
            if connection.scalar(text("SELECT cardinality(pg_blocking_pids(:p))"), {"p": pid}):
                return
        time.sleep(0.02)
    raise AssertionError("the second transaction never waited for the lock")


def _in_threads(*jobs):
    """Run each job in its own thread; return its result or exception."""
    outcomes = [None] * len(jobs)

    def run(index, job):
        try:
            outcomes[index] = ("ok", job())
        except BaseException as error:  # reported by the assertions
            outcomes[index] = ("error", error)

    threads = [threading.Thread(target=run, args=item, daemon=True) for item in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(WAIT * 2)
        assert not thread.is_alive(), "a concurrent job did not finish"
    return outcomes


def _one_winner(outcomes):
    errors = [value for kind, value in outcomes if kind == "error"]
    assert len(errors) == 1, outcomes
    assert isinstance(errors[0], AppError) and errors[0].status_code == 409, errors[0]


def _draft_contract(factory):
    """A contract whose sources are approved and which has not been generated."""

    async def build():
        with factory() as db:
            proposal_id = await _chain(db, "proposal")
            service = sys.modules["test_db_generation_paths"].proposal_module.ProposalService
            await service.generate_proposal(db, proposal_id)
            user_id = db.scalar(select(Proposal.created_by_id).where(Proposal.id == proposal_id))
            service.approve_proposal(db, proposal_id, user_id)
            estimate_id = db.scalar(select(ProjectEstimate.id))
            return ContractService.create_contract(
                db, proposal_id=proposal_id, estimate_id=estimate_id, user_id=user_id
            ).id

    return asyncio.run(build())


def _generate(factory, contract_id):
    with factory() as db:
        return asyncio.run(ContractService.generate_contract(db, contract_id)).version


def _around_agent(monkeypatch, agent, before_return):
    original = agent.run

    async def run(*args, **kwargs):
        result = await original(*args, **kwargs)
        await asyncio.to_thread(before_return, result)
        return result

    monkeypatch.setattr(agent, "run", run)


def test_server_is_postgresql_16(pg):
    engine, _ = pg
    with engine.connect() as connection:
        assert connection.scalar(text("SHOW server_version")).startswith("16")
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "072"


def test_row_lock_makes_a_second_transaction_wait(pg):
    engine, factory = pg
    with factory() as db:
        _, lead_id, _ = _base(db)
    order, pids, ready = [], [], threading.Event()
    holder = factory()
    lock_row(holder, Lead, lead_id)

    def second():
        with factory() as session:
            pids.append(session.scalar(select(func.pg_backend_pid())))
            ready.set()
            lock_row(session, Lead, lead_id)
            order.append("second acquired")
            session.commit()

    thread = threading.Thread(target=second, daemon=True)
    thread.start()
    assert ready.wait(WAIT)
    _wait_until_blocked(engine, pids[0])
    assert order == []
    order.append("first commits")
    holder.commit()
    holder.close()
    thread.join(WAIT)
    assert order == ["first commits", "second acquired"]


def test_generation_locks_block_a_writer_of_its_sources(pg):
    engine, factory = pg
    contract_id = _draft_contract(factory)
    pids, ready = [], threading.Event()
    holder = factory()
    contract_module._lock_generation_rows(holder, contract_id)

    def writer():
        with factory() as session:
            pids.append(session.scalar(select(func.pg_backend_pid())))
            ready.set()
            session.execute(text("UPDATE proposals SET version = version + 1"))
            session.commit()

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    assert ready.wait(WAIT)
    _wait_until_blocked(engine, pids[0])
    holder.commit()
    holder.close()
    thread.join(WAIT)
    assert not thread.is_alive()


def test_two_concurrent_generations_write_once(pg, monkeypatch):
    _, factory = pg
    contract_id = _draft_contract(factory)
    both_have_read = threading.Barrier(2, timeout=WAIT)
    _around_agent(monkeypatch, contract_module.contract_agent, lambda _: both_have_read.wait())

    outcomes = _in_threads(*[lambda: _generate(factory, contract_id)] * 2)

    _one_winner(outcomes)
    assert _count(factory, ContractVersion) == 1
    with factory() as db:
        assert db.scalar(select(Contract.version).where(Contract.id == contract_id)) == 2
        titles = db.scalars(select(ContractSection.title)).all()
    assert titles and len(titles) == len(set(titles))


def test_source_change_during_generation_writes_nothing(pg, monkeypatch):
    engine, factory = pg
    contract_id = _draft_contract(factory)
    idle = []

    def change(_result):
        idle.append(_idle_in_transaction(engine))
        with factory() as other:
            other.execute(text("UPDATE proposals SET version = version + 1"))
            other.commit()

    _around_agent(monkeypatch, contract_module.contract_agent, change)

    with pytest.raises(AppError) as raised:
        _generate(factory, contract_id)

    assert raised.value.status_code == 409
    assert idle == [0]
    assert _count(factory, ContractSection) == 0
    assert _count(factory, ContractVersion) == 0


def test_failure_after_first_writes_rolls_back_and_releases_locks(pg, monkeypatch):
    engine, factory = pg
    contract_id = _draft_contract(factory)

    def break_late(result):
        assert result.result["sections"]
        result.result["discrepancies"] = [{"severity": "HIGH"}]  # fails after sections

    _around_agent(monkeypatch, contract_module.contract_agent, break_late)

    with pytest.raises(KeyError):
        _generate(factory, contract_id)

    assert _count(factory, ContractSection) == 0
    assert _count(factory, ContractVersion) == 0
    assert _idle_in_transaction(engine) == 0
    with factory() as db:
        locked = select(Contract.id).where(Contract.id == contract_id).with_for_update(nowait=True)
        try:
            db.execute(locked)
        except OperationalError as error:  # pragma: no cover - the failure being tested
            raise AssertionError("the contract row is still locked") from error


def test_concurrent_qualification_writes_once(pg, monkeypatch):
    engine, factory = pg
    with factory() as db:
        _, lead_id, user_id = _base(db)
    idle = []
    both_have_read = threading.Barrier(
        2, action=lambda: idle.append(_idle_in_transaction(engine)), timeout=WAIT
    )
    agent = global_registry.get("qualification_agent")
    _around_agent(monkeypatch, agent, lambda _: both_have_read.wait())

    def qualify():
        with factory() as db:
            asyncio.run(qualification_task.execute_qualification_task(db, lead_id, user_id))

    outcomes = _in_threads(qualify, qualify)

    _one_winner(outcomes)
    assert idle == [0]
    assert _count(factory, LeadQualification) == 1
    with factory() as db:
        statuses = db.scalars(select(AgentRun.status)).all()
        events = db.scalars(select(AgentEvent.event_type)).all()
    assert len(statuses) == 2 and statuses.count("FAILED") == 1, statuses
    assert events.count("AGENT_FAILED") == 1 and events.count("AGENT_COMPLETED") == 1, events
    _assert_unlocked(factory, Lead, lead_id)
    assert _idle_in_transaction(engine) == 0


def test_qualification_failure_leaves_nothing_and_unlocks(pg, monkeypatch):
    engine, factory = pg
    with factory() as db:
        _, lead_id, user_id = _base(db)
    original = qualification_task.QualificationRepository.create_qualification

    def fail_after_insert(session, data):
        original(session, data)
        raise RuntimeError("write failed")

    monkeypatch.setattr(
        qualification_task.QualificationRepository, "create_qualification", fail_after_insert
    )

    with factory() as db:
        with pytest.raises(RuntimeError, match="write failed"):
            asyncio.run(qualification_task.execute_qualification_task(db, lead_id, user_id))

    assert _count(factory, LeadQualification) == 0
    _assert_unlocked(factory, Lead, lead_id)
    assert _idle_in_transaction(engine) == 0


def test_concurrent_signature_is_refused(pg, monkeypatch):
    _, factory = pg

    async def build():
        with factory() as db:
            return await _chain(db, "signature")

    contract_id = asyncio.run(build())
    start = threading.Barrier(2, timeout=WAIT)
    loser_done = threading.Event()
    original = SignatureService.request_signature

    async def request(payload):
        assert await asyncio.to_thread(loser_done.wait, WAIT)
        return await original(payload)

    monkeypatch.setattr(SignatureService, "request_signature", request)

    def sign():
        start.wait()
        with factory() as db:
            try:
                return asyncio.run(
                    ContractService.complete_contract_signature(db, contract_id)
                ).status
            except AppError:
                loser_done.set()
                raise

    outcomes = _in_threads(sign, sign)

    _one_winner(outcomes)
    assert _count(factory, ContractSignature) == 1


def test_worker_owns_its_session_and_returns_the_connection(pg):
    engine, factory = pg

    def work(session):
        session.execute(text("SELECT 1"))
        return threading.get_ident()

    async def run():
        with factory() as request_session:
            with pytest.raises(TypeError):
                await run_unit_of_work(engine, work, request_session)
        return threading.get_ident(), await run_unit_of_work(engine, work)

    caller, worker = asyncio.run(run())

    assert caller != worker
    assert engine.pool.checkedout() == 0
    assert _idle_in_transaction(engine) == 0
