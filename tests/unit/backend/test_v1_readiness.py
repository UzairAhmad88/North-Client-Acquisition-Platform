"""Focused V1 readiness regression tests (isolated from non-V1 duplicate-index models)."""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from agents.audit.agent import AuditAgent
from agents.core.context import AgentContext
from agents.orchestrator.graph import WorkflowGraph
from agents.orchestrator.nodes import WorkflowNode
from agents.qualification.agent import QualificationAgent
from agents.recommendation.agent import RecommendationAgent
from agents.research.agent import ResearchAgent
from app.core.config import Settings, settings
from app.core.database import normalize_database_url
from app.main import app
from integrations.web.security import SecurityValidationError, validate_url_security

SAFE_PROD_KWARGS = {
    "app_env": "production",
    "secret_key": "a" * 40,
    "cors_origins": ["https://clientacquisitionplatform.vercel.app"],
    "database_url": "postgresql+psycopg://user:pass@db.example.com:5432/north",
}


@pytest.mark.parametrize(
    "override",
    [
        {"database_url": ""},
        {"database_url": "   \t\n  "},
        {"database_url": "sqlite:///./prod.db"},
        {"secret_key": "change-me"},
        {"secret_key": "too-short"},
        {"cors_origins": ["*"]},
    ],
)
def test_production_safety_rejects_unsafe_configs(override):
    cfg = Settings(_env_file=None, **{**SAFE_PROD_KWARGS, **override})
    with pytest.raises(RuntimeError):
        cfg.validate_production_safety()


def test_production_safety_accepts_safe_config():
    cfg = Settings(_env_file=None, **SAFE_PROD_KWARGS)
    cfg.validate_production_safety()


def test_database_url_normalization():
    assert (
        normalize_database_url("postgres://u:p@h:5432/db")
        == "postgresql+psycopg://u:p@h:5432/db"
    )
    assert (
        normalize_database_url("postgresql://u:p@h:5432/db")
        == "postgresql+psycopg://u:p@h:5432/db"
    )
    assert (
        normalize_database_url("postgresql+psycopg://u:p@h:5432/db")
        == "postgresql+psycopg://u:p@h:5432/db"
    )
    assert normalize_database_url("sqlite:///./uzaii.db") == "sqlite:///./uzaii.db"


def test_health_endpoints_and_no_secret_leakage():
    client = TestClient(app)
    for path in ("/health", "/health/live", "/health/ready"):
        resp = client.get(path)
        assert resp.status_code == 200
        body = json.dumps(resp.json()).lower()
        assert "secret" not in body
        assert "postgresql://" not in body


def test_auth_me_requires_authentication():
    client = TestClient(app)
    resp = client.get("/api/v1/auth/me")
    assert resp.status_code == 401


@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://127.0.0.1/admin",
        "http://localhost:8000/health",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://192.168.1.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "file:///etc/passwd",
        "ftp://example.com/file",
        "http://metadata.google.internal/",
    ],
)
def test_ssrf_blocks_internal_and_unsafe_urls(blocked_url):
    with pytest.raises(SecurityValidationError):
        validate_url_security(blocked_url)


def test_real_send_defaults_false_and_agents_have_no_send_permissions():
    assert settings.real_send is False
    forbidden = {"SEND_EMAIL", "SEND_MESSAGE", "SEND_WHATSAPP", "SEND_SMS", "MAKE_PAYMENT"}
    for agent in (ResearchAgent(), AuditAgent(), QualificationAgent(), RecommendationAgent()):
        assert not agent.permissions.intersection(forbidden), f"{agent.name} has send perms"


class _AgentNode(WorkflowNode):
    def __init__(self, name, agent, state_key):
        self.name = name
        self.agent = agent
        self.state_key = state_key

    async def execute(self, state):
        ctx = AgentContext(
            workflow_id=state["workflow_id"],
            task_id=f"task_{self.name.lower()}",
            agent_run_id=str(uuid.uuid4()),
            business_profile=state["business_profile"],
            lead_profile=state["lead_profile"],
            research_data=state.get("research_data", {}),
            audit_data=state.get("audit_data", {}),
            score_data=state.get("score_data", {}),
            service_recommendations=state.get("service_recommendations", []),
            metadata={
                "audit_mode": "MOCK",
                "qualification_data": state.get("qualification_data", {}),
                "is_dnc": False,
                "has_duplicate": False,
            },
        )
        res = await self.agent.run(ctx)
        state[self.state_key] = res.result
        return state


@pytest.mark.asyncio
async def test_four_agent_workflow_preserves_grounded_summary_and_recommendations():
    graph = WorkflowGraph(workflow_id="wf_v1_readiness")
    graph.add_node(_AgentNode("RESEARCH", ResearchAgent(), "research_data"))
    graph.add_node(_AgentNode("AUDIT", AuditAgent(), "audit_data"))
    graph.add_node(_AgentNode("QUALIFY", QualificationAgent(), "qualification_data"))
    graph.add_node(_AgentNode("RECOMMEND", RecommendationAgent(), "recommendation_data"))
    graph.add_edge("START", "RESEARCH")
    graph.add_edge("RESEARCH", "AUDIT")
    graph.add_edge("AUDIT", "QUALIFY")
    graph.add_edge("QUALIFY", "RECOMMEND")
    graph.add_edge("RECOMMEND", "END")

    final_state, status = await graph.execute_graph(
        {
            "business_profile": {"name": "North CI Clinic", "category": "Dental", "website_url": None},
            "lead_profile": {"title": "Website Modernization"},
            "research_data": {"records": []},
            "audit_data": {},
            "score_data": {"overall_score": 72, "score_band": "MEDIUM"},
            "service_recommendations": [],
            "errors": [],
        }
    )

    assert status == "COMPLETED"
    assert final_state["errors"] == []
    qual_summary = str(final_state["qualification_data"].get("summary", ""))
    assert "Mock completion result" not in qual_summary
    assert final_state["recommendation_data"]["recommendation_count"] >= 1
