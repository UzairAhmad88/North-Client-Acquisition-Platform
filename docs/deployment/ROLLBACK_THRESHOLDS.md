# Rollback trigger thresholds (provisional)

`RollbackOrchestrator.evaluate_rollback_triggers` (`backend/app/operations/rollbacks.py`) recommends a rollback when any of these is strictly exceeded, or a smoke test fails:

| Signal | Threshold | Status |
|---|---|---|
| Error rate | > 2.0 % | Taken from the existing SRE test comment. |
| p99 latency | > 1500 ms | **PROVISIONAL.** Chosen only because it is consistent with the existing tests (250 ms healthy; 1800/2000 ms breached). |
| Smoke tests | any failure | Always triggers. |

**Required before production reliance:** the SRE owner must confirm or replace the 1500 ms p99 value (and the 2.0 % error rate), ideally against the service's SLOs. Change `P99_LATENCY_THRESHOLD_MS` / `ERROR_RATE_THRESHOLD_PCT` and update the boundary tests in `tests/unit/backend/test_rollback_orchestrator.py` together. Nothing else depends on the value silently.
