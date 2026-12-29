"""Service operations for Personalization Agent orchestration and Outreach Draft management."""

import json
import uuid
from typing import Any, Dict, List, Optional
from sqlalchemy import select
from sqlalchemy.orm import Session

from agents.core.context import AgentContext
from agents.personalization import personalization_agent
from app.core.database import release_session, run_unit_of_work
from app.core.exceptions import AppError
from app.models.business import Business
from app.models.lead import Lead
from app.models.outreach import OutreachDraft
from app.models.qualification import LeadQualification
from app.models.recommendation import ServiceRecommendation
from app.models.research import ResearchRecord
from app.models.score import LeadScore
from app.repositories.outreach import OutreachDraftRepository
from app.services.outreach.dnc import DncService


def _ensure_contactable(db: Session, lead: Lead, business: Business) -> None:
    """Refuse to prepare outreach for a listed prospect, or when that is unknown.

    The registry has no tenant column, so every active entry applies to everyone.
    """
    emails = [business.email, lead.notes if "@" in str(lead.notes) else None]
    try:
        blocked = any(
            DncService.is_blocked(
                db,
                email=email,
                phone=business.phone,
                business_id=business.id,
                lead_id=lead.id,
            )[0]
            for email in [e for e in emails if e] or [None]
        )
    except Exception as exc:
        raise AppError(
            code="DNC_UNVERIFIED",
            message="Do-Not-Contact status could not be verified; nothing was created.",
            status_code=503,
        ) from exc
    if blocked:
        raise AppError(
            code="DNC_BLOCKED",
            message="This prospect is on the Do-Not-Contact registry.",
            status_code=403,
        )


def _personalization_inputs(db: Session, lead_id: uuid.UUID) -> Dict[str, Any]:
    """Read everything the agent depends on, as plain values."""
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise AppError(code="LEAD_NOT_FOUND", message="Lead not found", status_code=404)

    business = db.query(Business).filter(Business.id == lead.business_id).first()
    if not business:
        raise AppError(
            code="BUSINESS_NOT_FOUND",
            message="Associated Business not found",
            status_code=404,
        )

    _ensure_contactable(db, lead, business)

    records = (
        db.query(ResearchRecord)
        .filter(ResearchRecord.business_id == business.id)
        .all()
    )
    research_data = {
        "records": [
            {"fact_summary": r.fact_summary, "confidence": r.confidence}
            for r in records
        ]
    }

    audit_data: Dict[str, Any] = {"findings": []}
    if hasattr(business, "audits") and business.audits:
        audit_data["findings"] = [
            {
                "code": f.code,
                "title": f.title,
                "severity": f.severity,
                "description": f.description,
            }
            for f in business.audits[-1].findings
        ]

    score = (
        db.query(LeadScore)
        .filter(LeadScore.lead_id == lead.id)
        .order_by(LeadScore.created_at.desc())
        .first()
    )
    score_data = {"score": score.total_score, "band": score.band} if score else {}

    recs = (
        db.query(ServiceRecommendation)
        .filter(ServiceRecommendation.lead_id == lead.id)
        .all()
    )
    recommendations = [
        {
            "service_title": r.service_title,
            "relevance_band": r.relevance_band,
            "reason": r.reason,
        }
        for r in recs
    ]

    qual = (
        db.query(LeadQualification)
        .filter(LeadQualification.lead_id == lead.id)
        .order_by(LeadQualification.created_at.desc())
        .first()
    )
    qualification_data = {
        "decision": (
            qual.human_override_decision or qual.decision if qual else "UNKNOWN"
        ),
        "outreach_readiness": qual.outreach_readiness if qual else "UNKNOWN",
    }

    return {
        "lead_id": lead.id,
        "business_id": business.id,
        "business_profile": {
            "name": business.name,
            "website_url": business.website_url,
            "phone": business.phone,
            "email": business.email,
        },
        "lead_profile": {
            "title": lead.title,
            "contact_name": lead.title,
            "email": business.email,
            "phone": business.phone,
        },
        "research_data": research_data,
        "audit_data": audit_data,
        "score_data": score_data,
        "service_recommendations": recommendations,
        "qualification_data": qualification_data,
        "is_dnc": False,  # verified by _ensure_contactable, which raises otherwise
    }


def _fingerprint(inputs: Dict[str, Any]) -> str:
    """Order-independent form: the list queries have no ORDER BY."""
    stable = dict(
        inputs,
        research_data=sorted(map(str, inputs["research_data"]["records"])),
        audit_data=sorted(map(str, inputs["audit_data"]["findings"])),
        service_recommendations=sorted(map(str, inputs["service_recommendations"])),
    )
    return json.dumps(stable, sort_keys=True, default=str)


def _persist_draft(
    db: Session,
    inputs: Dict[str, Any],
    res_payload: Dict[str, Any],
    options: Dict[str, Any],
) -> OutreachDraft:
    """Lock, revalidate, compute the version and persist in one commit."""
    lead_key, business_key = inputs["lead_id"], inputs["business_id"]
    # Bare-column locks (PostgreSQL), held until the commit so that two runs cannot
    # take the same version. SQLite ignores FOR UPDATE.
    db.execute(select(Lead.id).where(Lead.id == lead_key).with_for_update())
    db.execute(
        select(Business.id).where(Business.id == business_key).with_for_update()
    )
    if _fingerprint(_personalization_inputs(db, lead_key)) != _fingerprint(inputs):
        raise AppError(
            code="PERSONALIZATION_INPUTS_CHANGED",
            message="Lead data changed while the draft was generated; run it again.",
            status_code=409,
        )

    latest = OutreachDraftRepository.get_latest_by_lead(db, lead_key)
    draft_info = res_payload.get("draft", {})
    draft = OutreachDraftRepository.create_draft(
        db,
        {
            "lead_id": lead_key,
            "business_id": business_key,
            **options,
            "subject": draft_info.get("subject"),
            "body": draft_info.get("body", ""),
            "primary_angle": res_payload.get("primary_angle", {}),
            "personalization_profile": res_payload.get("personalization_profile", {}),
            "claims": draft_info.get("claims", []),
            "evidence": res_payload.get("evidence", []),
            "risk_level": draft_info.get("risk_level", "LOW"),
            "outreach_readiness": res_payload.get("outreach_readiness", "READY"),
            "approval_status": "PENDING_APPROVAL",
            "version": (latest.version + 1) if latest else 1,
            "content_hash": draft_info.get("content_hash"),
        },
    )
    return draft


class OutreachDraftService:
    """Service layer orchestrating Personalization Agent and Outreach Draft persistence."""

    @staticmethod
    def get_latest_draft(db: Session, lead_id: uuid.UUID) -> Optional[OutreachDraft]:
        return OutreachDraftRepository.get_latest_by_lead(db, lead_id)

    @staticmethod
    def get_draft_by_id(db: Session, draft_id: uuid.UUID) -> Optional[OutreachDraft]:
        return OutreachDraftRepository.get_by_id(db, draft_id)

    @staticmethod
    def list_drafts(
        db: Session, limit: int = 20, offset: int = 0, approval_status: Optional[str] = None
    ) -> List[OutreachDraft]:
        return OutreachDraftRepository.list_all_drafts(
            db, limit=limit, offset=offset, approval_status=approval_status
        )

    @staticmethod
    async def run_personalization(
        db: Session,
        lead_id: uuid.UUID,
        channel: str = "EMAIL",
        tone: str = "PROFESSIONAL",
        language: str = "en",
        personalization_depth: str = "STANDARD",
        objective: str = "INTRODUCE_SERVICE",
        user_id: Optional[uuid.UUID] = None,
    ) -> OutreachDraft:
        """Run the PersonalizationAgent and persist a draft awaiting approval.

        The caller must have nothing uncommitted on ``db``; its transaction is ended
        first. Each database step is a complete unit of work in one worker thread.
        """
        bind = release_session(db)
        inputs = await run_unit_of_work(bind, _personalization_inputs, lead_id)

        options = {
            "channel": channel,
            "tone": tone,
            "language": language,
            "personalization_depth": personalization_depth,
            "objective": objective,
        }
        lead_key = inputs["lead_id"]
        context = AgentContext(
            workflow_id=f"wf-pers-{lead_key.hex[:8]}",
            task_id=f"task-pers-{lead_key.hex[:8]}",
            agent_run_id=str(uuid.uuid4()),
            lead_id=lead_key,
            business_id=inputs["business_id"],
            business_profile=inputs["business_profile"],
            lead_profile=inputs["lead_profile"],
            research_data=inputs["research_data"],
            audit_data=inputs["audit_data"],
            score_data=inputs["score_data"],
            service_recommendations=inputs["service_recommendations"],
            metadata={
                "qualification_data": inputs["qualification_data"],
                "is_dnc": inputs["is_dnc"],
                **options,
            },
        )
        agent_result = await personalization_agent.run(context)
        res_payload = agent_result.result or {}

        return await run_unit_of_work(
            bind, _persist_draft, inputs, res_payload, {"user_id": user_id, **options}
        )

    @staticmethod
    def update_draft(db: Session, draft_id: uuid.UUID, updates: Dict[str, Any]) -> OutreachDraft:
        draft = OutreachDraftRepository.get_by_id(db, draft_id)
        if not draft:
            raise AppError(code="DRAFT_NOT_FOUND", message="Outreach draft not found", status_code=404)
        return OutreachDraftRepository.update_draft(db, draft, updates)
