"""Observability stack: JSON logging, OpenTelemetry tracing, PII redaction, and intent tracking."""

from aeroops.observability.intent_tracker import (
    after_tool_outcome_callback,
    before_tool_intent_callback,
)
from aeroops.observability.logging import configure_structured_logging, get_logger
from aeroops.observability.pii_redactor import PIIRedactor
from aeroops.observability.tracing import configure_tracing, trace_span

__all__ = [
    "PIIRedactor",
    "after_tool_outcome_callback",
    "before_tool_intent_callback",
    "configure_structured_logging",
    "configure_tracing",
    "get_logger",
    "trace_span",
]
