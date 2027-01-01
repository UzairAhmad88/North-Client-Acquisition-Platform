"""Phase 15.2B-1: database work must not stay open across external (agent / evaluator) calls."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import app.models  # noqa: F401
import pytest
from app.api.deps import get_current_user, get_db
from app.api.v1 import projects as projects_module
from app.core import database as database_module
from app.core.database import release_session
from app.core.exceptions import AppError
from app.main import app as fastapi_app
from app.models.audit import AuditJob, BusinessAudit
from app.models.base import Base
from app.models.business import Business
from app.models.contract import (
    Contract,
    ContractBaseline,
    ContractDiscrepancy,
    ContractSection,
    ContractVersion,
)
from app.models.dnc import DoNotContact
from app.models.lead import Lead
from app.models.project import Project
from app.models.proposal import Proposal
from app.models.research import ResearchJob, ResearchRecord
from app.models.solution import SolutionFeature
from app.models.user import User
from app.repositories.outreach import OutreachDraftRepository
from app.schemas.contract import ContractDetailSchema
from app.services import contract as contract_module
from app.services import risk as risk_module
from app.services.audit import AuditService
from app.services.contract import ConcurrentModificationError, ContractService
from app.services.estimate import EstimateService
from app.services.outreach import draft as draft_module
from app.services.outreach.dnc import DncService
from app.services.proposal import ProposalService
from app.services.requirements import RequirementsService
from app.services.research import ResearchService
from app.services.solution import SolutionService
from platform_membership import platform_headers
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy import inspect as inspect_orm
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

from agents.core.registry import global_registry
from test_db_generation_paths import _chain
from workers.tasks import audit as audit_task
from workers.tasks import research as research_task

# A file database with a real pool: every session gets its own connection, and
# ``engine.pool.checkedout()`` shows whether anything holds one.
_DB_FILE = Path(tempfile.mkdtemp(prefix="uzaii-mixed-")) / "mixed.db"
engine = create_engine(
    f"sqlite:///{_DB_FILE.as_posix()}",
    connect_args={"check_same_thread": False, "timeout": 30},
    poolclass=QueuePool,
)
Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)


if engine.dialect.name == "sqlite":

    @event.listens_for(engine, "connect")
    def _fast_sqlite(connection, record):
        connection.execute("PRAGMA synchronous=OFF")


@pytest.fixture(scope="module", autouse=True)
def schema():
    with engine.begin() as connection:
        Base.metadata.create_all(bind=connection)
    yield
    engine.dispose()


@pytest.fixture
def db():
    session = Session()
    try:
        yield session
    finally:
        session.close()


class _LoopThreadQueries:
    """Counts SQL statements executed on the event-loop thread while active (blocking database work)."""

    def __init__(self):
        self.count = 0

    def __enter__(self):
        self.loop_thread = threading.get_ident()
        event.listen(engine, "before_cursor_execute", self._seen)
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._seen)

    def _seen(self, *args):
        self.count += threading.get_ident() == self.loop_thread


def _business_and_lead(db):
    tag = uuid.uuid4().hex[:8]
    business = Business(name=f"Biz {tag}", normalized_name=f"biz {tag}", email=f"{tag}@example.test")
    db.add(business)
    db.commit()
    lead = Lead(title=f"Lead {tag}", business_id=business.id)
    db.add(lead)
    db.commit()
    return business.id, lead.id


async def _draft_contract(db) -> uuid.UUID:
    business_id, lead_id = _business_and_lead(db)
    user = User(email=f"{uuid.uuid4().hex[:8]}@example.test", password_hash="x", full_name="Op", is_active=True)
    db.add(user)
    db.commit()
    discovery = RequirementsService.create_discovery_session(db, business_id=business_id, lead_id=lead_id, user_id=user.id)
    await RequirementsService.analyze_discovery_session(db, discovery.id)
    solution = SolutionService.create_solution_design(db, discovery_session_id=discovery.id, user_id=user.id)
    await SolutionService.analyze_solution_design(db, solution.id)
    SolutionService.approve_solution_design(db, solution.id, user.id)
    estimate = EstimateService.create_estimate(db, solution_id=solution.id, user_id=user.id)
    await EstimateService.calculate_estimate(db, estimate.id)
    EstimateService.approve_estimate(db, estimate.id, user.id)
    proposal = ProposalService.create_proposal(db, solution_id=solution.id, user_id=user.id)
    await ProposalService.generate_proposal(db, proposal.id)
    ProposalService.approve_proposal(db, proposal.id, user.id)
    return ContractService.create_contract(db, proposal_id=proposal.id, estimate_id=estimate.id, user_id=user.id).id


def _contract_payload(discrepancies=()):
    return {
        "title": "Generated",
        "summary": "Generated summary",
        "content_hash": "hash-test",
        "sections": [{"title": "Scope", "section_type": "SCOPE", "content": "Work", "order_index": 1}],
        "discrepancies": list(discrepancies),
    }


class _FakeAgent:
    """Stands in for an external agent; records whether the caller's session held a transaction."""

    def __init__(self, session, result, during=None, error=None):
        self.session, self.result, self.during, self.error = session, result, during, error
        self.in_transaction: list[bool] = []
        self.checked_out: list[int] = []
        self.contexts: list = []

    async def run(self, context):
        self.in_transaction.append(self.session.in_transaction())
        self.checked_out.append(engine.pool.checkedout())
        self.contexts.append(context)
        during, self.during = self.during, None  # only the first call
        if during:
            pending = during()
            if inspect.isawaitable(pending):
                await pending
        if self.error:
            raise self.error
        return SimpleNamespace(result=self.result)


def _written(contract_id):
    """Counts as seen by an independent session: only committed rows."""
    with Session() as other:
        contract = other.get(Contract, contract_id)
        return (
            contract.status,
            other.query(ContractSection).filter(ContractSection.contract_id == contract_id).count(),
            other.query(ContractVersion).filter(ContractVersion.contract_id == contract_id).count(),
            other.query(ContractDiscrepancy).filter(ContractDiscrepancy.contract_id == contract_id).count(),
        )


@pytest.mark.asyncio
async def test_contract_holds_no_transaction_during_agent_or_risk_evaluation(db, monkeypatch):
    contract_id = await _draft_contract(db)
    agent = _FakeAgent(db, _contract_payload())
    monkeypatch.setattr(contract_module, "contract_agent", agent)
    original_assess = risk_module.RiskEngine.assess
    during_risk: list[tuple] = []

    async def assess(self, artifact, context):
        during_risk.append((db.in_transaction(), engine.pool.checkedout()))
        return await original_assess(self, artifact, context)

    monkeypatch.setattr(risk_module.RiskEngine, "assess", assess)

    result = await ContractService.generate_contract(db, contract_id)

    assert agent.in_transaction == [False]
    assert agent.checked_out == [0]
    assert during_risk == [(False, 0)]
    assert result.status == "IN_REVIEW"
    assert _written(contract_id)[1:3] == (1, 1)


@pytest.mark.asyncio
async def test_contract_concurrent_source_change_writes_nothing(db, monkeypatch):
    contract_id = await _draft_contract(db)
    before = _written(contract_id)

    def change_proposal():
        with Session() as other:
            proposal = other.get(Proposal, other.get(Contract, contract_id).proposal_id)
            proposal.version += 1
            other.commit()

    monkeypatch.setattr(contract_module, "contract_agent", _FakeAgent(db, _contract_payload(), during=change_proposal))

    with pytest.raises(ConcurrentModificationError):
        await ContractService.generate_contract(db, contract_id)

    assert _written(contract_id) == before


@pytest.mark.asyncio
async def test_contract_agent_failure_writes_nothing(db, monkeypatch):
    contract_id = await _draft_contract(db)
    before = _written(contract_id)
    monkeypatch.setattr(contract_module, "contract_agent", _FakeAgent(db, None, error=TimeoutError("agent")))

    with pytest.raises(TimeoutError):
        await ContractService.generate_contract(db, contract_id)

    assert engine.pool.checkedout() == 0
    assert _written(contract_id) == before


@pytest.mark.asyncio
async def test_contract_write_failure_leaves_no_partial_rows(db, monkeypatch):
    contract_id = await _draft_contract(db)
    before = _written(contract_id)
    broken = _contract_payload(discrepancies=[{"discrepancy_type": "PRICE"}])  # no "description"
    monkeypatch.setattr(contract_module, "contract_agent", _FakeAgent(db, broken))

    with pytest.raises(KeyError):
        await ContractService.generate_contract(db, contract_id)

    assert engine.pool.checkedout() == 0  # the unit cleaned up after itself
    assert _written(contract_id) == before


def test_generate_route_maps_concurrent_change_to_409(db, monkeypatch):
    async def conflict(session, contract_id):
        raise ConcurrentModificationError("changed")

    monkeypatch.setattr(ContractService, "generate_contract", conflict)
    fastapi_app.dependency_overrides[get_db] = lambda: db
    fastapi_app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=uuid.uuid4(), role="ADMIN")
    try:
        response = TestClient(fastapi_app).post(f"/api/v1/contracts/{uuid.uuid4()}/generate", headers=platform_headers(db))
    finally:
        fastapi_app.dependency_overrides.pop(get_db, None)
        fastapi_app.dependency_overrides.pop(get_current_user, None)

    assert response.status_code == 409


_DRAFT_RESULT = {"draft": {"subject": "Hello", "body": "Body"}, "personalization_profile": {}}


@pytest.mark.asyncio
async def test_personalization_holds_no_transaction_and_recomputes_version(db, monkeypatch):
    business_id, lead_id = _business_and_lead(db)

    def concurrent_draft():
        with Session() as other:
            OutreachDraftRepository.create_draft(
                other,
                {"lead_id": lead_id, "business_id": business_id, "channel": "EMAIL", "body": "Other", "version": 1},
            )

    agent = _FakeAgent(db, _DRAFT_RESULT, during=concurrent_draft)
    monkeypatch.setattr(draft_module, "personalization_agent", agent)

    draft = await draft_module.OutreachDraftService.run_personalization(db, lead_id=lead_id)

    assert agent.in_transaction == [False]
    assert agent.checked_out == [0]
    assert draft.version == 2
    assert draft.approval_status == "PENDING_APPROVAL"


@pytest.mark.asyncio
async def test_personalization_lead_removed_during_agent_writes_no_draft(db, monkeypatch):
    _, lead_id = _business_and_lead(db)

    def remove_lead():
        with Session() as other:
            other.delete(other.get(Lead, lead_id))
            other.commit()

    monkeypatch.setattr(draft_module, "personalization_agent", _FakeAgent(db, _DRAFT_RESULT, during=remove_lead))

    with pytest.raises(AppError) as raised:
        await draft_module.OutreachDraftService.run_personalization(db, lead_id=lead_id)

    assert raised.value.status_code == 404
    with Session() as other:
        assert OutreachDraftRepository.get_latest_by_lead(other, lead_id) is None


@pytest.mark.asyncio
async def test_contract_generation_runs_no_query_on_the_event_loop(db, monkeypatch):
    contract_id = await _draft_contract(db)
    monkeypatch.setattr(contract_module, "contract_agent", _FakeAgent(db, _contract_payload()))

    with _LoopThreadQueries() as on_loop:
        await ContractService.generate_contract(db, contract_id)

    assert on_loop.count == 0


@pytest.mark.asyncio
async def test_personalization_runs_no_query_on_the_event_loop(db, monkeypatch):
    _, lead_id = _business_and_lead(db)
    monkeypatch.setattr(draft_module, "personalization_agent", _FakeAgent(db, _DRAFT_RESULT))

    with _LoopThreadQueries() as on_loop:
        await draft_module.OutreachDraftService.run_personalization(db, lead_id=lead_id)

    assert on_loop.count == 0


def _edit_feature(db, contract_id):
    solution_id = db.get(Contract, contract_id).solution_id
    feature = (
        db.query(SolutionFeature).filter(SolutionFeature.solution_id == solution_id)
    ).first()
    feature.description = "changed while the agent was running"


def _edit_business_email(db, contract_id):
    db.get(Contract, contract_id).business.email = "new-recipient@example.test"


def _edit_contract_status(db, contract_id):
    db.get(Contract, contract_id).status = "CANCELLED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", [_edit_feature, _edit_business_email, _edit_contract_status]
)
async def test_contract_detects_changes_without_version_bump(db, monkeypatch, change):
    contract_id = await _draft_contract(db)

    def apply():
        with Session() as other:
            change(other, contract_id)
            other.commit()

    agent = _FakeAgent(db, _contract_payload(), during=apply)
    monkeypatch.setattr(contract_module, "contract_agent", agent)

    with pytest.raises(ConcurrentModificationError):
        await ContractService.generate_contract(db, contract_id)

    assert _written(contract_id)[1:] == (0, 0, 0)


@pytest.mark.asyncio
async def test_second_generation_finishing_first_wins(db, monkeypatch):
    contract_id = await _draft_contract(db)

    async def competing_request():
        with Session() as other:
            await ContractService.generate_contract(other, contract_id)

    agent = _FakeAgent(db, _contract_payload(), during=competing_request)
    monkeypatch.setattr(contract_module, "contract_agent", agent)

    with pytest.raises(ConcurrentModificationError):
        await ContractService.generate_contract(db, contract_id)

    assert _written(contract_id) == ("IN_REVIEW", 1, 1, 0)


class _SessionThreads:
    """Records which threads run a transaction for each session."""

    def __init__(self):
        self.threads: dict = {}

    def __enter__(self):
        event.listen(OrmSession, "after_begin", self._seen)
        return self

    def __exit__(self, *exc):
        event.remove(OrmSession, "after_begin", self._seen)

    def _seen(self, session, transaction, connection):
        self.threads.setdefault(session, []).append(threading.get_ident())


@pytest.mark.asyncio
async def test_each_unit_of_work_session_stays_in_one_thread(db, monkeypatch):
    contract_id = await _draft_contract(db)
    db.commit()
    monkeypatch.setattr(
        contract_module, "contract_agent", _FakeAgent(db, _contract_payload())
    )

    with _SessionThreads() as seen:
        await ContractService.generate_contract(db, contract_id)

    units = {s: t for s, t in seen.threads.items() if s is not db}
    assert len(units) >= 4  # snapshot, write, risk read, risk write
    for session, threads in units.items():
        assert len(set(threads)) == 1
        assert threading.get_ident() not in threads
        assert not session.in_transaction()


@pytest.mark.asyncio
async def test_result_is_loaded_for_serialisation(db, monkeypatch):
    contract_id = await _draft_contract(db)
    monkeypatch.setattr(
        contract_module, "contract_agent", _FakeAgent(db, _contract_payload())
    )
    result = await ContractService.generate_contract(db, contract_id)

    with _LoopThreadQueries() as on_loop:
        ContractDetailSchema.model_validate(result)

    assert on_loop.count == 0


class _Locks:
    """Collects the FOR UPDATE statements, rendered for PostgreSQL."""

    def __init__(self):
        self.statements: list[str] = []

    def __enter__(self):
        event.listen(OrmSession, "do_orm_execute", self._seen)
        return self

    def __exit__(self, *exc):
        event.remove(OrmSession, "do_orm_execute", self._seen)

    def _seen(self, state):
        sql = str(state.statement.compile(dialect=postgresql.dialect()))
        if "FOR UPDATE" in sql:
            self.statements.append(sql)


@pytest.mark.asyncio
async def test_row_locks_are_valid_postgresql(db, monkeypatch):
    contract_id = await _draft_contract(db)
    monkeypatch.setattr(
        contract_module, "contract_agent", _FakeAgent(db, _contract_payload())
    )
    _, lead_id = _business_and_lead(db)
    monkeypatch.setattr(
        draft_module, "personalization_agent", _FakeAgent(db, _DRAFT_RESULT)
    )

    with _Locks() as contract_locks:
        await ContractService.generate_contract(db, contract_id)
    with _Locks() as draft_locks:
        await draft_module.OutreachDraftService.run_personalization(db, lead_id)

    assert len(contract_locks.statements) == 5
    assert len(draft_locks.statements) == 2
    # PostgreSQL rejects FOR UPDATE on the nullable side of an outer join.
    every = contract_locks.statements + draft_locks.statements
    assert not [sql for sql in every if "JOIN" in sql]


@pytest.mark.asyncio
async def test_personalization_rejects_lead_data_changed_during_agent(db, monkeypatch):
    business_id, lead_id = _business_and_lead(db)

    def rename():
        with Session() as other:
            other.get(Business, business_id).name = "Renamed meanwhile"
            other.commit()

    agent = _FakeAgent(db, _DRAFT_RESULT, during=rename)
    monkeypatch.setattr(draft_module, "personalization_agent", agent)

    with pytest.raises(AppError) as raised:
        await draft_module.OutreachDraftService.run_personalization(db, lead_id)

    assert raised.value.status_code == 409
    assert engine.pool.checkedout() == 0
    with Session() as other:
        assert OutreachDraftRepository.get_latest_by_lead(other, lead_id) is None


@pytest.mark.asyncio
async def test_risk_evaluation_leaves_the_callers_session_alone(db):
    business_id, _ = _business_and_lead(db)
    business = db.get(Business, business_id)
    business.legal_name = "Pending Legal Name"

    await risk_module.RiskService.evaluate_artifact(
        db,
        artifact_type="CONTRACT",
        artifact_id=uuid.uuid4(),
        business_id=business_id,
        content="Scope",
    )

    assert business in db.dirty  # neither committed nor discarded
    with Session() as other:
        assert other.get(Business, business_id).legal_name is None


def test_release_session_refuses_to_discard_pending_changes(db):
    business_id, _ = _business_and_lead(db)
    db.get(Business, business_id).legal_name = "Pending"

    with pytest.raises(RuntimeError):
        release_session(db)

    assert db.dirty


def test_project_agent_runs_with_no_connection_held(db, monkeypatch):
    tag = uuid.uuid4().hex[:8]
    # Real parent rows: PostgreSQL enforces the project's foreign keys.
    contract_id = asyncio.run(_chain(db, "signature"))
    baseline = ContractBaseline(
        contract_id=contract_id,
        contract_version=1,
        requirements_version=1,
        solution_version=1,
        estimate_version=1,
        proposal_version=1,
        scope_hash="scope",
        commercial_hash="commercial",
        contract_hash="contract",
        locked_at=datetime.now(timezone.utc),
    )
    db.add(baseline)
    db.commit()
    project = Project(
        name=f"Project {tag}",
        project_number=f"PRJ-{tag}",
        description="Agent route test",
        business_id=db.get(Contract, contract_id).business_id,
        contract_id=contract_id,
        baseline_id=baseline.id,
    )
    db.add(project)
    db.commit()
    project_id = project.id
    held: list[int] = []

    class Agent:
        async def execute(self, context):
            held.append(engine.pool.checkedout())
            return {"project": context.metadata["project_name"]}

    def authenticated_user():
        # Like the real dependency, this opens a transaction on the request session.
        db.query(User).first()
        return SimpleNamespace(id=uuid.uuid4(), role="ADMIN")

    monkeypatch.setattr(projects_module, "ProjectAgent", Agent)
    fastapi_app.dependency_overrides[get_db] = lambda: db
    fastapi_app.dependency_overrides[get_current_user] = authenticated_user
    headers = platform_headers(db)
    try:
        response = TestClient(fastapi_app).post(
            f"/api/v1/projects/{project_id}/run-agent", headers=headers
        )
    finally:
        fastapi_app.dependency_overrides.pop(get_db, None)
        fastapi_app.dependency_overrides.pop(get_current_user, None)

    assert response.status_code == 200
    assert held == [0]


# --- session ownership -----------------------------------------------------------


@pytest.mark.asyncio
async def test_request_session_is_never_handed_to_a_worker_thread(db, monkeypatch):
    contract_id = await _draft_contract(db)
    _, lead_id = _business_and_lead(db)
    agent = _FakeAgent(db, _contract_payload())
    monkeypatch.setattr(contract_module, "contract_agent", agent)
    monkeypatch.setattr(
        draft_module, "personalization_agent", _FakeAgent(db, _DRAFT_RESULT)
    )
    original = database_module.run_in_threadpool
    handed_over: list = []

    async def spy(function, *args, **kwargs):
        handed_over.extend([*args, *kwargs.values()])
        return await original(function, *args, **kwargs)

    monkeypatch.setattr(database_module, "run_in_threadpool", spy)

    with _SessionThreads() as seen:
        contract = await ContractService.generate_contract(db, contract_id)
        draft = await draft_module.OutreachDraftService.run_personalization(db, lead_id)

    assert handed_over
    assert not [a for a in handed_over if isinstance(a, (OrmSession, sessionmaker))]
    assert db not in seen.threads  # no transaction begun on the request session
    assert inspect_orm(contract).detached
    assert inspect_orm(draft).detached


@pytest.mark.asyncio
async def test_cancelled_request_leaks_no_connection():
    started, finish = threading.Event(), threading.Event()

    def work(session):
        session.execute(text("SELECT 1"))
        started.set()
        finish.wait(10)
        session.execute(text("SELECT 1"))

    task = asyncio.create_task(database_module.run_unit_of_work(engine, work))
    assert await asyncio.to_thread(started.wait, 10)
    task.cancel()
    await asyncio.sleep(0.2)
    finish.set()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    for _ in range(100):
        if engine.pool.checkedout() == 0:
            break
        await asyncio.sleep(0.05)

    assert engine.pool.checkedout() == 0


@pytest.mark.parametrize("kind", ["contract", "personalization"])
def test_route_serialises_the_detached_result(db, kind):
    if kind == "contract":
        url = f"/api/v1/contracts/{asyncio.run(_draft_contract(db))}/generate"
    else:
        url = f"/api/v1/leads/{_business_and_lead(db)[1]}/personalization/run"

    def authenticated_user():
        user = db.query(User).first()
        user_id = user.id if user else uuid.uuid4()
        return SimpleNamespace(id=user_id, role="ADMIN")

    fastapi_app.dependency_overrides[get_db] = lambda: db
    fastapi_app.dependency_overrides[get_current_user] = authenticated_user
    headers = platform_headers(db)
    try:
        response = TestClient(fastapi_app).post(url, headers=platform_headers(db))
    finally:
        fastapi_app.dependency_overrides.pop(get_db, None)
        fastapi_app.dependency_overrides.pop(get_current_user, None)

    assert response.status_code == 200, response.text
    assert engine.pool.checkedout() == 0


# --- Do-Not-Contact --------------------------------------------------------------


def _listed_lead(db):
    """A lead whose business has a unique e-mail address and phone number."""
    business_id, lead_id = _business_and_lead(db)
    business = db.get(Business, business_id)
    business.phone = f"+1-{uuid.uuid4().hex[:10]}"
    db.commit()
    return business_id, lead_id, business.email, business.phone


@pytest.fixture
def clean_registry():
    yield
    with Session() as other:
        other.query(DoNotContact).delete()
        other.commit()


async def _prepare(db, monkeypatch, lead_id, during=None):
    agent = _FakeAgent(db, _DRAFT_RESULT, during=during)
    monkeypatch.setattr(draft_module, "personalization_agent", agent)
    try:
        draft = await draft_module.OutreachDraftService.run_personalization(db, lead_id)
        return draft, None, agent
    except AppError as error:
        return None, error, agent


def _drafts(lead_id):
    with Session() as other:
        return OutreachDraftRepository.get_latest_by_lead(other, lead_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["GLOBAL", "EMAIL", "PHONE", "BUSINESS", "LEAD"])
async def test_listed_prospect_gets_no_draft(db, monkeypatch, clean_registry, scope):
    business_id, lead_id, email, phone = _listed_lead(db)
    target = {
        "GLOBAL": "*",
        "EMAIL": email,
        "PHONE": phone,
        "BUSINESS": str(business_id),
        "LEAD": str(lead_id),
    }[scope]
    DncService.add_dnc_entry(db, scope, target, reason="test")

    _, error, agent = await _prepare(db, monkeypatch, lead_id)

    assert (error.status_code, error.code) == (403, "DNC_BLOCKED")
    assert email not in error.message
    assert agent.contexts == []  # the agent never received the prospect
    assert _drafts(lead_id) is None


@pytest.mark.asyncio
async def test_unlisted_prospect_is_prepared_with_verified_state(
    db, monkeypatch, clean_registry
):
    _, lead_id, _, _ = _listed_lead(db)
    DncService.add_dnc_entry(db, "EMAIL", "someone-else@example.test")

    draft, error, agent = await _prepare(db, monkeypatch, lead_id)

    assert error is None and draft.approval_status == "PENDING_APPROVAL"
    assert agent.contexts[0].metadata["is_dnc"] is False


@pytest.mark.asyncio
async def test_dnc_lookup_failure_fails_closed(db, monkeypatch):
    _, lead_id = _business_and_lead(db)

    def broken(*args, **kwargs):
        raise OperationalError("SELECT", {}, Exception("registry unavailable"))

    monkeypatch.setattr(DncService, "is_blocked", broken)

    _, error, agent = await _prepare(db, monkeypatch, lead_id)

    assert (error.status_code, error.code) == (503, "DNC_UNVERIFIED")
    assert agent.contexts == []
    assert _drafts(lead_id) is None


@pytest.mark.asyncio
async def test_prospect_listed_while_the_agent_runs_gets_no_draft(
    db, monkeypatch, clean_registry
):
    _, lead_id, email, _ = _listed_lead(db)

    def list_prospect():
        with Session() as other:
            DncService.add_dnc_entry(other, "EMAIL", email)

    _, error, _ = await _prepare(db, monkeypatch, lead_id, during=list_prospect)

    assert error.code == "DNC_BLOCKED"
    assert _drafts(lead_id) is None


# --- research and audit jobs -----------------------------------------------------


def _job(db, kind):
    business_id, _ = _business_and_lead(db)
    business = db.get(Business, business_id)
    business.website_url = "https://example.test"
    db.commit()
    if kind == "research":
        return ResearchService.create_job(db, business_id, sections=["ALL"]).id
    return AuditService.create_job(db, business_id).id


def _probe_external(monkeypatch, kind, seen, during=None):
    """Wrap the mock provider or runner, recording the pool at call time."""
    service = ResearchService if kind == "research" else AuditService
    getter = "get_provider" if kind == "research" else "get_runner"
    method = "research" if kind == "research" else "run_audit"
    real = getattr(service, getter)("MOCK")
    original = getattr(real, method)

    async def call(*args, **kwargs):
        seen.append(engine.pool.checkedout())
        if during:
            during()
        return await original(*args, **kwargs)

    monkeypatch.setattr(real, method, call)
    monkeypatch.setattr(service, getter, lambda *_: real)
    return service


def _stored(kind, job_id):
    model, result = (
        (ResearchJob, ResearchRecord)
        if kind == "research"
        else (AuditJob, BusinessAudit)
    )
    column = result.research_job_id if kind == "research" else result.audit_job_id
    with Session() as other:
        count = other.query(result).filter(column == job_id).count()
        return other.get(model, job_id).status, count


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["research", "audit"])
async def test_job_holds_no_connection_during_external_call(db, monkeypatch, kind):
    job_id = _job(db, kind)
    held: list[int] = []
    service = _probe_external(monkeypatch, kind, held)

    job = await service.run_job(db, job_id)

    assert held == [0]
    assert job.status == "COMPLETED" and inspect_orm(job).detached
    assert _stored(kind, job_id)[1] > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["research", "audit"])
async def test_job_cancelled_during_external_call_stores_nothing(
    db, monkeypatch, kind
):
    job_id = _job(db, kind)

    def cancel():
        with Session() as other:
            service.cancel_job(other, job_id)

    service = _probe_external(monkeypatch, kind, [], during=cancel)

    with pytest.raises(AppError) as raised:
        await service.run_job(db, job_id)

    assert raised.value.status_code == 409
    assert _stored(kind, job_id) == ("CANCELLED", 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["research", "audit"])
async def test_job_external_failure_marks_it_failed(db, monkeypatch, kind):
    job_id = _job(db, kind)

    def fail():
        raise TimeoutError("provider timed out")

    service = _probe_external(monkeypatch, kind, [], during=fail)

    job = await service.run_job(db, job_id)

    assert job.status == "FAILED"
    assert _stored(kind, job_id) == ("FAILED", 0)
    assert engine.pool.checkedout() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["research", "audit"])
async def test_agent_run_holds_no_connection_during_agent(db, monkeypatch, kind):
    job_id = _job(db, kind)
    task = research_task if kind == "research" else audit_task
    held: list[int] = []

    async def run(context):
        held.append(engine.pool.checkedout())
        return SimpleNamespace(status="COMPLETED", result={}, confidence=None)

    monkeypatch.setattr(global_registry.get(f"{kind}_agent"), "run", run)

    await getattr(task, f"execute_{kind}_task")(db, job_id)

    assert held == [0]
    assert _stored(kind, job_id)[0] == "COMPLETED"
