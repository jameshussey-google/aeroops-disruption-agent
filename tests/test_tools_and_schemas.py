"""Tests for tool design, strict Pydantic schemas, guided error recovery, and model routing."""

from __future__ import annotations

import inspect
import tempfile
import unittest
from pathlib import Path

from aeroops.agent import build_app, build_root_agent
from aeroops.config import AeroOpsConfig, ModelTier, select_model_tier_for_task
from aeroops.memory.session_store import OperationalKnowledgeStore
from aeroops.tools import (
    escalate_aircraft_swap_to_dispatch,
    fetch_airport_metar_and_notams,
    issue_passenger_rebooking_and_voucher,
    lookup_passenger_disruption_entitlements,
    search_airline_ops_manual,
    search_alternate_flight_itineraries,
)


class TestToolsSchemasAndRouting(unittest.TestCase):
    """Verify Rubric Sections 1 (Tool Design) & 3 (Orchestration + Model Routing)."""

    def test_all_tools_have_comprehensive_docstrings(self) -> None:
        tools = [
            fetch_airport_metar_and_notams,
            search_alternate_flight_itineraries,
            lookup_passenger_disruption_entitlements,
            issue_passenger_rebooking_and_voucher,
            escalate_aircraft_swap_to_dispatch,
            search_airline_ops_manual,
        ]
        for tool in tools:
            doc = inspect.getdoc(tool) or ""
            self.assertIn("Args:", doc, f"{tool.__name__} missing Args section in docstring")
            self.assertIn("Returns:", doc, f"{tool.__name__} missing Returns section in docstring")

    def test_fetch_airport_metar_valid_icao(self) -> None:
        resp = fetch_airport_metar_and_notams("egll", include_notams=True)
        self.assertEqual(resp["status"], "ok")
        self.assertEqual(resp["icao_code"], "EGLL")
        self.assertEqual(resp["flight_category"], "IFR")
        self.assertTrue(resp["ground_stop_active"])
        self.assertGreaterEqual(len(resp["active_notams"]), 1)

    def test_fetch_airport_metar_guided_error_on_iata_code(self) -> None:
        resp = fetch_airport_metar_and_notams("LHR")
        self.assertEqual(resp["status"], "error")
        self.assertEqual(resp["error_code"], "INVALID_ICAO_CODE")
        self.assertIn("EGLL", resp["recovery_instructions"])
        self.assertTrue(resp["retryable"])

    def test_search_alternate_flights_ranks_by_on_time_probability(self) -> None:
        resp = search_alternate_flight_itineraries(
            "LHR",
            "JFK",
            passenger_count=2,
            cabin_class="economy",
        )
        self.assertEqual(resp["status"], "ok")
        self.assertEqual(resp["options"][0]["flight_number"], "NB408")
        self.assertGreaterEqual(
            resp["options"][0]["on_time_probability"],
            resp["options"][-1]["on_time_probability"],
        )

    def test_search_alternate_flights_guided_error_when_no_seats(self) -> None:
        resp = search_alternate_flight_itineraries(
            "LHR",
            "JFK",
            passenger_count=200,
            cabin_class="business",
        )
        self.assertEqual(resp["status"], "error")
        self.assertEqual(resp["error_code"], "NO_MATCHING_INVENTORY")
        self.assertIn("escalate_aircraft_swap_to_dispatch", resp["recovery_instructions"])

    def test_entitlements_weather_exemption_vs_mechanical(self) -> None:
        weather = lookup_passenger_disruption_entitlements("NB402", 240, 5540, "weather")
        self.assertEqual(weather["status"], "ok")
        self.assertTrue(weather["extraordinary_circumstance"])
        self.assertEqual(weather["cash_compensation_usd_per_passenger"], 0.0)
        self.assertEqual(weather["meal_voucher_usd_per_passenger"], 25.0)

        mech = lookup_passenger_disruption_entitlements("NB402", 240, 5540, "mechanical")
        self.assertEqual(mech["status"], "ok")
        self.assertFalse(mech["extraordinary_circumstance"])
        self.assertEqual(mech["cash_compensation_usd_per_passenger"], 660.0)

    def test_rebooking_rejects_same_original_and_target_flight(self) -> None:
        resp = issue_passenger_rebooking_and_voucher(
            booking_reference="NMB84K",
            original_flight_number="NB402",
            target_flight_number="NB402",
            passenger_count=1,
            total_voucher_usd=25.0,
            justification="Attempting invalid no-op rebooking onto same flight.",
        )
        self.assertEqual(resp["status"], "error")
        self.assertEqual(resp["error_code"], "INVALID_REBOOKING_REQUEST")
        self.assertIn("differs from original_flight_number", resp["recovery_instructions"])

    def test_search_airline_ops_manual_persistent_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = OperationalKnowledgeStore(Path(tmpdir) / "sops.db")
            resp = search_airline_ops_manual("EU261 weather exemption", knowledge_store=store)
            self.assertEqual(resp["status"], "ok")
            self.assertEqual(resp["backend"], "persistent_sqlite_store")
            section_ids = [item["section_id"] for item in resp["excerpts"]]
            self.assertIn("SOP-IROPS-01", section_ids)

    def test_strategic_model_routing_flash_vs_pro(self) -> None:
        self.assertEqual(select_model_tier_for_task("metar_parse"), ModelTier.FAST)
        self.assertEqual(select_model_tier_for_task("policy_lookup"), ModelTier.FAST)
        self.assertEqual(select_model_tier_for_task("recovery_planning"), ModelTier.REASONING)
        self.assertEqual(
            select_model_tier_for_task("dispatch_execution", affected_passengers=12),
            ModelTier.REASONING,
        )

    def test_multi_agent_hierarchy_and_app_wiring(self) -> None:
        cfg = AeroOpsConfig(fast_model="gemini-2.5-flash", reasoning_model="gemini-2.5-pro")
        coordinator = build_root_agent(cfg)
        self.assertEqual(coordinator.name, "aeroops_coordinator")
        self.assertEqual(coordinator.model, "gemini-2.5-flash")

        pipeline = coordinator.sub_agents[0]
        self.assertEqual(pipeline.name, "flight_ops_pipeline")
        sub_models = {agent.name: agent.model for agent in pipeline.sub_agents}
        self.assertEqual(sub_models["weather_and_notam_analyst"], "gemini-2.5-flash")
        self.assertEqual(sub_models["rebooking_strategist"], "gemini-2.5-pro")
        self.assertEqual(sub_models["dispatch_and_rebooking_executor"], "gemini-2.5-flash")

        adk_app = build_app(cfg)
        self.assertIsNotNone(adk_app.events_compaction_config)
        self.assertIsNotNone(adk_app.context_cache_config)
        self.assertEqual(len(adk_app.plugins), 1)
        self.assertEqual(adk_app.plugins[0].name, "aeroops_safety_policy")


if __name__ == "__main__":
    unittest.main()
