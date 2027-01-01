"""Handlers known to crash. The private preview refuses them with 503 until they are properly fixed.

documents, files, search: read a tenant off ``User``, which has none (Stage 2, T1).
support, projects: call a service or repository method that cannot accept the call (Stage 3).
tests/unit/backend/test_preview_known_defects.py fails if this list drifts from the code.
"""

BROKEN_HANDLERS = {
    "documents": (
        "approve_document",
        "create_document",
        "create_share_link",
        "get_document",
        "list_documents",
        "submit_for_review",
    ),
    "files": (
        "download_file",
        "get_file",
        "list_files",
        "upload_file",
    ),
    "projects": (
        "create_project",
    ),
    "search": (
        "create_pin",
        "create_saved_search",
        "delete_saved_search",
        "execute_search",
        "get_search_suggestions",
        "list_pins",
        "list_saved_searches",
        "remove_pin",
    ),
    "support": (
        "add_evidence_to_request",
        "complete_work_order",
        "create_incident",
        "create_knowledge_article",
        "create_maintenance_plan",
        "create_sla_policy",
        "create_support_request",
        "create_warranty",
        "detect_support_opportunities",
        "evaluate_warranty",
        "get_client_health",
        "get_project_sla_policy",
        "list_knowledge_articles",
        "list_maintenance_plans",
        "list_support_opportunities",
        "list_support_requests",
        "list_warranties",
        "list_work_orders",
        "schedule_work_order",
        "troubleshoot_support_request",
        "update_incident_status",
        "update_support_request_status",
    ),
}
