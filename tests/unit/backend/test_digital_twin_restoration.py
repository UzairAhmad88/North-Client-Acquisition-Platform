"""Restoration tests for the recovered Phase 50 ScenarioEngine / SimulationEngine (Phase 13.11C).

Expected numbers are derived by hand from the recovered formulas, independent of the engine code.
"""
import sys

import pytest

from app.services.digital_twin import (
    DigitalTwinScenariosService,
    DigitalTwinSimulationService,
    ScenarioEngine,
    SimulationEngine,
)
from app.services.digital_twin.base import ScenarioStatus, SimulationMethod, TimeHorizon
from app.services.digital_twin.snapshot_compat import adapt_snapshot_for_engine, map_commercial_state
from app.services.digital_twin.state import DigitalTwinStateManager

SM = DigitalTwinStateManager()
LEGACY = dict(  # a legacy-schema snapshot: engine keys present explicitly
    inbound_leads_count=120, conversion_rate_percentage=8.0, average_deal_value_usd=4500.0,
    active_clients_count=15,
)


def _snap(commercial):
    return SM.capture_snapshot(commercial_state=commercial)


def _det(**kw):
    return ScenarioEngine().create_scenario(name="t", twin_model_id="tw",
                                            simulation_method=SimulationMethod.DETERMINISTIC, **kw)


# ---------- recovered constants / formulas ----------
def test_default_parameters_and_bounds_are_the_recovered_values():
    dp = ScenarioEngine.DEFAULT_PARAMETERS
    assert len(dp) == 9
    assert dp["lead_volume_monthly"]["value"] == 120.0 and dp["lead_conversion_rate"]["value"] == 0.08
    assert dp["developer_capacity_fte"]["min"] == 1 and dp["project_duration_weeks"]["max"] == 52
    assert dp["monthly_operating_cost_usd"]["max"] == 500000


def test_default_constraints_are_the_recovered_three():
    sc = ScenarioEngine().create_scenario(name="t", twin_model_id="tw")
    assert [c["name"] for c in sc.constraints] == ["Max Team Capacity", "Min Gross Margin", "Max Monthly AI Spend"]
    assert sc.status == ScenarioStatus.CONFIGURED


def test_validation_messages_and_status_transitions():
    eng = ScenarioEngine()
    bad = eng.create_scenario(name="b", twin_model_id="tw",
                              parameter_overrides={"lead_conversion_rate": 1.5, "average_deal_value_usd": 10})
    res = eng.validate_scenario(bad)
    assert res["is_valid"] is False and bad.status == ScenarioStatus.DRAFT
    assert "Parameter 'lead_conversion_rate' value 1.5 is above allowed maximum 1.0" in res["issues"]
    assert "Parameter 'average_deal_value_usd' value 10.0 is below allowed minimum 500" in res["issues"]
    ok = eng.create_scenario(name="o", twin_model_id="tw", parameter_overrides={"developer_capacity_fte": 8.0})
    assert eng.validate_scenario(ok)["is_valid"] is True and ok.status == ScenarioStatus.READY_FOR_SIMULATION


def test_assumption_delta_calculation_and_unknown_parameter():
    sc = ScenarioEngine().create_scenario(name="a", twin_model_id="tw",
                                          parameter_overrides={"average_deal_value_usd": 5400.0, "made_up": 5.0})
    a = {x.parameter_code: x for x in sc.assumptions}
    assert (a["average_deal_value_usd"].baseline_value, a["average_deal_value_usd"].delta_percentage) == (4500.0, 20.0)
    assert a["made_up"].baseline_value == 5.0 and a["made_up"].delta_percentage == 0.0   # baseline defaults to assumed


def test_one_month_deterministic_matches_hand_calculation():
    res = SimulationEngine().run_simulation(
        _det(time_horizon=TimeHorizon.MONTH_1), twin_state=_snap(LEGACY))
    m = res.metrics_summary
    # new=120*.08=9.6; retained=15*.97=14.55; ending=24.15; rev=9.6*4500+14.55*4500*.25=59568.75
    assert m["cumulative_revenue_usd"] == 59568.75
    assert m["cumulative_ai_cost_usd"] == 1086.75                 # 24.15*45
    assert m["cumulative_gross_profit_usd"] == 50029.5            # rev - (24.15*350 + 1086.75) = 59568.75 - 9539.25
    assert m["cumulative_net_profit_usd"] == 32029.5              # - 18000 opex
    assert m["final_capacity_utilization_percentage"] == 161.0    # 24.15 / (6*2.5) * 100
    assert m["ending_active_clients"] == 24.1 and m["horizon_months"] == 1


def test_horizon_months_table():
    h = SimulationEngine.HORIZON_MONTHS
    assert [h[k] for k in (TimeHorizon.MONTH_1, TimeHorizon.MONTH_3, TimeHorizon.MONTH_6,
                           TimeHorizon.MONTH_12, TimeHorizon.MONTH_24, TimeHorizon.CUSTOM)] == [1, 3, 6, 12, 24, 12]


def test_deterministic_envelopes_are_fixed_multipliers():
    res = SimulationEngine().run_simulation(_det(), twin_state=_snap(LEGACY))
    d = res.uncertainty_distribution["cumulative_revenue_usd"]
    assert res.iterations == 1 and res.is_sandboxed is True
    assert d["p10"] == pytest.approx(d["expected"] * 0.95, abs=0.011) and d["p90"] == pytest.approx(d["expected"] * 1.05, abs=0.011)


# ---------- Monte Carlo ----------
def _mc(seed, iters=200):
    sc = ScenarioEngine().create_scenario(name="m", twin_model_id="tw", simulation_method=SimulationMethod.MONTE_CARLO)
    return SimulationEngine().run_simulation(sc, twin_state=_snap(LEGACY), iterations=iters, random_seed=seed)


def test_monte_carlo_is_reproducible_for_same_seed_and_differs_for_other_seed():
    assert _mc(7).metrics_summary == _mc(7).metrics_summary
    assert _mc(7).metrics_summary != _mc(8).metrics_summary


def test_monte_carlo_defaults_and_percentile_ordering():
    import inspect
    sig = inspect.signature(SimulationEngine.run_simulation).parameters
    assert sig["iterations"].default == 1000 and sig["random_seed"].default == 42
    res = _mc(3, 500)
    for dist in res.uncertainty_distribution.values():
        assert dist["min"] <= dist["p10"] <= dist["p25"] <= dist["p50"] <= dist["p75"] <= dist["p90"] <= dist["max"]
    assert res.iterations == 500 and res.method == SimulationMethod.MONTE_CARLO


# ---------- constraints ----------
def test_constraint_breach_messages_and_missing_metric_is_skipped():
    eng = SimulationEngine()
    metrics = {"x": 10.0}
    cons = [
        {"name": "Hi", "metric": "x", "max_threshold": 5.0},
        {"name": "Lo", "metric": "x", "min_threshold": 20.0},
        {"name": "Absent", "metric": "not_produced", "max_threshold": 1.0},
    ]
    assert eng._check_constraints(cons, metrics) == [
        "Constraint 'Hi' breached: x=10.0 exceeds max 5.0",
        "Constraint 'Lo' breached: x=10.0 is below min 20.0",
    ]


def test_recovered_default_constraints_reference_metrics_the_simulation_never_produces():
    """DOCUMENTED LIMITATION (owner decision pending): the default constraints are inert."""
    res = SimulationEngine().run_simulation(
        ScenarioEngine().create_scenario(name="d", twin_model_id="tw",
                                         simulation_method=SimulationMethod.DETERMINISTIC),
        twin_state=_snap(LEGACY))
    produced = set(res.metrics_summary)
    unsupported = {c["metric"] for c in ScenarioEngine().create_scenario(name="d", twin_model_id="tw").constraints
                   if c["metric"] not in produced}
    assert unsupported == {"active_projects_per_fte", "gross_margin_percentage", "monthly_ai_cost_usd"}
    assert res.constraint_violations == []


# ---------- snapshot-key compatibility ----------
def test_current_snapshot_keys_are_mapped_with_correct_units():
    cur = SM.capture_snapshot()                       # current schema (no legacy keys)
    assert "inbound_leads_count" not in cur.commercial_state
    mapped = adapt_snapshot_for_engine(cur).commercial_state
    assert mapped["inbound_leads_count"] == cur.commercial_state["leads_count"] == 140
    assert mapped["active_clients_count"] == cur.commercial_state["active_clients"] == 24
    assert mapped["conversion_rate_percentage"] == pytest.approx(8.0)       # 0.08 decimal -> 8.0 percent


def test_mapping_does_not_mutate_snapshot_and_keeps_integrity():
    cur = SM.capture_snapshot()
    before = dict(cur.commercial_state)
    adapt_snapshot_for_engine(cur)
    assert cur.commercial_state == before and SM.verify_snapshot_integrity(cur) is True


def test_legacy_keys_are_never_overwritten():
    legacy = {"inbound_leads_count": 5, "conversion_rate_percentage": 2.0, "active_clients_count": 3,
              "leads_count": 999, "conversion_rate": 0.5, "active_clients": 999}
    assert map_commercial_state(legacy) == legacy
    snap = _snap(LEGACY)
    assert adapt_snapshot_for_engine(snap) is snap                       # nothing to add -> same object


def test_conversion_rate_is_not_double_converted_and_bad_values_fall_back():
    assert map_commercial_state({"conversion_rate": 8.0})["conversion_rate_percentage"] == 8.0   # already percent
    assert map_commercial_state({"conversion_rate": 1.0})["conversion_rate_percentage"] == 100.0
    assert "conversion_rate_percentage" not in map_commercial_state({"conversion_rate": "8%"})
    assert "inbound_leads_count" not in map_commercial_state({"leads_count": None})
    assert "active_clients_count" not in map_commercial_state({"active_clients": True})


def test_current_and_legacy_snapshots_drive_the_engine_differently_as_expected():
    eng = SimulationEngine()
    legacy = eng.run_simulation(_det(), twin_state=_snap(LEGACY)).metrics_summary
    current = eng.run_simulation(_det(), twin_state=SM.capture_snapshot()).metrics_summary
    unmapped_defaults = eng.run_simulation(_det(), twin_state=_snap({"unrelated": 1})).metrics_summary
    assert legacy == unmapped_defaults                    # legacy values == engine defaults (120 / 8% / 15)
    assert current["cumulative_revenue_usd"] > legacy["cumulative_revenue_usd"]   # 140 leads / 24 clients now used


def test_engine_default_snapshot_path_uses_mapping():
    res = SimulationEngine().run_simulation(_det())       # engine generates its own current-schema snapshot
    cur = SimulationEngine().run_simulation(_det(), twin_state=SM.capture_snapshot())
    assert res.metrics_summary == cur.metrics_summary


# ---------- packaging / coexistence ----------
def test_phase84_services_still_work_and_exports_merged():
    assert DigitalTwinScenariosService.get_scenarios()[0]["id"] == "scn-sales-surge-20"
    assert DigitalTwinSimulationService.run_simulation()["iterations"] == 10000
    import app.services.digital_twin as pkg
    for name in ("ScenarioEngine", "SimulationEngine", "DigitalTwinPlatformService", "DigitalTwinScenariosService"):
        assert name in pkg.__all__ and hasattr(pkg, name)
    assert not [m for m in sys.modules if m == "backend" or m.startswith("backend.")]
