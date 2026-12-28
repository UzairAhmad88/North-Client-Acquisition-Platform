"""Repository layer for Phase 30 — Post-Delivery Support, Maintenance, Warranty & Client Success System."""

from typing import Any, Dict, List, Optional
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from app.models.support import (
    ClientHealthSnapshot,
    Incident,
    IncidentTimeline,
    KnowledgeArticle,
    MaintenancePlan,
    MaintenanceWorkOrder,
    MonitoringEvent,
    SLAPolicy,
    SupportOpportunity,
    SupportRequest,
    SupportRequestEvent,
    SupportRequestEvidence,
    SupportRequestVersion,
    Warranty,
)


class SupportRepository:
    """Database persistence operations for Support Requests, Incidents, Warranties, Maintenance, SLAs, Knowledge Articles, and Health Snapshots."""

    def __init__(self, session: Session):
        self.session = session

    # --- Support Requests ---
    def create_support_request(self, req: SupportRequest) -> SupportRequest:
        self.session.add(req)
        self.session.commit()
        self.session.refresh(req)
        return req

    def get_support_request(self, req_id: str) -> Optional[SupportRequest]:
        stmt = (
            select(SupportRequest)
            .where(SupportRequest.id == req_id)
            .options(
                selectinload(SupportRequest.versions),
                selectinload(SupportRequest.events),
                selectinload(SupportRequest.evidences),
            )
        )
        res = self.session.execute(stmt)
        return res.scalar_one_or_none()

    def list_support_requests(
        self,
        project_id: Optional[str] = None,
        client_account_id: Optional[str] = None,
        business_id: Optional[str] = None,
        classification: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[SupportRequest]:
        stmt = (
            select(SupportRequest)
            .options(
                selectinload(SupportRequest.versions),
                selectinload(SupportRequest.events),
                selectinload(SupportRequest.evidences),
            )
            .order_by(SupportRequest.created_at.desc())
        )
        if project_id:
            stmt = stmt.where(SupportRequest.project_id == project_id)
        if client_account_id:
            stmt = stmt.where(SupportRequest.client_account_id == client_account_id)
        if business_id:
            stmt = stmt.where(SupportRequest.business_id == business_id)
        if classification:
            stmt = stmt.where(SupportRequest.classification == classification)
        if status:
            stmt = stmt.where(SupportRequest.status == status)

        stmt = stmt.limit(limit).offset(offset)
        res = self.session.execute(stmt)
        return list(res.scalars().all())

    def update_support_request(self, req: SupportRequest) -> SupportRequest:
        self.session.commit()
        self.session.refresh(req)
        return req

    def add_support_request_version(self, ver: SupportRequestVersion) -> SupportRequestVersion:
        self.session.add(ver)
        self.session.commit()
        self.session.refresh(ver)
        return ver

    def add_support_request_event(self, ev: SupportRequestEvent) -> SupportRequestEvent:
        self.session.add(ev)
        self.session.commit()
        self.session.refresh(ev)
        return ev

    def add_support_request_evidence(self, ev: SupportRequestEvidence) -> SupportRequestEvidence:
        self.session.add(ev)
        self.session.commit()
        self.session.refresh(ev)
        return ev

    # --- Incidents ---
    def create_incident(self, incident: Incident) -> Incident:
        self.session.add(incident)
        self.session.commit()
        self.session.refresh(incident)
        return incident

    def get_incident(self, incident_id: str) -> Optional[Incident]:
        stmt = (
            select(Incident)
            .where(Incident.id == incident_id)
            .options(selectinload(Incident.timelines))
        )
        res = self.session.execute(stmt)
        return res.scalar_one_or_none()

    def list_incidents(
        self,
        project_id: Optional[str] = None,
        severity: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Incident]:
        stmt = (
            select(Incident)
            .options(selectinload(Incident.timelines))
            .order_by(Incident.created_at.desc())
        )
        if project_id:
            stmt = stmt.where(Incident.project_id == project_id)
        if severity:
            stmt = stmt.where(Incident.severity == severity)
        if status:
            stmt = stmt.where(Incident.status == status)

        stmt = stmt.limit(limit).offset(offset)
        res = self.session.execute(stmt)
        return list(res.scalars().all())

    def update_incident(self, incident: Incident) -> Incident:
        self.session.commit()
        self.session.refresh(incident)
        return incident

    def add_incident_timeline(self, timeline: IncidentTimeline) -> IncidentTimeline:
        self.session.add(timeline)
        self.session.commit()
        self.session.refresh(timeline)
        return timeline

    # --- Warranties ---
    def create_warranty(self, warranty: Warranty) -> Warranty:
        self.session.add(warranty)
        self.session.commit()
        self.session.refresh(warranty)
        return warranty

    def get_warranty(self, warranty_id: str) -> Optional[Warranty]:
        stmt = select(Warranty).where(Warranty.id == warranty_id)
        res = self.session.execute(stmt)
        return res.scalar_one_or_none()

    def get_warranty_by_project(self, project_id: str) -> Optional[Warranty]:
        stmt = select(Warranty).where(Warranty.project_id == project_id).order_by(Warranty.created_at.desc())
        res = self.session.execute(stmt)
        return res.scalars().first()

    def list_warranties(
        self,
        status: Optional[str] = None,
    ) -> List[Warranty]:
        stmt = select(Warranty).order_by(Warranty.created_at.desc())
        if status:
            stmt = stmt.where(Warranty.status == status)
        res = self.session.execute(stmt)
        return list(res.scalars().all())

    def update_warranty(self, warranty: Warranty) -> Warranty:
        self.session.commit()
        self.session.refresh(warranty)
        return warranty

    # --- Maintenance Plans & Work Orders ---
    def create_maintenance_plan(self, plan: MaintenancePlan) -> MaintenancePlan:
        self.session.add(plan)
        self.session.commit()
        self.session.refresh(plan)
        return plan

    def get_maintenance_plan(self, plan_id: str) -> Optional[MaintenancePlan]:
        stmt = (
            select(MaintenancePlan)
            .where(MaintenancePlan.id == plan_id)
            .options(selectinload(MaintenancePlan.work_orders))
        )
        res = self.session.execute(stmt)
        return res.scalar_one_or_none()

    def list_maintenance_plans(
        self,
        project_id: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[MaintenancePlan]:
        stmt = (
            select(MaintenancePlan)
            .options(selectinload(MaintenancePlan.work_orders))
            .order_by(MaintenancePlan.created_at.desc())
        )
        if project_id:
            stmt = stmt.where(MaintenancePlan.project_id == project_id)
        if status:
            stmt = stmt.where(MaintenancePlan.status == status)
        res = self.session.execute(stmt)
        return list(res.scalars().all())

    def update_maintenance_plan(self, plan: MaintenancePlan) -> MaintenancePlan:
        self.session.commit()
        self.session.refresh(plan)
        return plan

    def create_work_order(self, order: MaintenanceWorkOrder) -> MaintenanceWorkOrder:
        self.session.add(order)
        self.session.commit()
        self.session.refresh(order)
        return order

    def get_work_order(self, order_id: str) -> Optional[MaintenanceWorkOrder]:
        stmt = select(MaintenanceWorkOrder).where(MaintenanceWorkOrder.id == order_id)
        res = self.session.execute(stmt)
        return res.scalar_one_or_none()

    def list_work_orders(
        self,
        maintenance_plan_id: Optional[str] = None,
        project_id: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[MaintenanceWorkOrder]:
        stmt = select(MaintenanceWorkOrder).order_by(MaintenanceWorkOrder.created_at.desc())
        if maintenance_plan_id:
            stmt = stmt.where(MaintenanceWorkOrder.maintenance_plan_id == maintenance_plan_id)
        if project_id:
            stmt = stmt.where(MaintenanceWorkOrder.project_id == project_id)
        if status:
            stmt = stmt.where(MaintenanceWorkOrder.status == status)
        res = self.session.execute(stmt)
        return list(res.scalars().all())

    def update_work_order(self, order: MaintenanceWorkOrder) -> MaintenanceWorkOrder:
        self.session.commit()
        self.session.refresh(order)
        return order

    # --- SLA Policies ---
    def create_sla_policy(self, policy: SLAPolicy) -> SLAPolicy:
        self.session.add(policy)
        self.session.commit()
        self.session.refresh(policy)
        return policy

    def get_sla_policy(self, policy_id: str) -> Optional[SLAPolicy]:
        stmt = select(SLAPolicy).where(SLAPolicy.id == policy_id)
        res = self.session.execute(stmt)
        return res.scalar_one_or_none()

    # --- Knowledge Articles ---
    def create_knowledge_article(self, article: KnowledgeArticle) -> KnowledgeArticle:
        self.session.add(article)
        self.session.commit()
        self.session.refresh(article)
        return article

    def get_knowledge_article(self, article_id: str) -> Optional[KnowledgeArticle]:
        stmt = select(KnowledgeArticle).where(KnowledgeArticle.id == article_id)
        res = self.session.execute(stmt)
        return res.scalar_one_or_none()

    def list_knowledge_articles(
        self,
        category: Optional[str] = None,
        is_published: Optional[bool] = None,
        limit: int = 50,
    ) -> List[KnowledgeArticle]:
        stmt = select(KnowledgeArticle).order_by(KnowledgeArticle.created_at.desc())
        if category:
            stmt = stmt.where(KnowledgeArticle.category == category)
        if is_published is not None:
            stmt = stmt.where(KnowledgeArticle.is_published == is_published)
        stmt = stmt.limit(limit)
        res = self.session.execute(stmt)
        return list(res.scalars().all())

    # --- Monitoring Events ---
    def create_monitoring_event(self, ev: MonitoringEvent) -> MonitoringEvent:
        self.session.add(ev)
        self.session.commit()
        self.session.refresh(ev)
        return ev

    def list_monitoring_events(
        self,
        project_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[MonitoringEvent]:
        stmt = select(MonitoringEvent).order_by(MonitoringEvent.created_at.desc())
        if project_id:
            stmt = stmt.where(MonitoringEvent.project_id == project_id)
        stmt = stmt.limit(limit)
        res = self.session.execute(stmt)
        return list(res.scalars().all())

    # --- Client Health Snapshots ---
    def create_health_snapshot(self, snap: ClientHealthSnapshot) -> ClientHealthSnapshot:
        self.session.add(snap)
        self.session.commit()
        self.session.refresh(snap)
        return snap

    def get_latest_health_snapshot(self, client_account_id: str) -> Optional[ClientHealthSnapshot]:
        stmt = (
            select(ClientHealthSnapshot)
            .where(ClientHealthSnapshot.client_account_id == client_account_id)
            .order_by(ClientHealthSnapshot.recorded_at.desc())
        )
        res = self.session.execute(stmt)
        return res.scalars().first()

    # --- Support Opportunities ---
    def create_opportunity(self, opp: SupportOpportunity) -> SupportOpportunity:
        self.session.add(opp)
        self.session.commit()
        self.session.refresh(opp)
        return opp

    def list_opportunities(
        self,
        project_id: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[SupportOpportunity]:
        stmt = select(SupportOpportunity).order_by(SupportOpportunity.created_at.desc())
        if project_id:
            stmt = stmt.where(SupportOpportunity.project_id == project_id)
        if status:
            stmt = stmt.where(SupportOpportunity.status == status)
        res = self.session.execute(stmt)
        return list(res.scalars().all())
