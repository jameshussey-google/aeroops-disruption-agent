"""Airline SOP & historical disruption retrieval via Vertex AI Search or persistent SQLite store."""

from __future__ import annotations

from typing import Any

from aeroops.config import AeroOpsConfig
from aeroops.memory.session_store import OperationalKnowledgeStore
from aeroops.observability.tracing import trace_span
from aeroops.schemas import ToolErrorResponse


def _query_vertex_ai_search(
    *,
    project_id: str,
    datastore_id: str,
    query: str,
    limit: int,
) -> list[dict[str, str]]:
    """Query Google Cloud Vertex AI Search datastore for airline SOP documents."""
    from google.cloud import discoveryengine_v1 as discoveryengine

    client = discoveryengine.SearchServiceClient()
    serving_config = (
        f"projects/{project_id}/locations/global/collections/default_collection/"
        f"dataStores/{datastore_id}/servingConfigs/default_config"
    )
    request = discoveryengine.SearchRequest(
        serving_config=serving_config,
        query=query,
        page_size=limit,
    )
    response = client.search(request=request)
    results: list[dict[str, str]] = []
    for item in response.results:
        doc_data = dict(item.document.derived_struct_data)
        results.append(
            {
                "section_id": item.document.id,
                "title": str(doc_data.get("title", "Nimbus Air SOP")),
                "content": str(doc_data.get("snippets", [{}])[0].get("snippet", "")),
            }
        )
    return results


def search_airline_ops_manual(
    query: str,
    max_results: int = 3,
    knowledge_store: OperationalKnowledgeStore | None = None,
) -> dict[str, Any]:
    """Search persistent Nimbus Air SOPs and historical disruption playbooks.

    Uses Google Cloud Vertex AI Search when ``AEROOPS_VERTEX_SEARCH_DATASTORE_ID``
    and ``GOOGLE_CLOUD_PROJECT`` are configured; otherwise queries the persistent
    local SQLite ``OperationalKnowledgeStore``.

    Args:
        query: Natural-language search query (e.g., ``"EU261 weather exemption"`` or
            ``"LHR minimum connection time"``). Must be at least 3 characters.
        max_results: Maximum SOP excerpts to return (1 to 10).
        knowledge_store: Optional injected ``OperationalKnowledgeStore`` for tests.

    Returns:
        Dictionary containing ``status="ok"``, ``backend``, and matched ``excerpts``
        with ``section_id``, ``title``, and ``content``, or a guided
        ``ToolErrorResponse`` when the query is invalid.
    """
    cleaned_query = query.strip()
    if len(cleaned_query) < 3:
        return ToolErrorResponse(
            error_code="QUERY_TOO_SHORT",
            message="SOP search query must be at least 3 characters long.",
            recovery_instructions=(
                "Provide a descriptive aviation policy query such as 'EU261 mechanical delay' "
                "or 'LHR minimum connection time' and retry search_airline_ops_manual."
            ),
        ).model_dump()

    bounded_limit = max(1, min(max_results, 10))
    cfg = AeroOpsConfig.from_env()

    with trace_span(
        "tool.search_airline_ops_manual",
        attributes={"aeroops.query_len": len(cleaned_query), "aeroops.max_results": bounded_limit},
    ):
        if cfg.vertex_search_datastore_id and cfg.gcp_project and knowledge_store is None:
            excerpts = _query_vertex_ai_search(
                project_id=cfg.gcp_project,
                datastore_id=cfg.vertex_search_datastore_id,
                query=cleaned_query,
                limit=bounded_limit,
            )
            backend = "vertex_ai_search"
        else:
            store = knowledge_store or OperationalKnowledgeStore(cfg.knowledge_db_path)
            excerpts = store.search_sops(cleaned_query, limit=bounded_limit)
            backend = "persistent_sqlite_store"

        return {
            "status": "ok",
            "backend": backend,
            "query": cleaned_query,
            "excerpts": excerpts,
        }
