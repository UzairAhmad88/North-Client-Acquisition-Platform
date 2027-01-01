"""Transaction boundaries of the generation, signature, risk and qualification paths."""

import asyncio
import uuid
from types import SimpleNamespace

import app.models  # noqa: F401
import pytest
from app.api.deps import get_current_user, get_db
from app.core.exceptions import AppError
from app.main import app as fastapi_app
from app.models.base import Base
from app.models.business import Business
from app.models.contract import Contract, ContractSignature
from app.models.estimate import EstimateWorkItem, ProjectEstimate
from app.models.lead import Lead
from app.models.proposal import Proposal, ProposalItem
from app.models.qualification import LeadQualification
from app.models.requirements import ClientRequirement, DiscoverySession
from app.models.solution import SolutionDesign, SolutionFeature
from app.models.user import User
from app.services import contract as contract_module
from app.services import estimate as estimate_module
from app.services import proposal as proposal_module
from app.services import requirements as requirements_module
from app.services import risk as risk_module
from app.services import solution as solution_module
from app.services.outreach import draft as draft_module
from platform_membership import platform_headers
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

from agents.core.registry import global_registry
from integrations.signature.service import SignatureService
from workers.tasks import qualification as qualification_task


@pytest.fixture
def env(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'paths.db').as_posix()}",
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


def _count(factory, model):
    with factory() as other:
        return other.query(model).count()


def _probe(monkeypatch, owner, name, engine, held, during=None):
    """Wrap an external async call: record the pool, optionally change data."""
    original = getattr(owner, name)

    async def call(*args, **kwargs):
        held.append(engine.pool.checkedout())
        if during:
            during()
        return await original(*args, **kwargs)

    monkeypatch.setattr(owner, name, call)


def _base(db):
    business = Business(
        name="Paths", normalized_name="paths", email="paths@example.test"
    )
    user = User(
        email="paths-op@example.test",
        password_hash="x",
        full_name="Op",
        is_active=True,
    )
    db.add_all([business, user])
    db.commit()
    lead = Lead(title="Paths lead", business_id=business.id)
    db.add(lead)
    db.commit()
    return business.id, lead.id, user.id


async def _chain(db, stop):
    """Build requirements -> ... up to (not including) the step named ``stop``."""
    business_id, lead_id, user_id = _base(db)
    requirements = requirements_module.RequirementsService
    solutions = solution_module.SolutionService
    estimates = estimate_module.EstimateService
    proposals = proposal_module.ProposalService
    contracts = contract_module.ContractService

    discovery = requirements.create_discovery_session(
        db, business_id=business_id, lead_id=lead_id, user_id=user_id
    ).id
    if stop == "requirements":
        return discovery
    await requirements.analyze_discovery_session(db, discovery)
    solution = solutions.create_solution_design(
        db, discovery_session_id=discovery, user_id=user_id
    ).id
    if stop == "solution":
        return solution
    await solutions.analyze_solution_design(db, solution)
    solutions.approve_solution_design(db, solution, user_id)
    estimate = estimates.create_estimate(db, solution_id=solution, user_id=user_id).id
    if stop == "estimate":
        return estimate
    await estimates.calculate_estimate(db, estimate)
    estimates.approve_estimate(db, estimate, user_id)
    proposal = proposals.create_proposal(db, solution_id=solution, user_id=user_id).id
    if stop == "proposal":
        return proposal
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
        client_email="paths@example.test",
        acceptance_statement="I accept.",
    )
    db.commit()
    return contract


GENERATIONS = {
    "requirements": (
        requirements_module,
        "requirements_agent",
        "RequirementsService",
        "analyze_discovery_session",
        DiscoverySession,
        ClientRequirement,
    ),
    "solution": (
        solution_module,
        "solution_agent",
        "SolutionService",
        "analyze_solution_design",
        SolutionDesign,
        SolutionFeature,
    ),
    "estimate": (
        estimate_module,
        "estimation_agent",
        "EstimateService",
        "calculate_estimate",
        ProjectEstimate,
        EstimateWorkItem,
    ),
    "proposal": (
        proposal_module,
        "proposal_agent",
        "ProposalService",
        "generate_proposal",
        Proposal,
        ProposalItem,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(GENERATIONS))
async def test_generation_holds_nothing_during_external_work(env, monkeypatch, kind):
    engine, factory, db = env
    module, agent, service, method, _model, child = GENERATIONS[kind]
    key = await _chain(db, kind)
    held: list[int] = []
    _probe(monkeypatch, getattr(module, agent), "run", engine, held)
    _probe(monkeypatch, risk_module.RiskEngine, "assess", engine, held)

    result = await getattr(getattr(module, service), method)(db, key)

    assert held and set(held) == {0}
    assert result.version == 2
    assert _count(factory, child) > 0


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(GENERATIONS))
async def test_generation_rejects_a_concurrent_change(env, monkeypatch, kind):
    engine, factory, db = env
    module, agent, service, method, model, child = GENERATIONS[kind]
    key = await _chain(db, kind)

    def change():
        with factory() as other:
            row = other.get(model, key)
            row.version += 1
            other.commit()

    _probe(monkeypatch, getattr(module, agent), "run", engine, [], during=change)

    with pytest.raises(AppError) as raised:
        await getattr(getattr(module, service), method)(db, key)

    assert raised.value.status_code == 409
    assert _count(factory, child) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind, repository, failing",
    [
        ("requirements", "RequirementsRepository", "create_question"),
        ("solution", "SolutionRepository", "create_assumption"),
        ("estimate", "EstimateRepository", "create_version"),
        ("proposal", "ProposalRepository", "create_version"),
    ],
)
async def test_generation_failure_mid_write_leaves_nothing(
    env, monkeypatch, kind, repository, failing
):
    _engine, factory, db = env
    module, _, service, method, model, child = GENERATIONS[kind]
    key = await _chain(db, kind)

    def broken(*args, **kwargs):
        raise RuntimeError("write failed")

    monkeypatch.setattr(getattr(module, repository), failing, broken)

    with pytest.raises(RuntimeError):
        await getattr(getattr(module, service), method)(db, key)

    assert _count(factory, child) == 0
    with factory() as other:
        assert other.get(model, key).version == 1


@pytest.mark.asyncio
async def test_signature_holds_nothing_and_cannot_be_repeated(env, monkeypatch):
    engine, factory, db = env
    contract = await _chain(db, "signature")
    service = contract_module.ContractService
    held: list[int] = []
    attempts: list = []
    original = SignatureService.request_signature

    async def request(payload):
        held.append(engine.pool.checkedout())
        with factory() as other:
            with pytest.raises(AppError) as second:
                await service.complete_contract_signature(other, contract)
            attempts.append(second.value.status_code)
        return await original(payload)

    monkeypatch.setattr(SignatureService, "request_signature", request)

    signed = await service.complete_contract_signature(db, contract)

    assert held == [0] and attempts == [409]
    assert signed.status == "SIGNED"
    assert _count(factory, ContractSignature) == 1


@pytest.mark.asyncio
async def test_signature_provider_failure_allows_a_retry(env, monkeypatch):
    _engine, factory, db = env
    contract = await _chain(db, "signature")
    service = contract_module.ContractService
    original = SignatureService.request_signature

    async def request(payload):
        raise TimeoutError("provider timed out")

    monkeypatch.setattr(SignatureService, "request_signature", request)
    with pytest.raises(TimeoutError):
        await service.complete_contract_signature(db, contract)
    with factory() as other:
        assert other.get(Contract, contract).status != "SIGNED"
        assert [s.status for s in other.query(ContractSignature)] == ["FAILED"]

    monkeypatch.setattr(SignatureService, "request_signature", original)
    assert (await service.complete_contract_signature(db, contract)).status == "SIGNED"


@pytest.mark.asyncio
@pytest.mark.parametrize("edit", [False, True])
async def test_outreach_risk_evaluation_is_isolated(env, monkeypatch, edit):
    engine, factory, db = env
    _, lead_id, _ = _base(db)
    drafts = draft_module.OutreachDraftService
    draft = await drafts.run_personalization(db, lead_id)
    held: list[int] = []

    def change():
        if edit:
            with factory() as other:
                other.get(draft_module.OutreachDraft, draft.id).body = "edited"
                other.commit()

    _probe(monkeypatch, risk_module.RiskEngine, "assess", engine, held, during=change)
    evaluate = risk_module.RiskService.evaluate_outreach_draft

    if edit:
        with pytest.raises(AppError) as raised:
            await evaluate(db, draft.id, isolated=True)
        assert raised.value.status_code == 409
    else:
        assert (await evaluate(db, draft.id, isolated=True)).artifact_type == "OUTREACH"
    assert held == [0]


@pytest.mark.asyncio
async def test_qualification_holds_nothing_during_the_agent(env, monkeypatch):
    engine, factory, db = env
    _, lead_id, user_id = _base(db)
    held: list[int] = []
    agent = global_registry.get("qualification_agent")
    _probe(monkeypatch, agent, "run", engine, held)

    await qualification_task.execute_qualification_task(db, lead_id, user_id)

    assert held == [0]
    assert _count(factory, LeadQualification) == 1


@pytest.mark.asyncio
async def test_qualification_rejects_a_lead_changed_during_the_agent(env, monkeypatch):
    engine, factory, db = env
    _, lead_id, user_id = _base(db)

    def change():
        with factory() as other:
            other.get(Lead, lead_id).qualification_status = "NEEDS_REVIEW"
            other.commit()

    agent = global_registry.get("qualification_agent")
    _probe(monkeypatch, agent, "run", engine, [], during=change)

    with pytest.raises(AppError) as raised:
        await qualification_task.execute_qualification_task(db, lead_id, user_id)

    assert raised.value.status_code == 409
    assert _count(factory, LeadQualification) == 0


@pytest.mark.asyncio
async def test_contract_changed_while_signing_is_not_marked_signed(env, monkeypatch):
    engine, factory, db = env
    contract = await _chain(db, "signature")

    def change():
        with factory() as other:
            other.get(Contract, contract).content_hash = "edited"
            other.commit()

    _probe(monkeypatch, SignatureService, "request_signature", engine, [], change)

    with pytest.raises(AppError) as raised:
        await contract_module.ContractService.complete_contract_signature(db, contract)

    assert raised.value.status_code == 409
    with factory() as other:
        assert other.get(Contract, contract).status != "SIGNED"
        statuses = [s.status for s in other.query(ContractSignature)]
    assert statuses == ["NEEDS_RECONCILIATION"]


@pytest.mark.asyncio
async def test_route_returns_409_for_a_concurrent_change(env, monkeypatch):
    engine, factory, db = env
    key = await _chain(db, "estimate")

    def change():
        with factory() as other:
            other.get(ProjectEstimate, key).version += 1
            other.commit()

    agent = estimate_module.estimation_agent
    _probe(monkeypatch, agent, "run", engine, [], during=change)
    fastapi_app.dependency_overrides[get_db] = lambda: db
    fastapi_app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=uuid.uuid4(), role="ADMIN"
    )
    try:
        url = f"/api/v1/estimates/{key}/calculate"
        response = await asyncio.to_thread(TestClient(fastapi_app).post, url, headers=platform_headers(db))
    finally:
        fastapi_app.dependency_overrides.clear()

    assert response.status_code == 409, response.text


ROUTES = {
    "requirements": "/api/v1/discovery-sessions/{}/analyze",
    "solution": "/api/v1/solutions/{}/analyze",
    "estimate": "/api/v1/estimates/{}/calculate",
    "proposal": "/api/v1/proposals/{}/generate",
    "signature": "/api/v1/contracts/{}/sign",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        pytest.param(
            kind,
            marks=pytest.mark.xfail(
                strict=True,
                reason="Pre-existing: ProposalVersion.sections_json holds a list but "
                "the response schema requires an object",
            ),
        )
        if kind == "proposal"
        else kind
        for kind in ROUTES
    ],
)
async def test_route_serialises_each_detached_result(env, kind):
    _engine, _factory, db = env
    key = await _chain(db, kind)
    fastapi_app.dependency_overrides[get_db] = lambda: db
    fastapi_app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=uuid.uuid4(), role="ADMIN"
    )
    try:
        response = await asyncio.to_thread(
            TestClient(fastapi_app).post, ROUTES[kind].format(key), headers=platform_headers(db)
        )
    finally:
        fastapi_app.dependency_overrides.clear()

    assert response.status_code == 200, response.text
