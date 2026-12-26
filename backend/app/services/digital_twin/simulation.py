"""
Simulation Engine for Phase 50: Unified Digital Twin.
Supports Deterministic and Monte Carlo simulations with uncertainty distributions (P10-P90).
Operates in strict sandboxed isolation with zero production state mutations.

RESTORED in Phase 13.11C from surviving Python 3.13 bytecode (see the Phase 13.11B recovery
report). Imports are canonical `app.*` only. `SimulationEngine` is the recovered Phase 50 engine;
the unchanged Phase 84 Monte Carlo & Discrete Event Enterprise Simulation Service
(consumed by app.api.v1.digital_twin) lives below it in this module.
"""

from datetime import datetime, timezone
import logging
import math
import random
import time
from typing import Any, Dict, List, Optional
import uuid

from app.services.digital_twin.base import (
    Scenario,
    SimulationMethod,
    SimulationResult,
    TimeHorizon,
    TwinState,
)
from app.services.digital_twin.state import DigitalTwinStateManager
from app.services.digital_twin.snapshot_compat import adapt_snapshot_for_engine

logger = logging.getLogger(__name__)


class SimulationEngine:
    """
    Sandboxed Simulation Engine for Enterprise Digital Twin.
    Computes business projections, capacity bottlenecks, financial metrics, and probability envelopes.
    """

    HORIZON_MONTHS = {
        TimeHorizon.MONTH_1: 1,
        TimeHorizon.MONTH_3: 3,
        TimeHorizon.MONTH_6: 6,
        TimeHorizon.MONTH_12: 12,
        TimeHorizon.MONTH_24: 24,
        TimeHorizon.CUSTOM: 12,
    }

    def __init__(self, state_manager: Optional[DigitalTwinStateManager] = None):
        self.state_manager = state_manager or DigitalTwinStateManager()

    def run_simulation(
        self,
        scenario: Scenario,
        twin_state: Optional[TwinState] = None,
        iterations: int = 1000,
        random_seed: Optional[int] = 42,
    ) -> SimulationResult:
        """
        Executes sandboxed simulation for the scenario against the provided point-in-time twin state.
        Ensures strict isolation from production databases.
        """
        start_time = time.time()
        base_state = twin_state or self.state_manager.generate_snapshot(tenant_id=scenario.tenant_id)
        # Phase 13.11C compatibility boundary (the only deviation from the recovered text): expose
        # legacy engine keys derived from the current snapshot schema; no formula is changed.
        base_state = adapt_snapshot_for_engine(base_state)

        method = scenario.simulation_method
        if method == SimulationMethod.DETERMINISTIC:
            res = self._run_deterministic(scenario, base_state)
        else:

            res = self._run_monte_carlo(scenario, base_state, iterations=iterations, seed=random_seed)

        runtime = round(time.time() - start_time, 4)
        res.runtime_seconds = runtime
        return res

    def _get_horizon_months(self, horizon: TimeHorizon) -> int:
        return self.HORIZON_MONTHS.get(horizon, 12)

    def _extract_effective_parameters(self, scenario: Scenario, state: TwinState) -> Dict[str, float]:
        """Merges snapshot state baseline metrics with scenario parameter overrides."""

        commercial = state.commercial_state
        financial = state.financial_state
        delivery = state.delivery_state
        ai = state.ai_state

        leads_monthly = float(commercial.get("inbound_leads_count", 120))
        conversion_rate = float(commercial.get("conversion_rate_percentage", 8.0)) / 100.0
        deal_value = float(commercial.get("average_deal_value_usd", 4500.0))
        fte_capacity = float(delivery.get("active_team_capacity_fte", 6.0))
        project_weeks = float(delivery.get("avg_completion_weeks", 6.0))
        churn_rate = 0.03
        monthly_opex = float(financial.get("monthly_burn_rate_usd", 18000.0))
        ai_cost_per_client = float(ai.get("ai_cost_per_client_usd", 45.0))
        support_rate_client = 1.5

        params = {
            "lead_volume_monthly": leads_monthly,
            "lead_conversion_rate": conversion_rate,
            "average_deal_value_usd": deal_value,
            "developer_capacity_fte": fte_capacity,
            "project_duration_weeks": project_weeks,
            "client_churn_rate_monthly": churn_rate,
            "monthly_operating_cost_usd": monthly_opex,
            "ai_cost_per_client_usd": ai_cost_per_client,
            "support_ticket_rate_per_client": support_rate_client,
        }


        for k, v in scenario.parameter_overrides.items():
            params[k] = float(v)

        return params

    def _evaluate_month_step(self, params: Dict[str, float], active_clients: float) -> Dict[str, float]:
        """Calculates single month operational & financial metrics."""
        leads = max(0.0, params["lead_volume_monthly"])
        conv = max(0.0, min(1.0, params["lead_conversion_rate"]))
        deal_val = max(0.0, params["average_deal_value_usd"])
        churn = max(0.0, min(1.0, params["client_churn_rate_monthly"]))
        fte = max(1.0, params["developer_capacity_fte"])
        opex = max(0.0, params["monthly_operating_cost_usd"])
        ai_per_client = max(0.0, params["ai_cost_per_client_usd"])

        new_clients = leads * conv
        retained_clients = active_clients * (1.0 - churn)
        ending_clients = retained_clients + new_clients

        new_deal_rev = new_clients * deal_val
        recurring_rev = retained_clients * (deal_val * 0.25)
        total_revenue = new_deal_rev + recurring_rev

        ai_cost = ending_clients * ai_per_client
        cogs = ending_clients * 350.0 + ai_cost
        gross_profit = total_revenue - cogs
        net_profit = gross_profit - opex
        gross_margin = (gross_profit / total_revenue * 100.0) if total_revenue > 0 else 0.0


        max_deliverable_projects = fte * 2.5
        capacity_utilization = (ending_clients / max_deliverable_projects * 100.0) if max_deliverable_projects > 0 else 100.0

        return {
            "ending_clients": ending_clients,
            "new_clients": new_clients,
            "total_revenue": total_revenue,
            "gross_profit": gross_profit,
            "net_profit": net_profit,
            "gross_margin": gross_margin,
            "cogs": cogs,
            "ai_cost": ai_cost,
            "capacity_utilization": capacity_utilization,
        }

    def _run_deterministic(self, scenario: Scenario, state: TwinState) -> SimulationResult:
        """Executes point-in-time deterministic forward calculation."""
        params = self._extract_effective_parameters(scenario, state)
        months = self._get_horizon_months(scenario.time_horizon)

        active_clients = float(state.commercial_state.get("active_clients_count", 15))
        total_revenue_accum = 0.0
        total_gross_profit_accum = 0.0
        total_net_profit_accum = 0.0
        total_ai_cost_accum = 0.0
        monthly_records = []

        for m in range(1, months + 1):
            step = self._evaluate_month_step(params, active_clients)
            active_clients = step["ending_clients"]
            total_revenue_accum += step["total_revenue"]
            total_gross_profit_accum += step["gross_profit"]
            total_net_profit_accum += step["net_profit"]
            total_ai_cost_accum += step["ai_cost"]
            monthly_records.append({"month": m, **step})

        avg_margin = (total_gross_profit_accum / total_revenue_accum * 100.0) if total_revenue_accum > 0 else 0.0
        final_step = monthly_records[-1] if monthly_records else {}

        metrics_summary = {
            "horizon_months": months,
            "cumulative_revenue_usd": round(total_revenue_accum, 2),
            "cumulative_gross_profit_usd": round(total_gross_profit_accum, 2),
            "cumulative_net_profit_usd": round(total_net_profit_accum, 2),
            "cumulative_ai_cost_usd": round(total_ai_cost_accum, 2),
            "average_gross_margin_percentage": round(avg_margin, 2),
            "ending_active_clients": round(active_clients, 1),
            "final_capacity_utilization_percentage": round(final_step.get("capacity_utilization", 0.0), 2),
        }


        violations = self._check_constraints(scenario.constraints, metrics_summary)


        assumptions_applied = [
            {"code": a.parameter_code, "name": a.name, "delta": a.delta_percentage}
            for a in scenario.assumptions
        ]

        uncertainty = {
            "cumulative_revenue_usd": {"expected": round(total_revenue_accum, 2), "p10": round(total_revenue_accum * 0.95, 2), "p50": round(total_revenue_accum, 2), "p90": round(total_revenue_accum * 1.05, 2)},
            "cumulative_net_profit_usd": {"expected": round(total_net_profit_accum, 2), "p10": round(total_net_profit_accum * 0.9, 2), "p50": round(total_net_profit_accum, 2), "p90": round(total_net_profit_accum * 1.1, 2)},
            "capacity_utilization_percentage": {"expected": round(final_step.get("capacity_utilization", 0.0), 2), "p10": round(final_step.get("capacity_utilization", 0.0) * 0.95, 2), "p50": round(final_step.get("capacity_utilization", 0.0), 2), "p90": round(final_step.get("capacity_utilization", 0.0) * 1.05, 2)},
        }

        return SimulationResult(
            simulation_code=f"SIM-{uuid.uuid4().hex[:8].upper()}",
            scenario_id=scenario.scenario_code,
            method=SimulationMethod.DETERMINISTIC,
            iterations=1,
            runtime_seconds=0.0,
            metrics_summary=metrics_summary,
            uncertainty_distribution=uncertainty,
            constraint_violations=violations,
            is_sandboxed=True,
            assumptions_applied=assumptions_applied,
        )

    def _run_monte_carlo(
        self,
        scenario: Scenario,
        state: TwinState,
        iterations: int = 1000,
        seed: Optional[int] = 42,
    ) -> SimulationResult:
        """Executes Monte Carlo stochastic simulation computing P10, P25, P50, P75, P90 envelopes."""
        if seed is not None:
            random.seed(seed)

        base_params = self._extract_effective_parameters(scenario, state)
        months = self._get_horizon_months(scenario.time_horizon)
        start_clients = float(state.commercial_state.get("active_clients_count", 15))

        revenues = []
        gross_profits = []
        net_profits = []
        ai_costs = []
        end_clients_list = []
        final_utilizations = []

        for _ in range(iterations):

            sim_params = dict(base_params)
            sim_params["lead_volume_monthly"] = max(0.0, random.gauss(base_params["lead_volume_monthly"], base_params["lead_volume_monthly"] * 0.15))
            sim_params["lead_conversion_rate"] = max(0.01, min(0.4, random.gauss(base_params["lead_conversion_rate"], base_params["lead_conversion_rate"] * 0.2)))
            sim_params["average_deal_value_usd"] = max(500.0, random.gauss(base_params["average_deal_value_usd"], base_params["average_deal_value_usd"] * 0.1))
            sim_params["client_churn_rate_monthly"] = max(0.005, min(0.2, random.gauss(base_params["client_churn_rate_monthly"], base_params["client_churn_rate_monthly"] * 0.25)))
            sim_params["ai_cost_per_client_usd"] = max(10.0, random.gauss(base_params["ai_cost_per_client_usd"], base_params["ai_cost_per_client_usd"] * 0.15))

            active_clients = start_clients
            run_rev = 0.0
            run_gp = 0.0
            run_np = 0.0
            run_ai = 0.0
            last_util = 0.0

            for _ in range(months):
                step = self._evaluate_month_step(sim_params, active_clients)
                active_clients = step["ending_clients"]
                run_rev += step["total_revenue"]
                run_gp += step["gross_profit"]
                run_np += step["net_profit"]
                run_ai += step["ai_cost"]
                last_util = step["capacity_utilization"]

            revenues.append(run_rev)
            gross_profits.append(run_gp)
            net_profits.append(run_np)
            ai_costs.append(run_ai)
            end_clients_list.append(active_clients)
            final_utilizations.append(last_util)


        def compute_dist(arr: List[float]) -> Dict[str, float]:
            sorted_arr = sorted(arr)
            n = len(sorted_arr)
            return {
                "expected": round(sum(sorted_arr) / n, 2),
                "p10": round(sorted_arr[int(n * 0.1)], 2),
                "p25": round(sorted_arr[int(n * 0.25)], 2),
                "p50": round(sorted_arr[int(n * 0.5)], 2),
                "p75": round(sorted_arr[int(n * 0.75)], 2),
                "p90": round(sorted_arr[int(n * 0.9)], 2),
                "min": round(sorted_arr[0], 2),
                "max": round(sorted_arr[-1], 2),
            }

        rev_dist = compute_dist(revenues)
        gp_dist = compute_dist(gross_profits)
        np_dist = compute_dist(net_profits)
        ai_dist = compute_dist(ai_costs)
        util_dist = compute_dist(final_utilizations)

        avg_margin = (gp_dist["expected"] / rev_dist["expected"] * 100.0) if rev_dist["expected"] > 0 else 0.0

        metrics_summary = {
            "horizon_months": months,
            "cumulative_revenue_usd": rev_dist["expected"],
            "cumulative_gross_profit_usd": gp_dist["expected"],
            "cumulative_net_profit_usd": np_dist["expected"],
            "cumulative_ai_cost_usd": ai_dist["expected"],
            "average_gross_margin_percentage": round(avg_margin, 2),
            "ending_active_clients": round(sum(end_clients_list) / len(end_clients_list), 1),
            "final_capacity_utilization_percentage": util_dist["expected"],
        }

        violations = self._check_constraints(scenario.constraints, metrics_summary)

        uncertainty_distribution = {
            "cumulative_revenue_usd": rev_dist,
            "cumulative_gross_profit_usd": gp_dist,
            "cumulative_net_profit_usd": np_dist,
            "cumulative_ai_cost_usd": ai_dist,
            "capacity_utilization_percentage": util_dist,
        }

        assumptions_applied = [
            {"code": a.parameter_code, "name": a.name, "delta": a.delta_percentage}
            for a in scenario.assumptions
        ]

        return SimulationResult(
            simulation_code=f"SIM-{uuid.uuid4().hex[:8].upper()}",
            scenario_id=scenario.scenario_code,
            method=SimulationMethod.MONTE_CARLO,
            iterations=iterations,
            runtime_seconds=0.0,
            metrics_summary=metrics_summary,
            uncertainty_distribution=uncertainty_distribution,
            constraint_violations=violations,
            is_sandboxed=True,
            assumptions_applied=assumptions_applied,
        )

    def _check_constraints(self, constraints: List[Dict[str, Any]], metrics: Dict[str, Any]) -> List[str]:
        """Validates simulated results against defined operational and financial boundary constraints."""
        violations = []
        for c in constraints:
            metric_key = c.get("metric")
            max_val = c.get("max_threshold")
            min_val = c.get("min_threshold")
            name = c.get("name", "Constraint")

            val = metrics.get(metric_key)
            if val is None: continue
            if max_val is not None and val > max_val:
                violations.append(f"Constraint '{name}' breached: {metric_key}={val} exceeds max {max_val}")
            if min_val is not None and val < min_val:
                violations.append(f"Constraint '{name}' breached: {metric_key}={val} is below min {min_val}")

        return violations


class DigitalTwinSimulationService:
    @staticmethod
    def run_simulation(scenario_id: str = "scn-sales-surge-20") -> Dict[str, Any]:
        return {
            "simulation_id": f"sim-run-1042",
            "scenario_id": scenario_id,
            "simulation_method": "MONTE_CARLO",
            "iterations": 10000,
            "p10_outcome": {
                "additional_quarterly_mrr_usd": 68000.00,
                "infrastructure_cost_increase_usd": 4200.00,
                "sla_breach_probability": 0.02
            },
            "p50_outcome": {
                "additional_quarterly_mrr_usd": 96500.00,
                "infrastructure_cost_increase_usd": 6800.00,
                "sla_breach_probability": 0.05
            },
            "p90_outcome": {
                "additional_quarterly_mrr_usd": 124000.00,
                "infrastructure_cost_increase_usd": 11200.00,
                "sla_breach_probability": 0.12
            },
            "expected_value_usd": 96500.00,
            "duration_seconds": 1.42
        }
