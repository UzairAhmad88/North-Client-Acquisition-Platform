"""Focused tests for RollbackOrchestrator's version-based interface.

Intended behaviour is taken from its callers: OperationsService.evaluate_and_rollback,
the /operations/rollbacks route and tests/unit/backend/test_unified_reliability_sre_platform.py.
"""
import pytest

from app.operations.rollbacks import RollbackManager, RollbackOrchestrator
from app.operations.service import OperationsService


def test_alias_points_to_orchestrator():
    assert RollbackManager is RollbackOrchestrator


def test_healthy_metrics_do_not_trigger():
    r = RollbackOrchestrator.evaluate_rollback_triggers(0.1, 250.0, True)
    assert r == {"should_rollback": False, "reasons": []}


def test_all_three_breaches_listed():
    r = RollbackOrchestrator().evaluate_rollback_triggers(4.5, 1800.0, False)
    assert r["should_rollback"] is True and len(r["reasons"]) == 3


@pytest.mark.parametrize(
    "err,lat,smoke,n",
    [(2.0, 100.0, True, 0), (2.01, 100.0, True, 1), (0.0, 1500.0, True, 0),
     (0.0, 1500.01, True, 1), (0.0, 0.0, False, 1)],
)
def test_threshold_boundaries_are_strict(err, lat, smoke, n):
    r = RollbackOrchestrator.evaluate_rollback_triggers(err, lat, smoke)
    assert len(r["reasons"]) == n and r["should_rollback"] is (n > 0)


def test_execute_rollback_success_shape():
    rb = RollbackOrchestrator.execute_rollback("1.43.0", "1.42.9", "sre@x", "why")
    assert rb["status"] == "ROLLED_BACK" and rb["success"] is True
    assert rb["to_version"] == "1.42.9" and len(rb["steps"]) == 5


@pytest.mark.parametrize("cur,tgt", [("1.0", "1.0"), ("", "1.0"), ("1.0", "")])
def test_execute_rollback_refuses_invalid_versions(cur, tgt):
    rb = RollbackOrchestrator.execute_rollback(cur, tgt, "sre@x", "why")
    assert rb["success"] is False and rb["status"] == "FAILED" and rb["steps"] == []


def test_service_healthy_metrics_without_reason_is_noop():
    res = OperationsService().evaluate_and_rollback("2", "1", 0.1, 100.0, True, "sre")
    assert res["triggered"] is False


def test_service_manual_reason_forces_rollback_even_if_healthy():
    ops = OperationsService()
    res = ops.evaluate_and_rollback("2", "1", 0.1, 100.0, True, "sre", reason="manual")
    assert res["triggered"] is True and len(ops.list_rollbacks()) == 1


def test_deployment_based_rollback_still_available_and_guards_irreversible_migrations():
    o = RollbackOrchestrator()
    cur = {"id": "a", "version": "2", "has_irreversible_migration": True}
    prev = {"id": "b", "version": "1", "health_status": "HEALTHY"}
    assert o.can_rollback(cur, prev)["can_rollback"] is False
    cur["has_irreversible_migration"] = False
    assert o.execute_deployment_rollback(cur, prev, "sre", "r")["status"] == "COMPLETED"
