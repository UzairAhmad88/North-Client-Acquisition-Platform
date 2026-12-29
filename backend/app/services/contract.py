"""Contract Service layer managing contract generation, Risk Engine evaluation, client acceptance, signatures, and locked baselines."""

import json
import uuid
from datetime import datetime
from typing import Dict, List, NamedTuple, Optional
from sqlalchemy import select
from sqlalchemy.orm import Session

from agents.contracts.agent import contract_agent
from agents.core.context import AgentContext
from app.core.database import (
    ConcurrentModificationError,
    load_detached,
    lock_row,
    release_session,
    run_unit_of_work,
)
from app.models.business import Business
from app.models.contract import (
    Contract,
    ContractBaseline,
    ContractDiscrepancy,
    ContractSection,
    ContractSignature,
    ContractVersion,
)
from app.models.estimate import ProjectEstimate
from app.models.proposal import Proposal, ProposalItem
from app.models.solution import SolutionDeliverable, SolutionDesign, SolutionFeature
from app.repositories.contract import ContractRepository
from app.services.risk import RiskService
from integrations.signature.models import SignatureRequest
from integrations.signature.service import SignatureService


class _GenerationSnapshot(NamedTuple):
    contract_key: uuid.UUID
    business_key: uuid.UUID
    business_name: str
    recipient_address: Optional[str]
    contract_number: str
    proposal_data: dict
    estimate_data: dict
    solution_data: dict
    fingerprint: str


def _unordered(rows: list) -> list:
    return sorted(str(row) for row in rows)


def _generation_snapshot(db: Session, contract_id: uuid.UUID) -> _GenerationSnapshot:
    """Read everything the agent depends on, as plain values."""
    contract_obj = ContractRepository.get_contract(db, contract_id)
    if not contract_obj:
        raise ValueError(f"Contract {contract_id} not found")

    prop = db.query(Proposal).filter(Proposal.id == contract_obj.proposal_id).first()
    est = (
        db.query(ProjectEstimate)
        .filter(ProjectEstimate.id == contract_obj.estimate_id)
        .first()
    )
    sol = (
        db.query(SolutionDesign)
        .filter(SolutionDesign.id == contract_obj.solution_id)
        .first()
    )
    biz = db.query(Business).filter(Business.id == contract_obj.business_id).first()
    biz_name = biz.name if biz else "Client Business"
    recipient = biz.email if biz else "client@business.com"

    features = (
        db.query(SolutionFeature).filter(SolutionFeature.solution_id == sol.id).all()
    )
    deliverables = (
        db.query(SolutionDeliverable)
        .filter(SolutionDeliverable.solution_id == sol.id)
        .all()
    )

    proposal_data = {
        "summary": prop.summary,
        "pricing_status": prop.pricing_status,
        "version": prop.version,
    }
    estimate_data = {
        "recommended_min": est.recommended_min,
        "recommended_max": est.recommended_max,
        "version": est.version,
    }
    features_data = [
        {"title": f.title, "description": f.description, "category": f.category}
        for f in features
    ]
    deliverables_data = [
        {"name": d.name, "description": d.description} for d in deliverables
    ]
    solution_data = {
        "features": features_data,
        "deliverables": deliverables_data,
        "out_of_scope": ["Custom Native Mobile App", "Legacy Data Migration"],
    }
    fingerprint = json.dumps(
        [
            contract_obj.version,
            contract_obj.status,
            contract_obj.contract_number,
            sol.version,
            biz_name,
            recipient,
            proposal_data,
            estimate_data,
            _unordered(features_data),
            _unordered(deliverables_data),
        ],
        sort_keys=True,
        default=str,
    )
    return _GenerationSnapshot(
        contract_obj.id,
        contract_obj.business_id,
        biz_name,
        recipient,
        contract_obj.contract_number,
        proposal_data,
        estimate_data,
        solution_data,
        fingerprint,
    )


def _lock_generation_rows(db: Session, contract_id: uuid.UUID) -> None:
    """SELECT ... FOR UPDATE on bare columns, in a fixed order, until commit.

    Locking an ORM entity would add its joined relationships, and PostgreSQL rejects
    FOR UPDATE on the nullable side of an outer join. SQLite ignores FOR UPDATE.
    """
    keys = db.execute(
        select(
            Contract.proposal_id,
            Contract.estimate_id,
            Contract.solution_id,
            Contract.business_id,
        )
        .where(Contract.id == contract_id)
        .with_for_update()
    ).first()
    if keys is None:
        raise ValueError(f"Contract {contract_id} not found")
    models = (Proposal, ProjectEstimate, SolutionDesign, Business)
    for model, key in zip(models, keys):
        db.execute(select(model.id).where(model.id == key).with_for_update())


def _persist_generated_contract(
    db: Session, snapshot: _GenerationSnapshot, res_data: dict
) -> None:
    """Lock, revalidate, write every artifact and commit once."""
    _lock_generation_rows(db, snapshot.contract_key)
    current = _generation_snapshot(db, snapshot.contract_key)
    if current.fingerprint != snapshot.fingerprint:
        raise ConcurrentModificationError(
            f"Contract {snapshot.contract_key} or its sources changed while it was "
            "being generated; nothing was written."
        )

    contract_obj = ContractRepository.get_contract(db, snapshot.contract_key)
    contract_obj.title = res_data.get("title", contract_obj.title)
    contract_obj.summary = res_data.get("summary", contract_obj.summary)
    contract_obj.content_hash = res_data.get("content_hash")
    contract_obj.status = "IN_REVIEW"
    contract_obj.version += 1

    for sec_dict in res_data.get("sections", []):
        db.add(
            ContractSection(
                contract_id=contract_obj.id,
                title=sec_dict["title"],
                section_type=sec_dict["section_type"],
                content=sec_dict["content"],
                order_index=sec_dict.get("order_index", 0),
            )
        )
    for disc_dict in res_data.get("discrepancies", []):
        db.add(
            ContractDiscrepancy(
                contract_id=contract_obj.id,
                discrepancy_type=disc_dict["discrepancy_type"],
                description=disc_dict["description"],
                severity=disc_dict.get("severity", "HIGH"),
                status="DETECTED",
            )
        )
    db.add(
        ContractVersion(
            contract_id=contract_obj.id,
            version=contract_obj.version,
            content_hash=contract_obj.content_hash or "hash-v1",
            sections_json=res_data.get("sections", []),
            source_proposal_version=current.proposal_data["version"],
            source_estimate_version=current.estimate_data["version"],
            source_solution_version=contract_obj.solution.version,
            source_requirements_version=1,
            created_by_id=contract_obj.created_by_id,
        )
    )
    db.commit()


def _load_generated_contract(db: Session, contract_key: uuid.UUID) -> Contract:
    """Load the result, with what the response needs, to be returned detached."""
    contract_obj = ContractRepository.get_contract(db, contract_key)
    for name in ("sections", "discrepancies", "baselines"):
        getattr(contract_obj, name)
    return contract_obj


def _begin_signature(db: Session, contract_id: uuid.UUID):
    lock_row(db, Contract, contract_id)
    contract_obj = ContractRepository.get_contract(db, contract_id)
    if not contract_obj:
        raise ValueError(f"Contract {contract_id} not found")
    pending = (
        db.query(ContractSignature)
        .filter(
            ContractSignature.contract_id == contract_obj.id,
            ContractSignature.status == "PENDING",
        )
        .first()
    )
    if pending or contract_obj.status == "SIGNED":
        raise ConcurrentModificationError(
            "This contract is already signed or has a signature in progress."
        )
    biz = db.query(Business).filter(Business.id == contract_obj.business_id).first()
    request = SignatureRequest(
        contract_id=str(contract_obj.id),
        signer_email=biz.email if biz else "client@business.com",
        signer_name=biz.name if biz else "Client Signer",
        document_title=contract_obj.title,
        content_hash=contract_obj.content_hash or "hash-v1",
    )
    record = ContractSignature(
        contract_id=contract_obj.id,
        provider_name="mock",
        provider_request_id=f"pending-{uuid.uuid4()}",
        signer_email=request.signer_email,
        status="PENDING",
    )
    db.add(record)
    db.commit()
    return request, record.id


def _fail_signature(db: Session, signature_key: uuid.UUID) -> None:
    db.get(ContractSignature, signature_key).status = "FAILED"
    db.commit()


def _finish_signature(
    db: Session,
    contract_id: uuid.UUID,
    signature_key: uuid.UUID,
    signed_hash: str,
    provider_request_id: str,
) -> None:
    lock_row(db, Contract, contract_id)
    contract_obj = ContractRepository.get_contract(db, contract_id)
    record = db.get(ContractSignature, signature_key)
    record.provider_request_id = provider_request_id
    if (contract_obj.content_hash or "hash-v1") != signed_hash:
        record.status = "NEEDS_RECONCILIATION"
        db.commit()
        raise ConcurrentModificationError(
            "The contract changed while it was being signed; it was not marked signed."
        )
    record.status = "SIGNED"
    record.signed_at = datetime.utcnow()
    contract_obj.status = "SIGNED"
    db.commit()


class ContractService:
    """Service layer for contract drafting, risk evaluation, operator approval, client acceptance, signature execution, and baseline locking."""

    @staticmethod
    def create_contract(
        db: Session, proposal_id: uuid.UUID, estimate_id: uuid.UUID, user_id: Optional[uuid.UUID] = None, title: Optional[str] = None
    ) -> Contract:
        prop = db.query(Proposal).filter(Proposal.id == proposal_id).first()
        if not prop:
            raise ValueError(f"Proposal {proposal_id} not found")

        est = db.query(ProjectEstimate).filter(ProjectEstimate.id == estimate_id).first()
        if not est:
            raise ValueError(f"ProjectEstimate {estimate_id} not found")

        biz = db.query(Business).filter(Business.id == prop.business_id).first()
        biz_name = biz.name if biz else "Client Business"
        contract_number = f"CTR-2026-{str(uuid.uuid4())[:6].upper()}"

        contract_data = {
            "proposal_id": proposal_id,
            "estimate_id": estimate_id,
            "solution_id": prop.solution_id,
            "business_id": prop.business_id,
            "lead_id": prop.lead_id,
            "contract_number": contract_number,
            "title": title or f"Technical Services Agreement - {biz_name}",
            "summary": f"Technical services contract drafting in progress for {biz_name}.",
            "status": "DRAFT",
            "pricing_status": prop.pricing_status,
            "risk_status": "PENDING_REVIEW",
            "currency": "USD",
            "total_amount": est.recommended_min,
            "created_by_id": user_id,
        }
        return ContractRepository.create_contract(db, contract_data)

    @staticmethod
    def get_contract(db: Session, contract_id: uuid.UUID) -> Optional[Contract]:
        return ContractRepository.get_contract(db, contract_id)

    @staticmethod
    def list_contracts(db: Session, status: Optional[str] = None, limit: int = 50, offset: int = 0) -> List[Contract]:
        return ContractRepository.list_contracts(db, status=status, limit=limit, offset=offset)

    @staticmethod
    async def generate_contract(db: Session, contract_id: uuid.UUID) -> Contract:
        """Generate contract sections with the ContractAgent and persist them.

        The caller must have nothing uncommitted on ``db``; its transaction is ended
        first. Each database step below is a complete unit of work in one worker
        thread, and no transaction or connection is held while anything is awaited:
          1. read a snapshot of the inputs;
          2. await the ContractAgent;
          3. lock, revalidate against the snapshot, write and commit once. A concurrent
             change raises ConcurrentModificationError and writes nothing;
          4. evaluate risk after that commit, in its own units of work.
        """
        bind = release_session(db)
        snapshot = await run_unit_of_work(bind, _generation_snapshot, contract_id)

        context = AgentContext(
            workflow_id=f"wf-ctr-{str(contract_id)[:8]}",
            task_id=f"task-ctr-{str(contract_id)[:8]}",
            agent_run_id=str(uuid.uuid4()),
            business_profile={
                "id": str(snapshot.business_key),
                "name": snapshot.business_name,
            },
            metadata={
                "contract_number": snapshot.contract_number,
                "proposal_data": snapshot.proposal_data,
                "estimate_data": snapshot.estimate_data,
                "solution_data": snapshot.solution_data,
            },
        )
        agent_result = await contract_agent.run(context)
        res_data = agent_result.result

        await run_unit_of_work(bind, _persist_generated_contract, snapshot, res_data)

        sections_text = "\n\n".join(
            f"## {s.get('title')}\n{s.get('content')}"
            for s in res_data.get("sections", [])
        )
        await RiskService.evaluate_artifact(
            db,
            artifact_type="CONTRACT",
            artifact_id=snapshot.contract_key,
            business_id=snapshot.business_key,
            content=sections_text,
            recipient_address=snapshot.recipient_address,
            metadata={"discrepancies": res_data.get("discrepancies", [])},
        )
        return await run_unit_of_work(
            bind, _load_generated_contract, snapshot.contract_key
        )

    @staticmethod
    def approve_contract_internally(db: Session, contract_id: uuid.UUID, user_id: uuid.UUID, reason: str = "Operator approved contract draft") -> Contract:
        contract_obj = ContractRepository.get_contract(db, contract_id)
        if not contract_obj:
            raise ValueError(f"Contract {contract_id} not found")

        contract_obj.status = "READY_FOR_CLIENT"
        contract_obj.approved_by_id = user_id
        contract_obj.approved_at = datetime.utcnow()

        ContractRepository.create_approval(
            db,
            {
                "contract_id": contract_obj.id,
                "version": contract_obj.version,
                "status": "APPROVED",
                "approval_reason": reason,
                "content_hash": contract_obj.content_hash or "hash-v1",
                "approved_by_id": user_id,
            },
        )

        db.commit()
        db.refresh(contract_obj)
        return contract_obj

    @staticmethod
    def client_accept_contract(db: Session, contract_id: uuid.UUID, client_email: str, acceptance_statement: str) -> Contract:
        contract_obj = ContractRepository.get_contract(db, contract_id)
        if not contract_obj:
            raise ValueError(f"Contract {contract_id} not found")

        contract_obj.status = "CLIENT_APPROVED"

        ContractRepository.create_client_acceptance(
            db,
            {
                "contract_id": contract_obj.id,
                "version": contract_obj.version,
                "status": "APPROVED",
                "acceptance_statement": acceptance_statement,
                "client_email": client_email,
                "content_hash": contract_obj.content_hash or "hash-v1",
                "accepted_at": datetime.utcnow(),
            },
        )

        db.commit()
        db.refresh(contract_obj)
        return contract_obj

    @staticmethod
    async def complete_contract_signature(db: Session, contract_id: uuid.UUID) -> Contract:
        """Sign the contract through the signature provider.

        A PENDING record is committed before the provider is called, so a second
        request cannot sign concurrently, and nothing is open during the call. A
        PENDING record left by a crash blocks retries until it is reconciled.
        """
        bind = release_session(db)
        request, signature_key = await run_unit_of_work(
            bind, _begin_signature, contract_id
        )
        try:
            started = await SignatureService.request_signature(request)
            done = await SignatureService.complete_signature(started.provider_request_id)
        except Exception:
            await run_unit_of_work(bind, _fail_signature, signature_key)
            raise
        await run_unit_of_work(
            bind,
            _finish_signature,
            contract_id,
            signature_key,
            request.content_hash,
            done.provider_request_id,
        )
        return await run_unit_of_work(bind, load_detached, Contract, contract_id)

    @staticmethod
    def lock_contract_baseline(db: Session, contract_id: uuid.UUID) -> ContractBaseline:
        contract_obj = ContractRepository.get_contract(db, contract_id)
        if not contract_obj:
            raise ValueError(f"Contract {contract_id} not found")

        prop = db.query(Proposal).filter(Proposal.id == contract_obj.proposal_id).first()
        est = db.query(ProjectEstimate).filter(ProjectEstimate.id == contract_obj.estimate_id).first()
        sol = db.query(SolutionDesign).filter(SolutionDesign.id == contract_obj.solution_id).first()

        contract_obj.status = "ACTIVE"

        baseline = ContractRepository.create_baseline(
            db,
            {
                "contract_id": contract_obj.id,
                "contract_version": contract_obj.version,
                "requirements_version": 1,
                "solution_version": sol.version if sol else 1,
                "estimate_version": est.version if est else 1,
                "proposal_version": prop.version if prop else 1,
                "scope_hash": contract_obj.content_hash or "scope-hash",
                "commercial_hash": contract_obj.content_hash or "comm-hash",
                "contract_hash": contract_obj.content_hash or "contract-hash",
                "is_locked": True,
                "locked_at": datetime.utcnow(),
            },
        )

        db.commit()
        db.refresh(contract_obj)
        return baseline
