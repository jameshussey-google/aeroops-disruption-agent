"""Active PII redaction pipeline using Google Cloud DLP with deterministic local fallback."""

from __future__ import annotations

import re
from typing import Any

# Deterministic patterns covering common aviation passenger & payment PII
_PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "[REDACTED_EMAIL]",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
    ),
    (
        "[REDACTED_CREDIT_CARD]",
        re.compile(r"\b(?:\d[ -]*?){13,16}\b"),
    ),
    (
        "[REDACTED_SSN]",
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    ),
    (
        "[REDACTED_PASSPORT]",
        re.compile(
            r"(?i)\b(?:passport(?:\s*(?:no|num|number|#))?[:\s#-]*)[A-Z0-9]{6,10}\b"
        ),
    ),
    (
        "[REDACTED_PHONE]",
        re.compile(r"(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?)\d{3}[\s.-]?\d{4}\b"),
    ),
]

_SENSITIVE_FIELD_NAMES = frozenset(
    {
        "passport_number",
        "passenger_email",
        "email",
        "phone",
        "phone_number",
        "credit_card",
        "ssn",
        "date_of_birth",
        "api_key",
        "authorization",
    }
)


class PIIRedactor:
    """Scrubs sensitive passenger PII before data reaches logs, traces, or persistent memory."""

    def __init__(self, *, gcp_project: str = "", enable_cloud_dlp: bool = False) -> None:
        self.gcp_project = gcp_project
        self.enable_cloud_dlp = enable_cloud_dlp and bool(gcp_project)
        self._dlp_client: Any = None

    def _get_dlp_client(self) -> Any:
        """Lazily initialize Google Cloud Sensitive Data Protection (DLP) client."""
        if self._dlp_client is None:
            from google.cloud import dlp_v2

            self._dlp_client = dlp_v2.DlpServiceClient()
        return self._dlp_client

    def redact_text(self, text: str) -> str:
        """Redact PII from free-form text using Cloud DLP (when enabled) and regex rules."""
        if not text:
            return text

        sanitized = text
        if self.enable_cloud_dlp:
            sanitized = self._redact_with_cloud_dlp(sanitized)

        for replacement, pattern in _PII_PATTERNS:
            sanitized = pattern.sub(replacement, sanitized)
        return sanitized

    def _redact_with_cloud_dlp(self, text: str) -> str:
        """Invoke Google Cloud DLP ``deidentify_content`` to mask passenger PII."""
        client = self._get_dlp_client()
        parent = f"projects/{self.gcp_project}/locations/global"
        inspect_config = {
            "info_types": [
                {"name": "EMAIL_ADDRESS"},
                {"name": "PHONE_NUMBER"},
                {"name": "CREDIT_CARD_NUMBER"},
                {"name": "PASSPORT"},
                {"name": "US_SOCIAL_SECURITY_NUMBER"},
                {"name": "PERSON_NAME"},
            ]
        }
        deidentify_config = {
            "info_type_transformations": {
                "transformations": [
                    {
                        "primitive_transformation": {
                            "replace_with_info_type_config": {}
                        }
                    }
                ]
            }
        }
        response = client.deidentify_content(
            request={
                "parent": parent,
                "inspect_config": inspect_config,
                "deidentify_config": deidentify_config,
                "item": {"value": text},
            }
        )
        return str(response.item.value)

    def redact_payload(self, payload: Any) -> Any:
        """Recursively scrub strings and sensitive keys inside nested dicts/lists."""
        if isinstance(payload, str):
            return self.redact_text(payload)
        if isinstance(payload, dict):
            cleaned: dict[Any, Any] = {}
            for key, value in payload.items():
                if str(key).lower() in _SENSITIVE_FIELD_NAMES:
                    cleaned[key] = "[REDACTED_FIELD]"
                else:
                    cleaned[key] = self.redact_payload(value)
            return cleaned
        if isinstance(payload, list):
            return [self.redact_payload(item) for item in payload]
        if isinstance(payload, tuple):
            return tuple(self.redact_payload(item) for item in payload)
        return payload
