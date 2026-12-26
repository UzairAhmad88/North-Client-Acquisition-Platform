"""
Snapshot-key compatibility boundary between the current state snapshot schema
(`DigitalTwinStateManager.capture_snapshot`) and the recovered Phase 50 SimulationEngine,
which was written against a legacy schema.

Mapping (commercial_state only):

    engine (legacy) key            current snapshot key   unit handling
    -----------------------------  ---------------------  ------------------------------------------
    inbound_leads_count            leads_count            count -> count (no conversion)
    active_clients_count           active_clients         count -> count (no conversion)
    conversion_rate_percentage     conversion_rate        current value is a DECIMAL RATIO (0.08 = 8%);
                                                          the engine expects a PERCENTAGE (8.0) and
                                                          divides it by 100 itself, so x100 here.

Rules:
  * A legacy key already present is NEVER overwritten (legacy snapshots behave exactly as before).
  * A current key that is missing or not numeric is skipped; the engine then uses its own
    documented default (leads 120, conversion 8.0%, active clients 15).
  * `conversion_rate` > 1.0 cannot be a valid decimal ratio; it is taken as already being a
    percentage and NOT multiplied again (prevents a double conversion). Exactly 1.0 is read as 100%.
  * The input snapshot is never mutated (its integrity hash stays valid); a copy is returned.

Deliberately NOT mapped (outside the approved mapping; the engine keeps using its defaults):
  delivery_state.active_team_capacity_fte / avg_completion_weeks (snapshot has developer_headcount),
  financial_state.monthly_burn_rate_usd (snapshot has monthly_operating_cost_usd),
  ai_state.ai_cost_per_client_usd, and the engine's fixed 3% churn / 1.5 support rate.
"""

from typing import Any, Dict

from app.services.digital_twin.base import TwinState

# (engine legacy key, current snapshot key)
_DIRECT_MAP = (
    ("inbound_leads_count", "leads_count"),
    ("active_clients_count", "active_clients"),
)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def map_commercial_state(commercial: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of `commercial` with legacy engine keys derived from current keys."""
    mapped = dict(commercial)
    for legacy_key, current_key in _DIRECT_MAP:
        if legacy_key not in mapped and _is_number(mapped.get(current_key)):
            mapped[legacy_key] = mapped[current_key]
    if "conversion_rate_percentage" not in mapped and _is_number(mapped.get("conversion_rate")):
        rate = float(mapped["conversion_rate"])
        mapped["conversion_rate_percentage"] = rate if rate > 1.0 else rate * 100.0
    return mapped


def adapt_snapshot_for_engine(state: TwinState) -> TwinState:
    """Return a copy of `state` whose commercial_state also carries the legacy engine keys."""
    mapped = map_commercial_state(state.commercial_state)
    if mapped == state.commercial_state:
        return state
    return state.model_copy(update={"commercial_state": mapped})
