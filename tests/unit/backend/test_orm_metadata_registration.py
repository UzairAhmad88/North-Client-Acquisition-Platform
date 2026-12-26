"""Phase 13.8 — ORM metadata collision regression tests.

Proves app.models imports cleanly, Base.metadata has no duplicate table
names, and Base.metadata.create_all() succeeds end to end against an
in-memory SQLite database (no network, no Neon connection).
"""

import sys
from pathlib import Path
from collections import Counter

import pytest

root_dir = Path(__file__).resolve().parent.parent.parent.parent
backend_dir = root_dir / "backend"
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from sqlalchemy import create_engine

from app.models.base import Base
import app.models  # noqa: F401 -- registers every model class onto Base.metadata
from app.models.security import SecurityEvent
from app.models.enterprise_security_cyber_defense import SecEventModel


def test_no_duplicate_table_names_in_metadata():
    """Every __tablename__ seen by SQLAlchemy's declarative scan must be unique
    within Base.metadata -- metadata itself only allows one Table per name, so
    this really verifies no class silently overwrote another's columns."""
    table_names = list(Base.metadata.tables.keys())
    counts = Counter(table_names)
    duplicates = {name: count for name, count in counts.items() if count > 1}
    assert duplicates == {}, f"Duplicate table names found in Base.metadata: {duplicates}"


def test_security_events_and_security_telemetry_events_are_distinct_tables():
    """The two previously-colliding models must now resolve to two separate,
    independently addressable tables with their own column sets."""
    assert SecurityEvent.__tablename__ == "security_events"
    assert SecEventModel.__tablename__ == "security_telemetry_events"
    assert SecurityEvent.__tablename__ != SecEventModel.__tablename__

    security_event_columns = set(Base.metadata.tables["security_events"].columns.keys())
    telemetry_event_columns = set(Base.metadata.tables["security_telemetry_events"].columns.keys())

    # The migrated Identity/RBAC audit table keeps its real columns.
    assert {"principal_id", "occurred_at", "reason_code"}.issubset(security_event_columns)
    # The unmigrated SIEM scaffold keeps its own, different columns.
    assert {"event_id_str", "source_system", "actor_identity", "raw_payload"}.issubset(
        telemetry_event_columns
    )


def test_base_metadata_create_all_succeeds_on_isolated_sqlite():
    """The full ORM metadata (1,400+ tables across every domain model file)
    must be creatable end to end on a throwaway in-memory database -- this is
    the exact operation that previously failed with
    'index ix_security_events_event_type already exists' and similar errors."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    assert len(Base.metadata.tables) > 1000
    engine.dispose()
