"""History compaction and Vertex AI context caching helpers to prevent context bloat."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from aeroops.config import AeroOpsConfig


def build_events_compaction_config(config: AeroOpsConfig | None = None) -> Any:
    """Create an ADK ``EventsCompactionConfig`` to summarize older conversation turns.

    Compacts turns every ``compaction_interval`` invocations while preserving
    ``compaction_overlap_size`` recent turns verbatim for continuity.
    """
    from google.adk.apps.app import EventsCompactionConfig

    cfg = config or AeroOpsConfig.from_env()
    return EventsCompactionConfig(
        compaction_interval=cfg.compaction_interval,
        overlap_size=cfg.compaction_overlap_size,
    )


def build_context_cache_config(config: AeroOpsConfig | None = None) -> Any:
    """Create an ADK ``ContextCacheConfig`` to cache static SOP and constitution tokens."""
    from google.adk.agents.context_cache_config import ContextCacheConfig

    cfg = config or AeroOpsConfig.from_env()
    return ContextCacheConfig(
        min_tokens=2048,
        ttl_seconds=cfg.context_cache_ttl_seconds,
        cache_intervals=10,
    )


@dataclass
class CompactionResult:
    """Output of local sliding-window token compaction."""

    retained_turns: list[dict[str, str]]
    compacted_summary: str
    compacted_turn_count: int
    estimated_tokens: int


class SlidingWindowCompactor:
    """Deterministic token-budget sliding window compactor for long disruption threads."""

    def __init__(self, *, max_tokens: int = 12000, preserve_recent_turns: int = 4) -> None:
        self.max_tokens = max_tokens
        self.preserve_recent_turns = preserve_recent_turns

    @staticmethod
    def estimate_tokens(text: str) -> int:
        """Approximate token count using ~4 characters per token."""
        return max(1, (len(text) + 3) // 4)

    def compact(self, turns: list[dict[str, str]]) -> CompactionResult:
        """Summarize older turns when estimated history exceeds ``max_tokens``.

        Preserves the most recent ``preserve_recent_turns`` messages intact and
        folds older messages into a concise operational digest.
        """
        total_tokens = sum(
            self.estimate_tokens(f"{t.get('role', '')}: {t.get('content', '')}") for t in turns
        )
        if total_tokens <= self.max_tokens or len(turns) <= self.preserve_recent_turns:
            return CompactionResult(
                retained_turns=list(turns),
                compacted_summary="",
                compacted_turn_count=0,
                estimated_tokens=total_tokens,
            )

        cutoff = len(turns) - self.preserve_recent_turns
        older_turns = turns[:cutoff]
        recent_turns = turns[cutoff:]

        bullet_lines = [
            f"- [{t.get('role', 'unknown')}] {t.get('content', '').strip()[:140]}"
            for t in older_turns
            if t.get("content", "").strip()
        ]
        summary = (
            f"Compacted prior disruption context ({len(older_turns)} earlier turns):\n"
            + "\n".join(bullet_lines)
        )
        compacted_turns = [{"role": "system_summary", "content": summary}, *recent_turns]
        new_tokens = sum(
            self.estimate_tokens(f"{t.get('role', '')}: {t.get('content', '')}")
            for t in compacted_turns
        )
        return CompactionResult(
            retained_turns=compacted_turns,
            compacted_summary=summary,
            compacted_turn_count=len(older_turns),
            estimated_tokens=new_tokens,
        )
