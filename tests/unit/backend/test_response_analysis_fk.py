"""Saving a conversation analysis must satisfy foreign keys (PostgreSQL enforces them)."""

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.business import Business
from app.models.conversation import Conversation
from app.models.lead import Lead
from app.models.message import Message
from app.services.response import ResponseService


@pytest.fixture
def fk_session():
    """Private in-memory SQLite database with foreign key enforcement switched on."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    # CI can redirect this engine to PostgreSQL, which always enforces foreign keys.
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record):
            dbapi_connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(bind=engine)
    db = sessionmaker(autoflush=False, bind=engine)()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_analyze_conversation_saves_with_foreign_keys_enforced(fk_session):
    biz = Business(name="Kappa Inc", normalized_name="kappa inc")
    fk_session.add(biz)
    fk_session.commit()
    lead = Lead(title="Kappa Lead", business_id=biz.id)
    fk_session.add(lead)
    fk_session.commit()
    conv = Conversation(lead_id=lead.id, business_id=biz.id, channel="EMAIL")
    fk_session.add(conv)
    fk_session.commit()
    fk_session.add(
        Message(
            conversation_id=conv.id,
            direction="INBOUND",
            channel="EMAIL",
            body="Can we schedule a meeting next week?",
        )
    )
    fk_session.commit()

    analysis = await ResponseService.analyze_conversation(fk_session, conv.id)

    fk_session.refresh(analysis)
    # No AgentRun row is recorded for this path, so there is no run to reference.
    assert analysis.agent_run_id is None
    assert analysis.primary_intent == "REQUEST_FOR_MEETING"
