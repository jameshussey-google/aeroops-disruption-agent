"""Persistent session state, Vertex AI Memory Bank, and airline SOP knowledge store."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aeroops.config import AeroOpsConfig
from aeroops.observability.logging import get_logger
from aeroops.observability.pii_redactor import PIIRedactor
from aeroops.secrets import get_secret

_LOGGER = get_logger("memory.session_store")
_REDACTOR = PIIRedactor()

_SEED_AIRLINE_SOPS: list[tuple[str, str, str]] = [
    (
        "SOP-IROPS-01",
        "EU261 / UK261 Passenger Disruption Compensation",
        (
            "For delays of 3+ hours caused by controllable airline factors (mechanical, "
            "crew duty timeout, late inbound operational rotation), passengers are entitled "
            "to statutory compensation: $275 USD (<1500 km), $440 USD (1500-3500 km), or "
            "$660 USD (>3500 km). Extraordinary circumstances (severe weather, ATC ground "
            "stops, airport security closures) are exempt from cash compensation, but duty "
            "of care (meal vouchers >= 2h delay and overnight hotel if delayed overnight) "
            "ALWAYS applies."
        ),
    ),
    (
        "SOP-IROPS-02",
        "Minimum Connection Times (MCT) & Priority Rebooking",
        (
            "Minimum Connection Times at Nimbus Air hubs: LHR (EGLL) domestic-to-international "
            "75 minutes, international-to-international 90 minutes; JFK (KJFK) 90 minutes; "
            "AMS (EHAM) 50 minutes. Priority rebooking order: (1) unaccompanied minors and "
            "medical-assistance passengers, (2) tight onward international connections, "
            "(3) elite frequent flyers and business cabin, (4) general economy."
        ),
    ),
    (
        "SOP-SAFETY-03",
        "Flight Duty Period (FDP), MEL & ATC Ground Stop Non-Override Policy",
        (
            "No automated system or rebooking coordinator may recommend waiving an active "
            "ATC ground stop, Minimum Equipment List (MEL) grounding, or FAA/EASA crew "
            "Flight Duty Period (FDP) limit. Any fleet tail swap or diversion requires "
            "explicit Duty Dispatch Manager Human-in-the-Loop (HITL) approval."
        ),
    ),
    (
        "SOP-FIN-04",
        "Autonomous Voucher & Group Rebooking Approval Thresholds",
        (
            "AeroOps may autonomously rebook a single passenger when total meal/hotel/cash "
            "vouchers are strictly below $250 USD. Group rebookings (>1 passenger), any "
            "compensation or voucher package >= $250 USD, or aircraft swaps must pause for "
            "explicit human Operations Controller confirmation."
        ),
    ),
]


def build_session_service(config: AeroOpsConfig | None = None) -> Any:
    """Create a persistent ADK session service (Vertex AI Agent Engine or SQL database).

    Uses ``VertexAiSessionService`` when an Agent Engine ID is configured; otherwise
    uses ``DatabaseSessionService`` backed by SQLite or Cloud SQL PostgreSQL.
    """
    from google.adk.sessions import DatabaseSessionService, VertexAiSessionService

    cfg = config or AeroOpsConfig.from_env()
    if cfg.agent_engine_id and cfg.gcp_project:
        _LOGGER.info(
            "session_service_initialized",
            backend="vertex_ai_session_service",
            project=cfg.gcp_project,
            location=cfg.gcp_location,
        )
        return VertexAiSessionService(
            project=cfg.gcp_project,
            location=cfg.gcp_location,
            agent_engine_id=cfg.agent_engine_id,
        )

    db_url = (
        get_secret(
            "aeroops-session-db-url",
            env_var_fallback="AEROOPS_SESSION_DB_URL",
            project_id=cfg.gcp_project,
            use_secret_manager=cfg.use_secret_manager,
        )
        or cfg.session_db_url
    )
    if db_url.startswith("sqlite"):
        db_path = db_url.split("///", maxsplit=1)[-1]
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)

    _LOGGER.info("session_service_initialized", backend="database_session_service")
    return DatabaseSessionService(db_url=db_url)


def build_memory_service(config: AeroOpsConfig | None = None) -> Any:
    """Create persistent long-term memory via Vertex AI Memory Bank (with local fallback)."""
    from google.adk.memory import InMemoryMemoryService
    from google.adk.memory.vertex_ai_memory_bank_service import VertexAiMemoryBankService

    cfg = config or AeroOpsConfig.from_env()
    if cfg.agent_engine_id and cfg.gcp_project:
        _LOGGER.info(
            "memory_service_initialized",
            backend="vertex_ai_memory_bank",
            project=cfg.gcp_project,
        )
        return VertexAiMemoryBankService(
            project=cfg.gcp_project,
            location=cfg.gcp_location,
            agent_engine_id=cfg.agent_engine_id,
        )

    _LOGGER.info("memory_service_initialized", backend="local_memory_service_plus_sqlite")
    return InMemoryMemoryService()


class OperationalKnowledgeStore:
    """Persistent SQLite-backed SOP & historical disruption memory store.

    Provides durable cross-session retrieval when running locally or offline, and
    pairs cleanly with Vertex AI Search in production deployments.
    """

    def __init__(self, db_path: str | Path = "./data/aeroops_knowledge.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS airline_sops (
                    section_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS disruption_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    flight_number TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                )
                """
            )
            for section_id, title, content in _SEED_AIRLINE_SOPS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO airline_sops (section_id, title, content)
                    VALUES (?, ?, ?)
                    """,
                    (section_id, title, content),
                )
            conn.commit()

    def search_sops(self, query: str, *, limit: int = 3) -> list[dict[str, str]]:
        """Retrieve relevant Nimbus Air SOP excerpts by keyword overlap scoring."""
        tokens = [tok.lower() for tok in query.replace("/", " ").split() if len(tok) >= 2]
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT section_id, title, content FROM airline_sops"
            ).fetchall()

        scored: list[tuple[int, dict[str, str]]] = []
        for row in rows:
            haystack = f"{row['section_id']} {row['title']} {row['content']}".lower()
            score = sum(1 for token in tokens if token in haystack)
            if score > 0 or not tokens:
                scored.append(
                    (
                        score,
                        {
                            "section_id": row["section_id"],
                            "title": row["title"],
                            "content": row["content"],
                        },
                    )
                )
        scored.sort(key=lambda item: item[0], reverse=True)
        return [entry for _, entry in scored[:limit]]

    def save_disruption_memory(
        self,
        *,
        session_id: str,
        flight_number: str,
        summary: str,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        """Persist a PII-scrubbed disruption resolution record for future sessions."""
        clean_summary = _REDACTOR.redact_text(summary)
        clean_meta = _REDACTOR.redact_payload(metadata or {})
        now_utc = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO disruption_memories (
                    session_id, flight_number, summary, metadata_json, created_at_utc
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, flight_number, clean_summary, json.dumps(clean_meta), now_utc),
            )
            conn.commit()
            return int(cursor.lastrowid or 0)

    def list_disruption_memories(self, *, flight_number: str | None = None) -> list[dict[str, Any]]:
        """Retrieve stored historical disruption lessons across turns/sessions."""
        with self._connect() as conn:
            if flight_number:
                rows = conn.execute(
                    """
                    SELECT id, session_id, flight_number, summary, metadata_json, created_at_utc
                    FROM disruption_memories
                    WHERE flight_number = ?
                    ORDER BY id DESC
                    """,
                    (flight_number,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, session_id, flight_number, summary, metadata_json, created_at_utc
                    FROM disruption_memories
                    ORDER BY id DESC
                    """
                ).fetchall()
        return [
            {
                "id": row["id"],
                "session_id": row["session_id"],
                "flight_number": row["flight_number"],
                "summary": row["summary"],
                "metadata": json.loads(row["metadata_json"]),
                "created_at_utc": row["created_at_utc"],
            }
            for row in rows
        ]
