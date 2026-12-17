"""Tests for JSON logging, PII redaction, tracing, intent tracking, compaction, and async memory."""

from __future__ import annotations

import asyncio
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

from aeroops.memory.async_consolidation import (
    consolidate_disruption_memory,
    schedule_async_memory_consolidation,
)
from aeroops.memory.compaction import SlidingWindowCompactor
from aeroops.memory.session_store import OperationalKnowledgeStore
from aeroops.observability.intent_tracker import (
    after_tool_outcome_callback,
    before_tool_intent_callback,
)
from aeroops.observability.logging import configure_structured_logging, get_logger
from aeroops.observability.pii_redactor import PIIRedactor
from aeroops.observability.tracing import configure_tracing, trace_span
from aeroops.secrets import get_secret


class _MemorySpanExporter(SpanExporter):
    def __init__(self) -> None:
        self.spans: list[Any] = []

    def export(self, spans: Any) -> SpanExportResult:
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS


class TestObservabilityMemoryAndSecrets(unittest.IsolatedAsyncioTestCase):
    """Verify Rubric Sections 2 (Context & Memory), 4 (Observability), and 5 (Secrets)."""

    def test_structured_json_logging_redacts_pii(self) -> None:
        buffer = io.StringIO()
        configure_structured_logging(stream=buffer)
        logger = get_logger("tests.logging")
        logger.info(
            "passenger_contact_received",
            email="alex.rivera@example.com",
            note="Passport #P9876543 phone +1-555-234-5678 card 4111-1111-1111-1111",
        )

        raw_line = buffer.getvalue().strip()
        record = json.loads(raw_line)
        self.assertEqual(record["event"], "passenger_contact_received")
        self.assertEqual(record["email"], "[REDACTED_FIELD]")
        self.assertNotIn("alex.rivera@example.com", raw_line)
        self.assertNotIn("P9876543", raw_line)
        self.assertNotIn("555-234-5678", raw_line)
        self.assertNotIn("4111-1111-1111-1111", raw_line)

    def test_pii_redactor_handles_nested_payloads(self) -> None:
        redactor = PIIRedactor()
        cleaned = redactor.redact_payload(
            {
                "passenger_email": "sam.patel@example.com",
                "details": ["Reach me at sam.patel@example.com or 555-987-6543"],
                "flight": "NB402",
            }
        )
        self.assertEqual(cleaned["passenger_email"], "[REDACTED_FIELD]")
        self.assertEqual(cleaned["flight"], "NB402")
        self.assertNotIn("sam.patel@example.com", cleaned["details"][0])
        self.assertNotIn("555-987-6543", cleaned["details"][0])

    def test_opentelemetry_tracing_emits_scrubbed_spans(self) -> None:
        exporter = _MemorySpanExporter()
        configure_tracing(custom_exporter=exporter)
        with trace_span(
            "aeroops.test_span",
            attributes={"aeroops.flight": "NB402", "aeroops.note": "alex.rivera@example.com"},
        ):
            pass

        self.assertEqual(len(exporter.spans), 1)
        span = exporter.spans[0]
        self.assertEqual(span.name, "aeroops.test_span")
        self.assertEqual(span.attributes["aeroops.flight"], "NB402")
        self.assertNotIn("alex.rivera@example.com", str(span.attributes["aeroops.note"]))

    def test_intent_vs_outcome_tracking_records_structured_audit(self) -> None:
        buffer = io.StringIO()
        configure_structured_logging(stream=buffer)
        exporter = _MemorySpanExporter()
        configure_tracing(custom_exporter=exporter)

        tool = SimpleNamespace(name="fetch_airport_metar_and_notams")
        ctx = SimpleNamespace(
            state={},
            agent_name="weather_and_notam_analyst",
            invocation_id="inv-42",
        )

        before_tool_intent_callback(
            tool=tool,  # type: ignore[arg-type]
            args={"icao_code": "EGLL"},
            tool_context=ctx,  # type: ignore[arg-type]
        )
        after_tool_outcome_callback(
            tool=tool,  # type: ignore[arg-type]
            args={"icao_code": "EGLL"},
            tool_context=ctx,  # type: ignore[arg-type]
            tool_response={"status": "ok", "flight_category": "IFR"},
        )

        # Also test guided error outcome sets intent_matched=False
        before_tool_intent_callback(
            tool=tool,  # type: ignore[arg-type]
            args={"icao_code": "LHR"},
            tool_context=ctx,  # type: ignore[arg-type]
        )
        after_tool_outcome_callback(
            tool=tool,  # type: ignore[arg-type]
            args={"icao_code": "LHR"},
            tool_context=ctx,  # type: ignore[arg-type]
            tool_response={"status": "error", "error_code": "INVALID_ICAO_CODE"},
        )

        lines = [json.loads(line) for line in buffer.getvalue().strip().splitlines()]
        self.assertEqual(len(lines), 4)
        self.assertEqual(lines[0]["event"], "tool_intent")
        self.assertEqual(lines[1]["event"], "tool_outcome")
        self.assertTrue(lines[1]["intent_matched"])
        self.assertEqual(lines[1]["outcome_status"], "ok")
        self.assertIn("latency_ms", lines[1])

        self.assertEqual(lines[3]["event"], "tool_outcome")
        self.assertFalse(lines[3]["intent_matched"])
        self.assertEqual(lines[3]["error_code"], "INVALID_ICAO_CODE")
        self.assertEqual(len(exporter.spans), 4)

    def test_sliding_window_compactor_reduces_history_tokens(self) -> None:
        compactor = SlidingWindowCompactor(max_tokens=80, preserve_recent_turns=2)
        turns = [
            {"role": "user" if i % 2 == 0 else "model", "content": f"Disruption update #{i} " * 15}
            for i in range(8)
        ]
        result = compactor.compact(turns)
        self.assertEqual(result.compacted_turn_count, 6)
        self.assertEqual(len(result.retained_turns), 3)  # 1 summary + 2 recent turns
        self.assertEqual(result.retained_turns[0]["role"], "system_summary")

    async def test_async_memory_consolidation_persists_scrubbed_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = OperationalKnowledgeStore(Path(tmpdir) / "memory.db")
            task = schedule_async_memory_consolidation(
                session_id="sess-async-01",
                flight_number="NB402",
                summary=(
                    "Rebooked alex.rivera@example.com from NB402 to NB408 "
                    "due to EGLL IFR ground stop."
                ),
                knowledge_store=store,
            )
            self.assertIsNotNone(task)
            record_id = await asyncio.wait_for(task, timeout=2.0)  # type: ignore[arg-type]
            self.assertGreater(record_id, 0)

            memories = store.list_disruption_memories(flight_number="NB402")
            self.assertEqual(len(memories), 1)
            self.assertNotIn("alex.rivera@example.com", memories[0]["summary"])
            self.assertIn("[REDACTED_EMAIL]", memories[0]["summary"])

            # Direct await helper also persists cleanly
            second_id = await consolidate_disruption_memory(
                session_id="sess-async-02",
                flight_number="NB402",
                summary="Follow-up crew rotation verified clean.",
                knowledge_store=store,
            )
            self.assertGreater(second_id, record_id)

    def test_secret_retrieval_uses_env_fallback_without_hardcoding(self) -> None:
        get_secret.cache_clear()
        os.environ["AEROOPS_TEST_DUMMY_TOKEN"] = "ephemeral-local-test-token"
        try:
            value = get_secret(
                "aeroops-test-dummy-token",
                env_var_fallback="AEROOPS_TEST_DUMMY_TOKEN",
                use_secret_manager=False,
                required=True,
            )
            self.assertEqual(value, "ephemeral-local-test-token")
        finally:
            os.environ.pop("AEROOPS_TEST_DUMMY_TOKEN", None)
            get_secret.cache_clear()


if __name__ == "__main__":
    unittest.main()
