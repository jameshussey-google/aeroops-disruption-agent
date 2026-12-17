"""OpenTelemetry distributed tracing with Google Cloud Trace export."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)

from aeroops.observability.pii_redactor import PIIRedactor


@dataclass
class RecordedSpan:
    """Lightweight span snapshot useful for local assertions and diagnostics."""

    name: str
    attributes: dict[str, Any] = field(default_factory=dict)


_TRACER_NAME = "aeroops.disruption.agent"
_REDACTOR = PIIRedactor()
_ACTIVE_PROVIDER: TracerProvider | None = None


def configure_tracing(
    *,
    service_name: str = "aeroops-disruption-agent",
    gcp_project: str = "",
    enable_cloud_trace: bool = False,
    custom_exporter: SpanExporter | None = None,
) -> TracerProvider:
    """Initialize OpenTelemetry TracerProvider with Cloud Trace or local exporter.

    Args:
        service_name: Service name attached to the OTel Resource.
        gcp_project: GCP project ID used by ``CloudTraceSpanExporter``.
        enable_cloud_trace: Export spans to Google Cloud Trace when ``True``.
        custom_exporter: Optional custom exporter (e.g., ``InMemorySpanExporter`` in tests).

    Returns:
        Configured OpenTelemetry ``TracerProvider``.
    """
    resource = Resource.create(
        {
            "service.name": service_name,
            "service.namespace": "nimbus-air-ops",
            "telemetry.framework": "google-adk",
        }
    )
    provider = TracerProvider(resource=resource)

    if custom_exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(custom_exporter))
    elif enable_cloud_trace and gcp_project:
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

        provider.add_span_processor(
            BatchSpanProcessor(CloudTraceSpanExporter(project_id=gcp_project))
        )
    else:
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    global _ACTIVE_PROVIDER
    _ACTIVE_PROVIDER = provider
    if custom_exporter is None:
        trace.set_tracer_provider(provider)
    return provider


@contextmanager
def trace_span(
    span_name: str,
    *,
    attributes: dict[str, Any] | None = None,
) -> Iterator[Any]:
    """Open a PII-scrubbed OpenTelemetry span linking query, agent, and tool calls."""
    tracer = (
        _ACTIVE_PROVIDER.get_tracer(_TRACER_NAME)
        if _ACTIVE_PROVIDER is not None
        else trace.get_tracer(_TRACER_NAME)
    )
    with tracer.start_as_current_span(span_name) as span:
        if attributes:
            for key, value in attributes.items():
                clean_value = _REDACTOR.redact_payload(value)
                attr_val = (
                    clean_value
                    if isinstance(clean_value, bool | int | float | str)
                    else str(clean_value)
                )
                span.set_attribute(key, attr_val)
        yield span
