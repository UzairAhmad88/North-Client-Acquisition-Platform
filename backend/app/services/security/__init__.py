import importlib.util
import os

# 1. Dynamically preserve legacy SecurityService from backend/app/services/security.py
_sec_file = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "security.py"))
if os.path.exists(_sec_file):
    _spec = importlib.util.spec_from_file_location("app.services.security_legacy", _sec_file)
    if _spec and _spec.loader:
        _sec_module = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_sec_module)
        SecurityService = getattr(_sec_module, "SecurityService", None)
else:
    SecurityService = None

# 2. Phase 66 Modular Security Services
from app.services.security.assets import AssetSecurityService
from app.services.security.identities import IdentitySecurityService
from app.services.security.devices import DeviceSecurityService
from app.services.security.service_identity import ServiceIdentityService
from app.services.security.agent_identity import AgentSecurityGovernanceService
from app.services.security.authorization import AuthorizationService
from app.services.security.zero_trust import ZeroTrustEvaluationService
from app.services.security.privileged_access import PrivilegedAccessService
from app.services.security.sessions import SessionSecurityService
from app.services.security.tokens import TokenSecurityService
from app.services.security.secrets import SecretGovernanceService
from app.services.security.certificates import CertificateSecurityService
from app.services.security.events import SecurityEventPipelineService
from app.services.security.normalization import TelemetryNormalizationService
from app.services.security.correlation import EventCorrelationService
from app.services.security.detections import DetectionEngineService
from app.services.security.alerts import SecurityAlertService
from app.services.security.threat_intelligence import ThreatIntelligenceService
from app.services.security.vulnerabilities import VulnerabilityManagementService
from app.services.security.sbom import SbomService
from app.services.security.application_security import ApplicationSecurityService
from app.services.security.cloud_security import CloudSecurityService
from app.services.security.data_security import DataSecurityDefenseService
from app.services.security.ai_security import AiSecurityGuardrailsService
from app.services.security.retrieval_security import RetrievalSecurityService
from app.services.security.incident import IncidentResponseLifecycleService
from app.services.security.investigation import SecurityInvestigationService
from app.services.security.forensics import DigitalForensicsService
from app.services.security.playbooks import SecurityPlaybookService
from app.services.security.response import AutomatedResponseService
from app.services.security.risk import SecurityRiskScoringService
from app.services.security.compliance import ComplianceFrameworkService
from app.services.security.policy import SecurityPolicyManagementService
from app.services.security.audit import SecurityAuditTrailService
from app.services.security.security_graph import SecurityGraphService
from app.services.security.analytics import SecurityAnalyticsService
from app.services.security.validation import SecurityInputValidationService
from app.services.security.service import AutonomousCybersecurityZeroTrustService

__all__ = [
    "SecurityService",
    "AssetSecurityService",
    "IdentitySecurityService",
    "DeviceSecurityService",
    "ServiceIdentityService",
    "AgentSecurityGovernanceService",
    "AuthorizationService",
    "ZeroTrustEvaluationService",
    "PrivilegedAccessService",
    "SessionSecurityService",
    "TokenSecurityService",
    "SecretGovernanceService",
    "CertificateSecurityService",
    "SecurityEventPipelineService",
    "TelemetryNormalizationService",
    "EventCorrelationService",
    "DetectionEngineService",
    "SecurityAlertService",
    "ThreatIntelligenceService",
    "VulnerabilityManagementService",
    "SbomService",
    "ApplicationSecurityService",
    "CloudSecurityService",
    "DataSecurityDefenseService",
    "AiSecurityGuardrailsService",
    "RetrievalSecurityService",
    "IncidentResponseLifecycleService",
    "SecurityInvestigationService",
    "DigitalForensicsService",
    "SecurityPlaybookService",
    "AutomatedResponseService",
    "SecurityRiskScoringService",
    "ComplianceFrameworkService",
    "SecurityPolicyManagementService",
    "SecurityAuditTrailService",
    "SecurityGraphService",
    "SecurityAnalyticsService",
    "SecurityInputValidationService",
    "AutonomousCybersecurityZeroTrustService",
]
