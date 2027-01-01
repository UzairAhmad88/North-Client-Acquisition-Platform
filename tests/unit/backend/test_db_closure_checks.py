"""Rollback of the signature, draft-risk and qualification writes, and route results."""

import asyncio
import threading
import uuid
from functools import partial
from types import SimpleNamespace

import app.models  # noqa: F401
import pytest
from app.api.deps import get_current_user, get_db
from app.core import database as database_module
from app.main import app as fastapi_app
from app.models.agent import AgentRun
from app.models.audit import AuditJob
from app.models.base import Base
from app.models.business import Business
from app.models.contract import Contract, ContractSignature
from app.models.lead import Lead
from app.models.qualification import LeadQualification
from app.models.research import ResearchJob
from app.models.risk import RiskAssessment
from app.models.user import User
from app.services import contract as contract_module
from app.services import estimate as estimate_module
from app.services import proposal as proposal_module
from app.services import requirements as requirements_module
from app.services import risk as risk_module
from app.services import solution as solution_module
from app.services.audit import AuditService
from app.services.outreach import draft as draft_module
from app.services.research import ResearchService
from platform_membership import platform_headers
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

from workers.tasks import qualification as qualification_task


@pytest.fixture
def env(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'closure.db').as_posix()}",
        connect_args={"check_same_thread": False},
        poolclass=QueuePool,
    )
    with engine.begin() as connection:
        Base.metadata.create_all(bind=connection)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = factory()
    yield engine, factory, db
    db.close()
    engine.dispose()


def _base(db):
    business = Business(
        name="Closure",
        normalized_name="closure",
        email="closure@example.test",
        website_url="https://example.test",
    )
    user = User(
        email="closure-op@example.test",
        password_hash="x",
        full_name="Op",
        is_active=True,
    )
    db.add_all([business, user])
    db.commit()
    lead = Lead(title="Closure lead", business_id=business.id)
    db.add(lead)
    db.commit()
    return business.id, lead.id, user.id


@pytest.fixture
def fail_after_update():
    """Fail right after a model's UPDATE has been sent, before the commit."""
    registered = []

    def install(model, error):
        sent: list = []

        def broken(mapper, connection, target):
            sent.append(target.id)
            raise error

        event.listen(model, "after_update", broken)
        registered.append((model, broken))
        return sent

    yield install
    for model, listener in registered:
        event.remove(model, "after_update", listener)


async def _accepted_contract(db):
    business_id, lead_id, user_id = _base(db)
    requirements = requirements_module.RequirementsService
    solutions = solution_module.SolutionService
    estimates = estimate_module.EstimateService
    proposals = proposal_module.ProposalService
    contracts = contract_module.ContractService
    discovery = requirements.create_discovery_session(
        db, business_id=business_id, lead_id=lead_id, user_id=user_id
    ).id
    await requirements.analyze_discovery_session(db, discovery)
    solution = solutions.create_solution_design(
        db, discovery_session_id=discovery, user_id=user_id
    ).id
    await solutions.analyze_solution_design(db, solution)
    solutions.approve_solution_design(db, solution, user_id)
    estimate = estimates.create_estimate(db, solution_id=solution, user_id=user_id).id
    await estimates.calculate_estimate(db, estimate)
    estimates.approve_estimate(db, estimate, user_id)
    proposal = proposals.create_proposal(db, solution_id=solution, user_id=user_id).id
    await proposals.generate_proposal(db, proposal)
    proposals.approve_proposal(db, proposal, user_id)
    contract = contracts.create_contract(
        db, proposal_id=proposal, estimate_id=estimate, user_id=user_id
    ).id
    await contracts.generate_contract(db, contract)
    contracts.approve_contract_internally(db, contract, user_id)
    contracts.client_accept_contract(
        db,
        contract_id=contract,
        client_email="closure@example.test",
        acceptance_statement="I accept.",
    )
    db.commit()
    return contract


@pytest.mark.asyncio
async def test_signature_final_write_is_atomic(env, fail_after_update):
    engine, factory, db = env
    contract = await _accepted_contract(db)
    error = RuntimeError("write failed")
    sent = fail_after_update(Contract, error)

    with pytest.raises(RuntimeError) as raised:
        await contract_module.ContractService.complete_contract_signature(db, contract)

    assert raised.value is error and sent == [contract]
    assert engine.pool.checkedout() == 0 and not db.in_transaction()
    with factory() as other:
        assert other.get(Contract, contract).status != "SIGNED"
        records = other.query(ContractSignature).all()
    # the earlier, separately committed intent record stays and blocks a retry
    assert [(r.status, r.signed_at) for r in records] == [("PENDING", None)]


@pytest.mark.asyncio
async def test_draft_risk_write_is_atomic(env, monkeypatch):
    engine, factory, db = env
    _, lead_id, _ = _base(db)
    draft = await draft_module.OutreachDraftService.run_personalization(db, lead_id)
    error = RuntimeError("write failed")
    written: list = []

    def broken(session, *args, **kwargs):
        written.append(session.query(RiskAssessment).count())
        raise error

    with factory() as other:
        before = other.query(RiskAssessment).count()
        risk_level = other.get(draft_module.OutreachDraft, draft.id).risk_level
    monkeypatch.setattr(risk_module.OutreachDraftRepository, "update_draft", broken)

    with pytest.raises(RuntimeError) as raised:
        await risk_module.RiskService.evaluate_outreach_draft(
            db, draft.id, isolated=True
        )

    assert raised.value is error and written == [before + 1]
    assert engine.pool.checkedout() == 0 and not db.in_transaction()
    with factory() as other:
        assert other.query(RiskAssessment).count() == before
        assert other.get(draft_module.OutreachDraft, draft.id).risk_level == risk_level


@pytest.mark.asyncio
async def test_qualification_write_is_atomic(env, fail_after_update):
    engine, factory, db = env
    _, lead_id, user_id = _base(db)
    with factory() as other:
        status = other.get(Lead, lead_id).qualification_status
    error = RuntimeError("write failed")
    sent = fail_after_update(Lead, error)
    threads: set = set()

    def record(*args):
        threads.add(threading.get_ident())

    event.listen(db, "after_begin", record)
    event.listen(db, "after_flush", record)

    with pytest.raises(RuntimeError) as raised:
        await qualification_task.execute_qualification_task(db, lead_id, user_id)

    assert raised.value is error and sent == [lead_id]
    assert threads == {threading.get_ident()}  # request session stays put
    with factory() as other:
        assert other.query(LeadQualification).count() == 0
        assert other.get(Lead, lead_id).qualification_status == status
        assert [r.status for r in other.query(AgentRun)] == ["FAILED"]
    db.close()
    assert engine.pool.checkedout() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["research", "audit", "risk", "qualification"])
async def test_route_returns_success(env, kind):
    _, factory, db = env
    business_id, lead_id, user_id = _base(db)
    body = None
    if kind == "research":
        job = ResearchService.create_job(db, business_id, sections=["ALL"])
        url = f"/api/v1/research/jobs/{job.id}/run"
    elif kind == "audit":
        job = AuditService.create_job(db, business_id)
        url = f"/api/v1/audits/jobs/{job.id}/run"
    elif kind == "risk":
        drafts = draft_module.OutreachDraftService
        draft = await drafts.run_personalization(db, lead_id)
        url = "/api/v1/risk/check"
        body = {"artifact_id": str(draft.id), "artifact_type": "OUTREACH"}
    else:
        url = f"/api/v1/leads/{lead_id}/qualification/run"

    fastapi_app.dependency_overrides[get_db] = lambda: db
    fastapi_app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=user_id or uuid.uuid4(), role="ADMIN"
    )
    try:
        client = TestClient(fastapi_app)
        response = await asyncio.to_thread(client.post, url, json=body, headers=platform_headers(db))
    finally:
        fastapi_app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    with factory() as other:
        if kind in ("research", "audit"):
            model = ResearchJob if kind == "research" else AuditJob
            stored = other.get(model, job.id)
            assert data["id"] == str(job.id) and data["status"] == "COMPLETED"
            assert stored.status == "COMPLETED"
            assert data["business_id"] == str(business_id)
            assert data["completed_at"]
        elif kind == "risk":
            stored = other.get(RiskAssessment, uuid.UUID(data["id"]))
            assert data["artifact_id"] == str(draft.id)
            assert data["decision"] == stored.decision
            assert data["artifact_version"] == stored.artifact_version
        else:
            stored = other.get(LeadQualification, uuid.UUID(data["id"]))
            assert data["lead_id"] == str(lead_id) == str(stored.lead_id)
            assert data["decision"] == stored.decision


# --- runtime ownership -----------------------------------------------------------


def _record_threads(session) -> set:
    """Threads on which this session begins, queries, flushes or commits."""
    threads: set = set()

    def record(*args):
        threads.add(threading.get_ident())

    for name in ("after_begin", "do_orm_execute", "after_flush", "after_commit"):
        event.listen(session, name, record)
    return threads


@pytest.mark.asyncio
async def test_recorder_sees_a_session_used_on_another_thread(env):
    _, _, db = env
    threads = _record_threads(db)

    await asyncio.to_thread(db.execute, select(1))

    assert threads - {threading.get_ident()}


@pytest.mark.asyncio
async def test_request_session_stays_on_its_thread_in_every_path(env):
    _, _, db = env
    threads = _record_threads(db)

    contract = await _accepted_contract(db)  # the five generation paths
    await contract_module.ContractService.complete_contract_signature(db, contract)
    business_id, lead_id, user_id = (
        db.query(Business.id).scalar(),
        db.query(Lead.id).scalar(),
        db.query(User.id).scalar(),
    )
    db.commit()
    drafts = draft_module.OutreachDraftService
    draft = await drafts.run_personalization(db, lead_id)
    await risk_module.RiskService.evaluate_outreach_draft(db, draft.id, isolated=True)
    await qualification_task.execute_qualification_task(db, lead_id, user_id)
    job = ResearchService.create_job(db, business_id, sections=["ALL"])
    await ResearchService.run_job(db, job.id)
    audit = AuditService.create_job(db, business_id)
    await AuditService.run_job(db, audit.id)

    assert threads == {threading.get_ident()}


@pytest.mark.asyncio
@pytest.mark.parametrize("form", ["argument", "keyword partial", "bound method"])
async def test_unit_of_work_refuses_a_session(env, form):
    engine, _, db = env
    work, args = {
        "argument": (lambda session, other: None, (db,)),
        "keyword partial": (partial(lambda session, other: None, other=db), ()),
        "bound method": (lambda session, other: None, (db.commit,)),
    }[form]

    with pytest.raises(TypeError):
        await database_module.run_unit_of_work(engine, work, *args)

    assert engine.pool.checkedout() == 0
