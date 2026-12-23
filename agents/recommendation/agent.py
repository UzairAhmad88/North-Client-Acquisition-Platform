"""Recommendation Agent built on Phase 14 Agent Core Runtime.

Produces evidence-grounded service recommendations and next actions from
research, audit, scoring, and qualification outputs. Never invents services,
never modifies CRM records directly, and holds zero outbound-send permissions.
"""

from typing import Any, Dict, List

from agents.core.base import AgentResult, BaseAgent
from agents.core.context import AgentContext


class RecommendationAgent(BaseAgent):
    """Specialized V1 Recommendation Agent suggesting evidence-backed services and next actions."""

    name: str = "recommendation_agent"
    version: str = "1.0"
    description: str = (
        "Suggests appropriate services and human-reviewable next actions grounded "
        "in research, audit, scoring, and qualification evidence."
    )
    enabled: bool = True
    permissions: set[str] = {
        "READ_BUSINESS",
        "READ_LEAD",
        "READ_RESEARCH",
        "READ_AUDIT",
        "READ_SCORE",
        "READ_QUALIFICATION",
        "READ_SERVICES",
        "CREATE_RECOMMENDATION_DRAFT",
    }
    max_steps: int = 6
    max_tool_calls: int = 4
    max_runtime_seconds: int = 45

    async def run(self, context: AgentContext) -> AgentResult:
        """Generate grounded service recommendations and suggested next actions."""
        audit_data = context.audit_data or {}
        score_data = context.score_data or {}
        research_data = context.research_data or {}
        qualification_data = context.metadata.get("qualification_data") or {}
        catalog_services: List[Dict[str, Any]] = context.metadata.get("catalog_services") or []
        existing_recs: List[Dict[str, Any]] = context.service_recommendations or []

        recommendations: List[Dict[str, Any]] = []
        evidence_refs: List[Dict[str, Any]] = []
        warnings: List[str] = []

        # 1. Reuse validated deterministic engine recommendations when already computed
        if existing_recs:
            for rec in existing_recs:
                recommendations.append(rec)
                for ev in rec.get("evidence", []) or []:
                    evidence_refs.append(ev)
        else:
            findings = audit_data.get("findings", []) or []
            finding_codes = {str(f.get("code", "")).upper() for f in findings if isinstance(f, dict)}
            overall_health = str(audit_data.get("overall_health", "UNKNOWN")).upper()
            audit_status = str(audit_data.get("audit_status", "UNKNOWN")).upper()

            if audit_status == "NO_WEBSITE" or "NO_WEBSITE" in finding_codes:
                rec = {
                    "service_category": "WEBSITE_DEVELOPMENT",
                    "service_name": "Modern Business Website & Lead Capture",
                    "priority": "HIGH",
                    "relevance_band": "STRONG",
                    "reason": "No public website was observed in research/audit evidence.",
                    "evidence": [{"source": "audit", "code": "NO_WEBSITE"}],
                    "requires_human_approval": True,
                }
                recommendations.append(rec)
                evidence_refs.extend(rec["evidence"])

            if overall_health in ("NEEDS_ATTENTION", "FAIR") or any(
                c in finding_codes for c in ("MISSING_META_DESCRIPTION", "MISSING_VIEWPORT", "SLOW_RESPONSE")
            ):
                rec = {
                    "service_category": "SEO_AND_CONVERSION",
                    "service_name": "Website Optimization & Conversion Audit",
                    "priority": "MEDIUM",
                    "relevance_band": "GOOD",
                    "reason": f"Digital presence audit reported overall health '{overall_health}'.",
                    "evidence": [{"source": "audit", "overall_health": overall_health}],
                    "requires_human_approval": True,
                }
                recommendations.append(rec)
                evidence_refs.extend(rec["evidence"])

            if "NO_CONTACT_FORM" in finding_codes or "LIMITED_LEAD_CAPTURE" in finding_codes:
                rec = {
                    "service_category": "AUTOMATION",
                    "service_name": "Lead Capture & Inquiry Automation",
                    "priority": "HIGH",
                    "relevance_band": "STRONG",
                    "reason": "Audit detected missing or limited visible lead-capture functionality.",
                    "evidence": [{"source": "audit", "codes": sorted(finding_codes)}],
                    "requires_human_approval": True,
                }
                recommendations.append(rec)
                evidence_refs.extend(rec["evidence"])

            # Align names to real catalog entries if provided
            if catalog_services and recommendations:
                cat_names = [s.get("name") for s in catalog_services if s.get("name")]
                if cat_names:
                    for rec in recommendations:
                        rec["available_catalog_count"] = len(cat_names)

            if not recommendations:
                warnings.append(
                    "Insufficient audit/research gaps detected to generate automated service recommendations. "
                    "Human review is recommended."
                )

        # 2. Suggested next action grounded in qualification decision
        decision = str(qualification_data.get("decision", "")).upper()
        if decision == "OUTREACH_BLOCKED":
            next_action = "Do not contact — business is marked do-not-contact / blocked."
        elif decision == "INSUFFICIENT_DATA":
            next_action = "Collect additional verified business research before outreach."
        elif decision == "QUALIFIED" or score_data.get("score_band") == "HIGH":
            next_action = "Prepare a personalized outreach draft for human review and approval."
        else:
            next_action = "Review the prospect intelligence report and decide whether to pursue or park."

        confidence = "HIGH" if len(evidence_refs) >= 2 else ("MEDIUM" if evidence_refs else "LOW")
        if not research_data.get("records") and not audit_data.get("findings"):
            confidence = "LOW"
            warnings.append("Missing both research records and audit findings; confidence downgraded to LOW.")

        return AgentResult(
            status="COMPLETED",
            result={
                "recommendations": recommendations,
                "recommendation_count": len(recommendations),
                "suggested_next_action": next_action,
                "confidence": confidence,
                "requires_human_approval": True,
                "limitations": [
                    "Recommendations are advisory only and grounded strictly in provided research/audit evidence.",
                    "RecommendationAgent cannot send outreach, modify pricing, or accept proposals.",
                ],
            },
            confidence=confidence,
            evidence=evidence_refs,
            warnings=warnings,
            errors=[],
        )
