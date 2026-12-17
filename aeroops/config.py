"""Configuration and strategic model routing policy for AeroOps."""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import StrEnum


class ModelTier(StrEnum):
    """Logical model tiers for strategic cost/latency vs. reasoning routing."""

    FAST = "fast"
    REASONING = "reasoning"


@dataclass(frozen=True)
class AeroOpsConfig:
    """Runtime settings loaded from environment variables and Secret Manager."""

    app_name: str = "aeroops_disruption_agent"
    gcp_project: str = ""
    gcp_location: str = "us-central1"
    use_vertex_ai: bool = True
    use_secret_manager: bool = False

    # Strategic model routing: Flash for fast triage/extraction, Pro for complex recovery planning
    fast_model: str = "gemini-2.5-flash"
    reasoning_model: str = "gemini-2.5-pro"

    # Persistence & Memory
    session_db_url: str = "sqlite+aiosqlite:///./data/aeroops_sessions.db"
    knowledge_db_path: str = "./data/aeroops_knowledge.db"
    agent_engine_id: str = ""
    vertex_search_datastore_id: str = ""

    # Context Compaction & Caching
    compaction_interval: int = 5
    compaction_overlap_size: int = 1
    max_history_tokens: int = 12000
    context_cache_ttl_seconds: int = 1800

    # Observability & Safety
    enable_cloud_trace: bool = False
    enable_cloud_dlp: bool = False
    model_armor_template: str = ""

    # Human-in-the-Loop (HITL) approval thresholds
    hitl_compensation_threshold_usd: float = 250.0
    hitl_passenger_group_threshold: int = 1

    @classmethod
    def from_env(cls) -> AeroOpsConfig:
        """Build configuration from environment variables with safe defaults."""
        return cls(
            gcp_project=os.getenv("GOOGLE_CLOUD_PROJECT", ""),
            gcp_location=os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1"),
            use_vertex_ai=os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "TRUE").upper() == "TRUE",
            use_secret_manager=os.getenv("AEROOPS_USE_SECRET_MANAGER", "false").lower() == "true",
            fast_model=os.getenv("AEROOPS_FAST_MODEL", "gemini-2.5-flash"),
            reasoning_model=os.getenv("AEROOPS_REASONING_MODEL", "gemini-2.5-pro"),
            session_db_url=os.getenv(
                "AEROOPS_SESSION_DB_URL",
                "sqlite+aiosqlite:///./data/aeroops_sessions.db",
            ),
            knowledge_db_path=os.getenv(
                "AEROOPS_KNOWLEDGE_DB_PATH",
                "./data/aeroops_knowledge.db",
            ),
            agent_engine_id=os.getenv("AEROOPS_AGENT_ENGINE_ID", ""),
            vertex_search_datastore_id=os.getenv("AEROOPS_VERTEX_SEARCH_DATASTORE_ID", ""),
            enable_cloud_trace=os.getenv("AEROOPS_ENABLE_CLOUD_TRACE", "false").lower() == "true",
            enable_cloud_dlp=os.getenv("AEROOPS_ENABLE_CLOUD_DLP", "false").lower() == "true",
            model_armor_template=os.getenv("AEROOPS_MODEL_ARMOR_TEMPLATE", ""),
            hitl_compensation_threshold_usd=float(
                os.getenv("AEROOPS_HITL_COMPENSATION_THRESHOLD_USD", "250.0")
            ),
            hitl_passenger_group_threshold=int(
                os.getenv("AEROOPS_HITL_PASSENGER_GROUP_THRESHOLD", "1")
            ),
        )

    def resolve_model(self, tier: ModelTier) -> str:
        """Return the concrete Gemini model ID for a requested routing tier."""
        if tier == ModelTier.REASONING:
            return self.reasoning_model
        return self.fast_model


def select_model_tier_for_task(
    task_type: str,
    affected_passengers: int = 1,
    has_regulatory_constraints: bool = False,
) -> ModelTier:
    """Deterministically route tasks between fast Flash and deep-reasoning Pro models.

    Args:
        task_type: High-level task category (e.g., ``metar_parse``, ``policy_lookup``,
            ``recovery_planning``, ``multi_leg_rebooking``, ``dispatch_execution``).
        affected_passengers: Number of impacted passengers in the disruption.
        has_regulatory_constraints: Whether EU261, crew FDP limits, or MEL rules apply.

    Returns:
        ``ModelTier.REASONING`` for multi-constraint recovery planning or regulated
        disruptions; ``ModelTier.FAST`` for lightweight triage, parsing, and execution.
    """
    complex_tasks = {"recovery_planning", "multi_leg_rebooking", "fleet_swap_analysis"}
    if (
        task_type in complex_tasks
        or affected_passengers > 5
        or has_regulatory_constraints
    ):
        return ModelTier.REASONING
    return ModelTier.FAST
