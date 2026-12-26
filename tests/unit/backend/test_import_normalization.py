"""Regression tests: one canonical import root (`app.*`) and no duplicate ORM registration."""
import re
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCAN_DIRS = ["backend/app", "agents", "workers", "integrations", "tests"]
_BAD = re.compile(r"^\s*(from|import)\s+backend\.app\b", re.M)


def test_no_non_canonical_backend_app_imports():
    offenders = []
    for d in SCAN_DIRS:
        for f in (REPO / d).rglob("*.py"):
            if "__pycache__" in f.parts:
                continue
            if _BAD.search(f.read_text(encoding="utf-8", errors="ignore")):
                offenders.append(str(f.relative_to(REPO)))
    assert offenders == [], f"use `app.*` imports, found backend.app in: {offenders[:10]}"


def test_importing_full_app_creates_no_duplicate_module_identities():
    import app.main  # noqa: F401  (imports every router, service and model)

    assert [m for m in sys.modules if m == "backend" or m.startswith("backend.")] == []


def test_every_table_and_index_is_registered_exactly_once():
    import app.main  # noqa: F401
    from app.models.base import Base

    tables = Base.metadata.tables
    assert len(tables) == len(set(tables))
    idx = Counter(i.name for t in tables.values() for i in t.indexes if i.name)
    dup = {n: c for n, c in idx.items() if c > 1}
    assert dup == {}, f"duplicate index names: {list(dup)[:5]}"


def test_adkos_model_has_single_identity():
    import app.main  # noqa: F401
    import app.models.autonomous_data_knowledge_os as mod

    assert mod.__name__ == "app.models.autonomous_data_knowledge_os"
    assert "backend.app.models.autonomous_data_knowledge_os" not in sys.modules
