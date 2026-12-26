"""
Phase 55: Unified Product & Innovation Intelligence, Idea Discovery, Validation & R&D Platform Services module.
"""

from app.services.innovation.base import (
    InnovationStage,
    HorizonLevel,
    ProblemStatus,
    IdeaStatus,
    HypothesisStatus,
    ExperimentType,
    ExperimentStatus,
    StatisticalOutcome,
    GateStage,
    GateDecision,
    PivotAction,
)
from app.services.innovation.workspaces import InnovationWorkspaceManager
from app.services.innovation.problems_opportunities import ProblemOpportunityManager
from app.services.innovation.ideas import IdeaManager
from app.services.innovation.hypotheses_assumptions import HypothesisAssumptionManager
from app.services.innovation.experiments_validation import ExperimentValidationManager
from app.services.innovation.concepts_business_cases import ProductConceptBusinessCaseManager
from app.services.innovation.portfolios_gates import PortfolioGateManager
from app.services.innovation.service import (
    InnovationPlatformService,
    global_innovation_service,
)

__all__ = [
    "InnovationStage",
    "HorizonLevel",
    "ProblemStatus",
    "IdeaStatus",
    "HypothesisStatus",
    "ExperimentType",
    "ExperimentStatus",
    "StatisticalOutcome",
    "GateStage",
    "GateDecision",
    "PivotAction",
    "InnovationWorkspaceManager",
    "ProblemOpportunityManager",
    "IdeaManager",
    "HypothesisAssumptionManager",
    "ExperimentValidationManager",
    "ProductConceptBusinessCaseManager",
    "PortfolioGateManager",
    "InnovationPlatformService",
    "global_innovation_service",
]
