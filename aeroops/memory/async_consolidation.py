"""Non-blocking asynchronous memory consolidation for post-turn learning."""

from __future__ import annotations

import asyncio
from typing import Any

from google.adk.agents.callback_context import CallbackContext

from aeroops.config import AeroOpsConfig
from aeroops.memory.session_store import OperationalKnowledgeStore
from aeroops.observability.logging import get_logger
from aeroops.observability.pii_redactor import PIIRedactor
from aeroops.observability.tracing import trace_span

_LOGGER = get_logger("memory.async_consolidation")
_REDACTOR = PIIRedactor()

# Track background tasks to prevent premature garbage collection and support graceful shutdown
_ACTIVE_MEMORY_TASKS: set[asyncio.Task[Any]] = set()


async def consolidate_disruption_memory(
    *,
    session_id: str,
    flight_number: str,
    summary: str,
    metadata: dict[str, Any] | None = None,
    knowledge_store: OperationalKnowledgeStore | None = None,
    memory_service: Any = None,
    session: Any = None,
) -> int:
    """Scrub PII and persist a disruption summary asynchronously off the user critical path.

    Writes to Vertex AI Memory Bank when ``memory_service`` and ``session`` are provided,
    and durably stores the redacted operational summary in ``OperationalKnowledgeStore``.
    """
    with trace_span(
        "memory.async_consolidation",
        attributes={
            "aeroops.session_id": session_id,
            "aeroops.flight_number": flight_number,
        },
    ):
        clean_summary = _REDACTOR.redact_text(summary)
        clean_meta = _REDACTOR.redact_payload(metadata or {})

        if memory_service is not None and session is not None:
            add_fn = getattr(memory_service, "add_session_to_memory", None)
            if add_fn is not None:
                await add_fn(session)

        store = knowledge_store or OperationalKnowledgeStore(
            AeroOpsConfig.from_env().knowledge_db_path
        )
        record_id = await asyncio.to_thread(
            store.save_disruption_memory,
            session_id=session_id,
            flight_number=flight_number,
            summary=clean_summary,
            metadata=clean_meta,
        )
        _LOGGER.info(
            "async_memory_consolidated",
            session_id=session_id,
            flight_number=flight_number,
            record_id=record_id,
        )
        return record_id


def schedule_async_memory_consolidation(
    *,
    session_id: str,
    flight_number: str,
    summary: str,
    metadata: dict[str, Any] | None = None,
    knowledge_store: OperationalKnowledgeStore | None = None,
    memory_service: Any = None,
    session: Any = None,
) -> asyncio.Task[int]:
    """Schedule memory consolidation as a background ``asyncio.Task`` so UI turns never block."""
    task: asyncio.Task[int] = asyncio.create_task(
        consolidate_disruption_memory(
            session_id=session_id,
            flight_number=flight_number,
            summary=summary,
            metadata=metadata,
            knowledge_store=knowledge_store,
            memory_service=memory_service,
            session=session,
        ),
        name=f"aeroops-memory-{session_id}",
    )
    _ACTIVE_MEMORY_TASKS.add(task)
    task.add_done_callback(_ACTIVE_MEMORY_TASKS.discard)
    return task


async def after_agent_async_memory_callback(callback_context: CallbackContext) -> None:
    """ADK ``after_agent_callback`` triggering non-blocking background memory consolidation."""
    state = getattr(callback_context, "state", {}) or {}
    flight_number = str(state.get("active_flight_number", "UNSPECIFIED"))
    summary = str(state.get("latest_recovery_summary", "")).strip()
    if not summary:
        return None

    invocation_context = getattr(callback_context, "_invocation_context", None)
    session = getattr(invocation_context, "session", None)
    session_id = getattr(session, "id", "local-session")
    memory_service = getattr(invocation_context, "memory_service", None)

    schedule_async_memory_consolidation(
        session_id=str(session_id),
        flight_number=flight_number,
        summary=summary,
        metadata={"agent_name": getattr(callback_context, "agent_name", "aeroops")},
        memory_service=memory_service,
        session=session,
    )
    return None
