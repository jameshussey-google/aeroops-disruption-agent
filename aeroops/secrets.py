"""Secure secret retrieval via Google Cloud Secret Manager with local env fallback."""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Protocol


class SecretManagerClientProtocol(Protocol):
    """Minimal protocol for Google Cloud Secret Manager client injection/testing."""

    def access_secret_version(self, request: dict[str, str]) -> object: ...


class SecretRetrievalError(RuntimeError):
    """Raised when a required secret cannot be retrieved from Secret Manager or env."""


def _build_secret_manager_client() -> SecretManagerClientProtocol:
    """Instantiate the Google Cloud Secret Manager client on demand."""
    from google.cloud import secretmanager

    return secretmanager.SecretManagerServiceClient()


@lru_cache(maxsize=32)
def get_secret(
    secret_id: str,
    *,
    env_var_fallback: str | None = None,
    project_id: str | None = None,
    version: str = "latest",
    use_secret_manager: bool | None = None,
    required: bool = False,
) -> str | None:
    """Retrieve a runtime secret securely without hardcoding credentials in source code.

    In production (``AEROOPS_USE_SECRET_MANAGER=true``), fetches the secret payload
    from Google Cloud Secret Manager using Workload Identity / ADC. In local dev,
    falls back to an untracked environment variable.

    Args:
        secret_id: Secret Manager secret name (e.g., ``aeroops-session-db-url``).
        env_var_fallback: Environment variable name used when Secret Manager is disabled.
        project_id: GCP project ID hosting Secret Manager; defaults to ``GOOGLE_CLOUD_PROJECT``.
        version: Secret version identifier (defaults to ``latest``).
        use_secret_manager: Explicit override for ``AEROOPS_USE_SECRET_MANAGER``.
        required: If ``True``, raises ``SecretRetrievalError`` when unavailable.

    Returns:
        The secret string value, or ``None`` if optional and unset.
    """
    should_use_sm = (
        use_secret_manager
        if use_secret_manager is not None
        else os.getenv("AEROOPS_USE_SECRET_MANAGER", "false").lower() == "true"
    )
    resolved_project = project_id or os.getenv("GOOGLE_CLOUD_PROJECT", "")

    if should_use_sm:
        if not resolved_project:
            raise SecretRetrievalError(
                "GOOGLE_CLOUD_PROJECT must be set when AEROOPS_USE_SECRET_MANAGER=true."
            )
        client = _build_secret_manager_client()
        name = f"projects/{resolved_project}/secrets/{secret_id}/versions/{version}"
        try:
            response = client.access_secret_version(request={"name": name})
            return response.payload.data.decode("utf-8").strip()  # type: ignore[attr-defined]
        except Exception as exc:  # pragma: no cover - network/IAM error path
            raise SecretRetrievalError(
                f"Failed to access secret '{secret_id}' in project '{resolved_project}'."
            ) from exc

    value = os.getenv(env_var_fallback) if env_var_fallback else None
    if required and not value:
        raise SecretRetrievalError(
            f"Required secret '{secret_id}' is not configured. Set {env_var_fallback} "
            "locally or enable AEROOPS_USE_SECRET_MANAGER=true with GCP Secret Manager."
        )
    return value
