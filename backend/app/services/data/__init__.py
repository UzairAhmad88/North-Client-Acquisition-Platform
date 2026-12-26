import importlib.util
import os

_data_file = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "data.py"))
if os.path.exists(_data_file):
    _spec = importlib.util.spec_from_file_location("app.services.data_legacy", _data_file)
    if _spec and _spec.loader:
        _data_module = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_data_module)
        DataPlatformService = getattr(_data_module, "DataPlatformService", None)
else:
    DataPlatformService = None

from app.services.data.sources import SourcesService, SourcesService as DataSourceService
from app.services.data.connectors import ConnectorsService, ConnectorsService as DataConnectorService
from app.services.data.ingestion import IngestionService, IngestionService as DataIngestionService
from app.services.data.pipelines import PipelinesService, PipelinesService as DataPipelineService
from app.services.data.orchestration import OrchestrationService, OrchestrationService as PipelineOrchestrationService
from app.services.data.lake import LakeService, LakeService as DataLakeService
from app.services.data.warehouse import WarehouseService, WarehouseService as DataWarehouseService
from app.services.data.marts import MartsService, MartsService as DataMartService
from app.services.data.products import ProductsService, ProductsService as DataProductService
from app.services.data.contracts import ContractsService, ContractsService as DataContractService
from app.services.data.schema_registry import SchemaRegistryService
from app.services.data.quality import QualityService, QualityService as DataQualityService
from app.services.data.observability import ObservabilityService, ObservabilityService as DataObservabilityService
from app.services.data.incidents import IncidentsService, IncidentsService as DataIncidentService
from app.services.data.lineage import LineageService, LineageService as DataLineageService
from app.services.data.catalog import CatalogService, CatalogService as DataCatalogService
from app.services.data.metadata import MetadataService
from app.services.data.glossary import GlossaryService, GlossaryService as BusinessGlossaryService
from app.services.data.semantic_layer import SemanticLayerService
from app.services.data.metrics import MetricsService, MetricsService as MetricStoreService
from app.services.data.master_data import MasterDataService
from app.services.data.entity_resolution import EntityResolutionService
from app.services.data.knowledge_graph import KnowledgeGraphService
from app.services.data.documents import DocumentsService, DocumentsService as DocumentKnowledgeService
from app.services.data.search import SearchService, SearchService as EnterpriseSearchService
from app.services.data.memory import MemoryService, MemoryService as EnterpriseMemoryService
from app.services.data.retrieval import RetrievalService, RetrievalService as KnowledgeRAGService
from app.services.data.datasets import DatasetsService, DatasetsService as AIDatasetService
from app.services.data.features import FeaturesService, FeaturesService as FeatureStoreService
from app.services.data.ai_governance import AiDataGovernanceService, AiDataGovernanceService as AIDataGovernanceService
from app.services.data.privacy import PrivacyService
from app.services.data.classification import DataClassificationService
from app.services.data.access_control import DataAccessControlService
from app.services.data.masking import DataMaskingService
from app.services.data.retention import DataRetentionService
from app.services.data.deletion import DataDeletionService
from app.services.data.sharing import DataSharingService
from app.services.data.exports import DataExportService
from app.services.data.analytics import AnalyticsService
from app.services.data.alerts import DataAlertService
from app.services.data.forecasting import DataForecastingService
from app.services.data.simulation import DataSimulationService
from app.services.data.costs import DataCostService
from app.services.data.security import DataSecurityService
from app.services.data.reliability import DataReliabilityService
from app.services.data.recommendations import DataRecommendationService
from app.services.data.validation import QueryValidationService
from app.services.data.service import AutonomousDataKnowledgeOperatingSystemService

__all__ = [
    "SourcesService",
    "DataSourceService",
    "ConnectorsService",
    "DataConnectorService",
    "IngestionService",
    "DataIngestionService",
    "PipelinesService",
    "DataPipelineService",
    "OrchestrationService",
    "PipelineOrchestrationService",
    "LakeService",
    "DataLakeService",
    "WarehouseService",
    "DataWarehouseService",
    "MartsService",
    "DataMartService",
    "ProductsService",
    "DataProductService",
    "ContractsService",
    "DataContractService",
    "SchemaRegistryService",
    "QualityService",
    "DataQualityService",
    "ObservabilityService",
    "DataObservabilityService",
    "IncidentsService",
    "DataIncidentService",
    "LineageService",
    "DataLineageService",
    "CatalogService",
    "DataCatalogService",
    "MetadataService",
    "GlossaryService",
    "BusinessGlossaryService",
    "SemanticLayerService",
    "MetricsService",
    "MetricStoreService",
    "MasterDataService",
    "EntityResolutionService",
    "KnowledgeGraphService",
    "DocumentsService",
    "DocumentKnowledgeService",
    "SearchService",
    "EnterpriseSearchService",
    "MemoryService",
    "EnterpriseMemoryService",
    "RetrievalService",
    "KnowledgeRAGService",
    "DatasetsService",
    "AIDatasetService",
    "FeaturesService",
    "FeatureStoreService",
    "AiDataGovernanceService",
    "AIDataGovernanceService",
    "PrivacyService",
    "DataClassificationService",
    "DataAccessControlService",
    "DataMaskingService",
    "DataRetentionService",
    "DataDeletionService",
    "DataSharingService",
    "DataExportService",
    "AnalyticsService",
    "DataAlertService",
    "DataForecastingService",
    "DataSimulationService",
    "DataCostService",
    "DataSecurityService",
    "DataReliabilityService",
    "DataRecommendationService",
    "QueryValidationService",
    "AutonomousDataKnowledgeOperatingSystemService",
    "DataPlatformService",
]
