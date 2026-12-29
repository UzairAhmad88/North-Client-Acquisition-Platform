"""Proposal Service layer managing proposal generation, versioning, Risk Engine validation, and approval."""

import uuid
from functools import partial
from datetime import datetime
from typing import Dict, List, Optional
from sqlalchemy.orm import Session

from agents.core.context import AgentContext
from agents.proposal.agent import proposal_agent
from app.core.database import load_detached, run_external_step, run_unit_of_work
from app.models.business import Business
from app.models.proposal import Proposal, ProposalItem, ProposalVersion
from app.models.solution import SolutionDeliverable, SolutionDesign, SolutionFeature
from app.repositories.proposal import ProposalRepository
from app.services.risk import RiskService


def _generate_proposal_inputs(db: Session, proposal_id: uuid.UUID) -> dict:
    obj = ProposalRepository.get_proposal(db, proposal_id)
    if not obj:
        raise ValueError(f"Proposal {proposal_id} not found")
    sol = db.query(SolutionDesign).filter(SolutionDesign.id == obj.solution_id).first()
    biz = db.query(Business).filter(Business.id == obj.business_id).first()
    features = (
        db.query(SolutionFeature).filter(SolutionFeature.solution_id == sol.id).all()
    )
    deliverables = (
        db.query(SolutionDeliverable)
        .filter(SolutionDeliverable.solution_id == sol.id)
        .all()
    )
    return {
        "business_id": obj.business_id,
        "version": obj.version,
        "status": obj.status,
        "proposal_type": obj.proposal_type,
        "business_name": biz.name if biz else "Client Business",
        "business_email": biz.email if biz else None,
        "solution": {
            "overview": sol.overview,
            "architecture_summary": sol.architecture_summary,
            "features": [
                {
                    "title": f.title,
                    "description": f.description,
                    "category": f.category,
                }
                for f in features
            ],
            "deliverables": [
                {"name": d.name, "description": d.description, "id": str(d.id)}
                for d in deliverables
            ],
            "assumptions": [
                {"assumption_text": "Client will provide branding and content assets."}
            ],
            "out_of_scope": ["Custom Mobile Native App", "Legacy Data Migration"],
            "optional_features": [],
        },
    }

def _store_proposal(db: Session, proposal_id: uuid.UUID, res_data: dict) -> None:
    prop_obj = ProposalRepository.get_proposal(db, proposal_id)


    prop_obj.title = res_data.get("title", prop_obj.title)
    prop_obj.summary = res_data.get("summary", prop_obj.summary)
    prop_obj.pricing_status = res_data.get("pricing_status", "PRICING_REQUIRES_HUMAN_REVIEW")
    prop_obj.content_hash = res_data.get("content_hash")
    prop_obj.status = "IN_REVIEW"
    prop_obj.version += 1

    # Create proposal items
    for item_dict in res_data.get("items", []):
        ProposalRepository.create_item(
            db,
            {
                "proposal_id": prop_obj.id,
                "description": item_dict["description"],
                "quantity": item_dict.get("quantity", 1.0),
                "unit": item_dict.get("unit", "project"),
                "is_optional": item_dict.get("is_optional", False),
                "price": item_dict.get("price"),
            },
        )

    # Create Version Snapshot
    ProposalRepository.create_version(
        db,
        {
            "proposal_id": prop_obj.id,
            "version": prop_obj.version,
            "content_hash": prop_obj.content_hash or "hash-v1",
            "sections_json": res_data.get("sections", []),
            "created_by_id": prop_obj.created_by_id,
        },
    )


class ProposalService:
    """Service layer for proposal generation, risk assessment, versioning, and human approval."""

    @staticmethod
    def create_proposal(
        db: Session, solution_id: uuid.UUID, proposal_type: str = "FULL", user_id: Optional[uuid.UUID] = None, title: Optional[str] = None
    ) -> Proposal:
        sol_obj = db.query(SolutionDesign).filter(SolutionDesign.id == solution_id).first()
        if not sol_obj:
            raise ValueError(f"SolutionDesign {solution_id} not found")

        biz = db.query(Business).filter(Business.id == sol_obj.business_id).first()
        biz_name = biz.name if biz else "Client Business"

        prop_data = {
            "solution_id": solution_id,
            "business_id": sol_obj.business_id,
            "lead_id": sol_obj.lead_id,
            "proposal_type": proposal_type,
            "title": title or f"Technical & Scope Proposal for {biz_name}",
            "summary": f"Proposal drafting in progress for {biz_name}.",
            "status": "DRAFT",
            "pricing_status": "PRICING_REQUIRES_HUMAN_REVIEW",
            "created_by_id": user_id,
        }
        return ProposalRepository.create_proposal(db, prop_data)

    @staticmethod
    def get_proposal(db: Session, proposal_id: uuid.UUID) -> Optional[Proposal]:
        return ProposalRepository.get_proposal(db, proposal_id)

    @staticmethod
    def list_proposals(db: Session, status: Optional[str] = None, limit: int = 50, offset: int = 0) -> List[Proposal]:
        return ProposalRepository.list_proposals(db, status=status, limit=limit, offset=offset)

    @staticmethod
    async def generate_proposal(db: Session, proposal_id: uuid.UUID) -> Proposal:
        """Nothing may be uncommitted on ``db``; its transaction is ended first.

        No transaction or connection is held while the agent is awaited. A
        concurrent change raises ConcurrentModificationError and writes nothing.
        The result is returned detached.
        """

        async def call(data: dict) -> dict:
            context = AgentContext(
                workflow_id=f"wf-prop-{str(proposal_id)[:8]}",
                task_id=f"task-prop-{str(proposal_id)[:8]}",
                agent_run_id=str(uuid.uuid4()),
                business_profile={"id": str(data["business_id"]), "name": data["business_name"]},
                metadata={
                    "solution_data": data["solution"],
                    "proposal_type": data["proposal_type"],
                },
            )
            return (await proposal_agent.run(context)).result

        bind, res_data = await run_external_step(
            db,
            read=partial(_generate_proposal_inputs, proposal_id=proposal_id),
            call=call,
            lock=(Proposal, proposal_id),
            write=lambda session, data: _store_proposal(session, proposal_id, data),
        )
        proposal = await run_unit_of_work(bind, load_detached, Proposal, proposal_id)

        # Risk evaluation after the commit, in its own units of work
        sections_text = "\n\n".join(
            f"## {s.get('title')}\n{s.get('content')}"
            for s in res_data.get("sections", [])
        )
        await RiskService.evaluate_artifact(
            db,
            artifact_type="PROPOSAL",
            artifact_id=proposal.id,
            business_id=proposal.business_id,
            content=sections_text,
            recipient_address=proposal.business.email or "client@business.com",
            metadata={
                "unsupported_claims": [
                    c for c in res_data.get("claims", []) if not c.get("is_supported")
                ]
            },
        )
        return await run_unit_of_work(bind, load_detached, Proposal, proposal_id)

    @staticmethod
    def approve_proposal(db: Session, proposal_id: uuid.UUID, user_id: uuid.UUID) -> Proposal:
        prop_obj = ProposalRepository.get_proposal(db, proposal_id)
        if not prop_obj:
            raise ValueError(f"Proposal {proposal_id} not found")

        prop_obj.status = "APPROVED"
        prop_obj.approved_by_id = user_id
        prop_obj.approved_at = datetime.utcnow()
        prop_obj.version += 1

        db.commit()
        db.refresh(prop_obj)
        return prop_obj
