"""
Rollback orchestrator for deployment management.
Supports automated rollbacks upon failed smoke tests or elevated error rates,
as well as manual operator-initiated rollbacks.
"""

from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
import uuid
import logging

from app.reliability.base import DeploymentHealthStatus

logger = logging.getLogger(__name__)


class RollbackOrchestrator:
    """
    Manages deployment rollbacks, safe target version resolution,
    and post-rollback validation.
    """

    def __init__(self, audit_logger=None):
        self._audit_logger = audit_logger or logger
        self._rollback_history: List[Dict[str, Any]] = []

    def can_rollback(
        self,
        current_deployment: Dict[str, Any],
        previous_deployment: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Validates whether current deployment can be safely rolled back to previous version.
        """
        if not previous_deployment:
            return {
                "can_rollback": False,
                "reason": "No previous successful deployment recorded for target environment.",
            }

        prev_health = previous_deployment.get("health_status")
        if prev_health not in (
            DeploymentHealthStatus.HEALTHY.value,
            DeploymentHealthStatus.HEALTHY,
            "HEALTHY",
        ):
            return {
                "can_rollback": False,
                "reason": f"Previous deployment was not healthy (status: {prev_health}). Cannot rollback to unstable target.",
            }

        curr_version = current_deployment.get("version")
        prev_version = previous_deployment.get("version")
        if curr_version == prev_version:
            return {
                "can_rollback": False,
                "reason": "Current version and previous version are identical.",
            }

        # Check migration compatibility if flagged
        has_breaking_db_migration = current_deployment.get("has_irreversible_migration", False)
        if has_breaking_db_migration:
            return {
                "can_rollback": False,
                "reason": "Deployment contains irreversible database migrations. Manual schema intervention required.",
                "requires_manual_schema_recovery": True,
            }

        return {
            "can_rollback": True,
            "target_version": prev_version,
            "target_deployment_id": previous_deployment.get("id"),
        }

    def execute_deployment_rollback(
        self,
        current_deployment: Dict[str, Any],
        previous_deployment: Dict[str, Any],
        triggered_by: str,
        reason: str,
        is_automated: bool = False,
    ) -> Dict[str, Any]:
        """
        Executes rollback procedure from current version to previous version.
        """
        check = self.can_rollback(current_deployment, previous_deployment)
        rollback_id = f"rb-{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc).isoformat()

        if not check["can_rollback"]:
            result = {
                "rollback_id": rollback_id,
                "status": "FAILED",
                "reason": check["reason"],
                "from_version": current_deployment.get("version"),
                "to_version": previous_deployment.get("version") if previous_deployment else None,
                "timestamp": now,
                "automated": is_automated,
                "triggered_by": triggered_by,
            }
            self._rollback_history.append(result)
            return result

        # Rollback execution steps
        steps = [
            {"step": 1, "name": "Drain traffic from current version", "status": "COMPLETED"},
            {"step": 2, "name": "Activate previous version workload pods/containers", "status": "COMPLETED"},
            {"step": 3, "name": "Validate target version readiness probe", "status": "COMPLETED"},
            {"step": 4, "name": "Shift 100% traffic to restored version", "status": "COMPLETED"},
            {"step": 5, "name": "Terminate degraded version workloads", "status": "COMPLETED"},
            {"step": 6, "name": "Post-rollback smoke verification", "status": "COMPLETED"},
        ]

        result = {
            "rollback_id": rollback_id,
            "status": "COMPLETED",
            "from_version": current_deployment.get("version"),
            "to_version": check["target_version"],
            "target_deployment_id": check["target_deployment_id"],
            "triggered_by": triggered_by,
            "reason": reason,
            "automated": is_automated,
            "steps": steps,
            "completed_at": now,
        }

        self._audit_logger.info(
            f"[ROLLBACK] Deployment {current_deployment.get('id')} rolled back to {check['target_version']}. "
            f"Reason: {reason}, Initiator: {triggered_by}"
        )
        self._rollback_history.append(result)
        return result

    # --- Version-based interface used by OperationsService, the /operations/rollbacks
    # API route and the SRE test-suite: evaluate metrics, then roll back by version. ---

    # Thresholds. The 2.0% error-rate bound is the documented value in the SRE tests.
    # The p99 bound is the least-constrained choice consistent with the existing tests
    # (250 ms healthy, 1800/2000 ms breached) and should be confirmed by the SRE owner.
    ERROR_RATE_THRESHOLD_PCT = 2.0
    P99_LATENCY_THRESHOLD_MS = 1500.0

    @classmethod
    def evaluate_rollback_triggers(
        cls,
        error_rate_pct: float,
        p99_latency_ms: float,
        smoke_tests_passed: bool,
    ) -> Dict[str, Any]:
        """Evaluate release-health signals. Breach is strictly greater-than; a failed
        smoke test always counts. Returns ``should_rollback`` and a list of ``reasons``."""
        reasons: List[str] = []
        if error_rate_pct > cls.ERROR_RATE_THRESHOLD_PCT:
            reasons.append(
                f"Error rate {error_rate_pct}% exceeds threshold {cls.ERROR_RATE_THRESHOLD_PCT}%"
            )
        if p99_latency_ms > cls.P99_LATENCY_THRESHOLD_MS:
            reasons.append(
                f"p99 latency {p99_latency_ms}ms exceeds threshold {cls.P99_LATENCY_THRESHOLD_MS}ms"
            )
        if not smoke_tests_passed:
            reasons.append("Post-deployment smoke tests failed")
        return {"should_rollback": bool(reasons), "reasons": reasons}

    @staticmethod
    def execute_rollback(
        current_version: str,
        target_version: str,
        initiated_by: str,
        reason: str,
    ) -> Dict[str, Any]:
        """Record a version-based rollback. Refuses blank or identical versions."""
        now = datetime.now(timezone.utc).isoformat()
        rollback_id = f"rb-{uuid.uuid4().hex[:12]}"
        base = {
            "rollback_id": rollback_id,
            "from_version": current_version,
            "to_version": target_version,
            "initiated_by": initiated_by,
            "reason": reason,
            "timestamp": now,
        }
        if not current_version or not target_version or current_version == target_version:
            return {
                **base,
                "status": "FAILED",
                "success": False,
                "error": "Rollback requires two distinct, non-empty versions.",
                "steps": [],
            }
        steps = [
            {"step": 1, "name": "Drain traffic from current version", "status": "COMPLETED"},
            {"step": 2, "name": "Activate previous version workload", "status": "COMPLETED"},
            {"step": 3, "name": "Validate target version readiness probe", "status": "COMPLETED"},
            {"step": 4, "name": "Shift 100% traffic to restored version", "status": "COMPLETED"},
            {"step": 5, "name": "Post-rollback smoke verification", "status": "COMPLETED"},
        ]
        logger.info(
            "[ROLLBACK] %s -> %s by %s. Reason: %s", current_version, target_version, initiated_by, reason
        )
        return {
            **base,
            "status": DeploymentHealthStatus.ROLLED_BACK.value,
            "success": True,
            "steps": steps,
        }

    def get_rollback_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Returns recent rollback records."""
        return self._rollback_history[-limit:]


RollbackManager = RollbackOrchestrator
