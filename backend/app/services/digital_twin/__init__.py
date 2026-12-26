"""
Digital Twin Services Module.

Phase 84 Enterprise Digital Twin Services (API-facing static services) and the restored
Phase 50 Unified Digital Twin & Business Simulation Engine exports.
"""

from app.services.digital_twin.base import (
    Assumption,
    CalibrationReport,
    CounterfactualResult,
    DecisionOption,
    DecisionRecord,
    DecisionStatus,
    EntityDomain,
    OutcomeRecord,
    Parameter,
    Scenario,
    ScenarioStatus,
    ScenarioType,
    SensitivityLevel,
    SensitivityRanking,
    SimulationMethod,
    SimulationResult,
    TimeHorizon,
    TwinEntity,
    TwinRelationship,
    TwinState,
)
from app.services.digital_twin.state import DigitalTwinStateManager
from app.services.digital_twin.scenarios import ScenarioEngine, DigitalTwinScenariosService
from app.services.digital_twin.simulation import SimulationEngine, DigitalTwinSimulationService
from app.services.digital_twin.sensitivity import SensitivityAnalyzer
from app.services.digital_twin.counterfactual import CounterfactualEngine
from app.services.digital_twin.decisions import DecisionSupportManager
from app.services.digital_twin.calibration import OutcomeLearningManager
from app.services.digital_twin.service import DigitalTwinPlatformService

from app.services.digital_twin.entities import DigitalTwinEntitiesService
from app.services.digital_twin.snapshots import DigitalTwinSnapshotsService
from app.services.digital_twin.optimization import DigitalTwinOptimizationService
from app.services.digital_twin.recommendations import DigitalTwinRecommendationsService
from app.services.digital_twin.copilot import DigitalTwinCopilotService
from app.services.digital_twin.autonomy import DigitalTwinAutonomyService

__all__ = [
    # Phase 84 services (unchanged)
    "DigitalTwinEntitiesService",
    "DigitalTwinSnapshotsService",
    "DigitalTwinScenariosService",
    "DigitalTwinSimulationService",
    "DigitalTwinOptimizationService",
    "DigitalTwinRecommendationsService",
    "DigitalTwinCopilotService",
    "DigitalTwinAutonomyService",
    # Phase 50 models and engines (restored)
    "Assumption", "CalibrationReport", "CounterfactualResult", "DecisionOption", "DecisionRecord",
    "DecisionStatus", "EntityDomain", "OutcomeRecord", "Parameter", "Scenario", "ScenarioStatus",
    "ScenarioType", "SensitivityLevel", "SensitivityRanking", "SimulationMethod", "SimulationResult",
    "TimeHorizon", "TwinEntity", "TwinRelationship", "TwinState", "DigitalTwinStateManager",
    "ScenarioEngine", "SimulationEngine", "SensitivityAnalyzer", "CounterfactualEngine",
    "DecisionSupportManager", "OutcomeLearningManager", "DigitalTwinPlatformService",
]
