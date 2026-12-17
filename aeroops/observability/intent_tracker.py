"""Intent vs. Outcome telemetry callbacks for ADK tool executions."""

from __future__ import annotations

import time
from typing import Any

from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext

from aeroops.observability.logging import get_logger
from aeroops.observability.pii_redactor import PIIRedactor
from aeroops.observability.tracing import trace_span

_LOGGER = get_logger("observability.intent_tracker")
_REDACTOR = PIIRedactor()

_INTENT_STATE_KEY = "_aeroops_pending_tool_intent"


def before_tool_intent_callback(
    tool: BaseTool,
    args: dict[str, Any],
    tool_context: ToolContext,
) -> dict[str, Any] | None:
    """Record the agent's explicit intended action BEFORE tool execution.

    Captures tool name, PII-scrubbed arguments, active agent, and start timestamp
    in session state so ``after_tool_outcome_callback`` can compare intended action
    against the actual outcome.
    """
    sanitized_args = _REDACTOR.redact_payload(args)
    agent_name = getattr(tool_context, "agent_name", "unknown_agent")
    invocation_id = getattr(tool_context, "invocation_id", "unknown_invocation")

    intent_record = {
        "tool_name": tool.name,
        "agent_name": agent_name,
        "invocation_id": invocation_id,
        "intended_args": sanitized_args,
        "started_at_monotonic": time.monotonic(),
    }
    tool_context.state[_INTENT_STATE_KEY] = intent_record

    with trace_span(
        f"tool.intent.{tool.name}",
        attributes={
            "gen_ai.agent.name": agent_name,
            "gen_ai.tool.name": tool.name,
            "aeroops.phase": "intent",
        },
    ):
        _LOGGER.info(
            "tool_intent",
            agent_name=agent_name,
            invocation_id=invocation_id,
            intended_tool=tool.name,
            intended_args=sanitized_args,
        )
    return None


def after_tool_outcome_callback(
    tool: BaseTool,
    args: dict[str, Any],
    tool_context: ToolContext,
    tool_response: dict[str, Any],
) -> dict[str, Any] | None:
    """Record actual tool outcome AFTER execution and compare against logged intent."""
    intent_record = tool_context.state.pop(_INTENT_STATE_KEY, None) or {}
    started_at = intent_record.get("started_at_monotonic")
    latency_ms = round((time.monotonic() - started_at) * 1000, 2) if started_at else 0.0

    agent_name = getattr(tool_context, "agent_name", "unknown_agent")
    invocation_id = getattr(tool_context, "invocation_id", "unknown_invocation")
    outcome_status = (
        tool_response.get("status", "ok")
        if isinstance(tool_response, dict)
        else "ok"
    )
    intent_matched = (
        intent_record.get("tool_name") == tool.name
        and outcome_status in {"ok", "pending_human_approval", "escalated"}
    )
    sanitized_outcome = _REDACTOR.redact_payload(tool_response)

    with trace_span(
        f"tool.outcome.{tool.name}",
        attributes={
            "gen_ai.agent.name": agent_name,
            "gen_ai.tool.name": tool.name,
            "aeroops.phase": "outcome",
            "aeroops.outcome_status": str(outcome_status),
            "aeroops.intent_matched": intent_matched,
            "aeroops.latency_ms": latency_ms,
        },
    ):
        _LOGGER.info(
            "tool_outcome",
            agent_name=agent_name,
            invocation_id=invocation_id,
            intended_tool=intent_record.get("tool_name", tool.name),
            executed_tool=tool.name,
            outcome_status=outcome_status,
            intent_matched=intent_matched,
            latency_ms=latency_ms,
            error_code=(
                sanitized_outcome.get("error_code")
                if isinstance(sanitized_outcome, dict)
                else None
            ),
        )
    return None
