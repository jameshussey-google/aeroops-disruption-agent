"""Structured JSON logging with Cloud Logging metadata and automatic PII redaction."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from aeroops.observability.pii_redactor import PIIRedactor


class _StructuredJSONFormatter(logging.Formatter):
    """Formats every log record as single-line Cloud Logging-compatible JSON."""

    def __init__(self, redactor: PIIRedactor) -> None:
        super().__init__()
        self._redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "severity": record.levelname,
            "logger": record.name,
            "message": self._redactor.redact_text(record.getMessage()),
        }
        extra = getattr(record, "structured_fields", None)
        if isinstance(extra, dict):
            payload.update(self._redactor.redact_payload(extra))

        if record.exc_info:
            payload["exception"] = self._redactor.redact_text(
                self.formatException(record.exc_info)
            )
        return json.dumps(payload, default=str, sort_keys=True)


class StructuredLogger:
    """Thin ergonomic wrapper emitting PII-scrubbed structured JSON log events."""

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    def log(self, level: int, event: str, **fields: Any) -> None:
        self._logger.log(level, event, extra={"structured_fields": {"event": event, **fields}})

    def info(self, event: str, **fields: Any) -> None:
        self.log(logging.INFO, event, **fields)

    def warning(self, event: str, **fields: Any) -> None:
        self.log(logging.WARNING, event, **fields)

    def error(self, event: str, **fields: Any) -> None:
        self.log(logging.ERROR, event, **fields)


_DEFAULT_REDACTOR = PIIRedactor()


def configure_structured_logging(
    *,
    level: int = logging.INFO,
    gcp_project: str = "",
    enable_cloud_dlp: bool = False,
    stream: Any = None,
) -> logging.Logger:
    """Configure root ``aeroops`` logger to emit PII-redacted structured JSON logs.

    Attempts to align structlog processors when ``structlog`` is installed while
    guaranteeing deterministic JSON output via standard-library ``logging``.
    """
    global _DEFAULT_REDACTOR
    _DEFAULT_REDACTOR = PIIRedactor(
        gcp_project=gcp_project,
        enable_cloud_dlp=enable_cloud_dlp,
    )

    root_logger = logging.getLogger("aeroops")
    root_logger.setLevel(level)
    root_logger.handlers.clear()
    root_logger.propagate = False

    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(_StructuredJSONFormatter(_DEFAULT_REDACTOR))
    root_logger.addHandler(handler)

    try:
        import structlog

        structlog.configure(
            processors=[
                structlog.processors.TimeStamper(fmt="iso"),
                structlog.processors.add_log_level,
                structlog.processors.JSONRenderer(),
            ],
            logger_factory=structlog.stdlib.LoggerFactory(),
            cache_logger_on_first_use=True,
        )
    except ImportError:
        pass

    return root_logger


def get_logger(name: str = "aeroops") -> StructuredLogger:
    """Return a structured JSON logger under the ``aeroops`` namespace."""
    full_name = name if name.startswith("aeroops") else f"aeroops.{name}"
    base = logging.getLogger("aeroops")
    if not base.handlers:
        configure_structured_logging()
    return StructuredLogger(logging.getLogger(full_name))
