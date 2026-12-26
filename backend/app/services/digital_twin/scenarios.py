"""
Scenario Engine for Phase 50: Unified Digital Twin.
Handles scenario definition, parameter overrides, assumption tracking, and constraint validation.

RESTORED in Phase 13.11C from surviving Python 3.13 bytecode (see the Phase 13.11B recovery
report). Imports are canonical `app.*` only. `ScenarioEngine` is the recovered Phase 50 engine;
the unchanged Phase 84 What-If Scenario Builder & Decision Tree Service
(consumed by app.api.v1.digital_twin) lives below it in this module.
"""

from datetime import datetime, timezone
import logging
from typing import Any, Dict, List, Optional
import uuid

from app.services.digital_twin.base import (
    Assumption,
    Parameter,
    Scenario,
    ScenarioStatus,
    ScenarioType,
    TimeHorizon,
    SimulationMethod,
)
from app.services.digital_twin.state import DigitalTwinStateManager

logger = logging.getLogger(__name__)


class ScenarioEngine:
    """
    Manages Scenario Lifecycles, Parameter Validation, Assumptions, and Constraints.
    Guarantees no production state mutation.
    """

    DEFAULT_PARAMETERS = {
        "lead_volume_monthly": {"name": "Monthly Inbound Leads", "value": 120.0, "unit": "LEADS", "min": 0, "max": 10000},
        "lead_conversion_rate": {"name": "Lead to Client Conversion Rate", "value": 0.08, "unit": "RATIO", "min": 0.0, "max": 1.0},
        "average_deal_value_usd": {"name": "Average Deal Size (USD)", "value": 4500.0, "unit": "USD", "min": 500, "max": 100000},
        "developer_capacity_fte": {"name": "Active Engineering Capacity (FTE)", "value": 6.0, "unit": "FTE", "min": 1, "max": 100},
        "project_duration_weeks": {"name": "Average Project Delivery Weeks", "value": 6.0, "unit": "WEEKS", "min": 1, "max": 52},
        "client_churn_rate_monthly": {"name": "Monthly Client Churn Rate", "value": 0.03, "unit": "RATIO", "min": 0.0, "max": 1.0},
        "monthly_operating_cost_usd": {"name": "Base Monthly OpEx (USD)", "value": 18000.0, "unit": "USD", "min": 1000, "max": 500000},
        "ai_cost_per_client_usd": {"name": "AI Token/Execution Cost Per Client", "value": 45.0, "unit": "USD", "min": 0, "max": 1000},
        "support_ticket_rate_per_client": {"name": "Monthly Support Tickets / Client", "value": 1.5, "unit": "TICKETS", "min": 0, "max": 50},
    }

    def __init__(self, state_manager: Optional[DigitalTwinStateManager] = None):
        self.state_manager = state_manager or DigitalTwinStateManager()

    def create_scenario(
        self,
        name: str,
        twin_model_id: str,
        scenario_type: ScenarioType = ScenarioType.GROWTH,
        time_horizon: TimeHorizon = TimeHorizon.MONTH_12,
        simulation_method: SimulationMethod = SimulationMethod.MONTE_CARLO,
        parameter_overrides: Optional[Dict[str, float]] = None,
        custom_assumptions: Optional[List[Dict[str, Any]]] = None,
        constraints: Optional[List[Dict[str, Any]]] = None,
        baseline_snapshot_id: Optional[str] = None,
        tenant_id: str = "default_tenant",
        created_by: str = "executive_user",
    ) -> Scenario:
        """Creates a fully validated Scenario with explicit assumptions and constraints."""
        overrides = parameter_overrides or {}
        assumptions = []


        for param_code, assumed_val in overrides.items():
            baseline_val = self.DEFAULT_PARAMETERS.get(param_code, {}).get("value", assumed_val)
            delta = ((assumed_val - baseline_val) / baseline_val * 100.0) if baseline_val != 0 else 0.0
            param_meta = self.DEFAULT_PARAMETERS.get(param_code, {"name": param_code})

            assumptions.append(
                Assumption(
                    name=f"Assumption: {param_meta.get('name', param_code)}",
                    description=f"Assumes {param_code} shifts from {baseline_val} to {assumed_val} ({delta:+.1f}%)",
                    parameter_code=param_code,
                    baseline_value=float(baseline_val),
                    assumed_value=float(assumed_val),
                    delta_percentage=round(delta, 2),
                    source_basis="SCENARIO_PARAMETER_OVERRIDE",
                    confidence_score=0.85,
                )
            )

        if custom_assumptions:
            for item in custom_assumptions:
                assumptions.append(
                    Assumption(
                        name=item.get("name", "Custom Assumption"),
                        description=item.get("description", ""),
                        parameter_code=item.get("parameter_code", "CUSTOM"),
                        baseline_value=float(item.get("baseline_value", 0.0)),
                        assumed_value=float(item.get("assumed_value", 0.0)),
                        delta_percentage=float(item.get("delta_percentage", 0.0)),
                        source_basis=item.get("source_basis", "DOMAIN_EXPERT"),
                        confidence_score=float(item.get("confidence_score", 0.8)),
                    )
                )

        default_constraints = [
            {"name": "Max Team Capacity", "type": "CAPACITY", "metric": "active_projects_per_fte", "max_threshold": 3.0},
            {"name": "Min Gross Margin", "type": "FINANCIAL", "metric": "gross_margin_percentage", "min_threshold": 25.0},
            {"name": "Max Monthly AI Spend", "type": "BUDGET", "metric": "monthly_ai_cost_usd", "max_threshold": 10000.0},
        ]
        active_constraints = constraints if constraints is not None else default_constraints

        scenario = Scenario(
            tenant_id=tenant_id,
            twin_model_id=twin_model_id,
            name=name,
            scenario_type=scenario_type,
            time_horizon=time_horizon,
            simulation_method=simulation_method,
            baseline_snapshot_id=baseline_snapshot_id,
            parameter_overrides=overrides,
            assumptions=assumptions,
            constraints=active_constraints,
            status=ScenarioStatus.CONFIGURED,
            created_by=created_by,
        )
        return scenario

    def validate_scenario(self, scenario: Scenario) -> Dict[str, Any]:
        """Validates bounds and dependencies for scenario parameters before simulation."""
        issues = []
        for param_code, val in scenario.parameter_overrides.items():
            if param_code not in self.DEFAULT_PARAMETERS: continue
            param_def = self.DEFAULT_PARAMETERS[param_code]
            min_b = param_def.get("min")
            max_b = param_def.get("max")
            if min_b is not None and val < min_b:
                issues.append(f"Parameter '{param_code}' value {val} is below allowed minimum {min_b}")
            if max_b is not None and val > max_b:
                issues.append(f"Parameter '{param_code}' value {val} is above allowed maximum {max_b}")

        is_valid = len(issues) == 0
        status = ScenarioStatus.READY_FOR_SIMULATION if is_valid else ScenarioStatus.DRAFT
        scenario.status = status

        return {
            "is_valid": is_valid,
            "scenario_code": scenario.scenario_code,
            "status": scenario.status,
            "issues": issues,
            "assumptions_count": len(scenario.assumptions),
            "constraints_count": len(scenario.constraints),
        }


class DigitalTwinScenariosService:
    @staticmethod
    def get_scenarios() -> List[Dict[str, Any]]:
        return [
            {
                "id": "scn-sales-surge-20",
                "name": "What if Sales Growth Surges by 20% in Q4?",
                "scenario_type": "WHAT_IF",
                "variables": {
                    "sales_growth_multiplier": 1.20,
                    "customer_onboarding_load": "+24%",
                    "api_traffic_increase": "+35%"
                },
                "constraints": {
                    "max_db_connections": 500,
                    "max_gpu_budget_usd": 45000.00
                },
                "owner": "Executive Strategy Group",
                "status": "COMPLETED"
            },
            {
                "id": "scn-resource-loss-devs",
                "name": "What if 2 Lead Backend Engineers Depart?",
                "scenario_type": "WHAT_IF",
                "variables": {
                    "team_capacity_reduction": "-25%",
                    "key_project_delay_days": "+14"
                },
                "constraints": {
                    "project_deadline_flexibility": "STRICT"
                },
                "owner": "Engineering Ops",
                "status": "COMPLETED"
            }
        ]
