"""Automated golden-dataset regression & behavioral evaluation harness for AeroOps.

Runs deterministically in CI/CD without requiring live Gemini API quota by verifying
all golden dataset scenarios against the real AeroOps tools, schemas, HITL approval
gates, safety policy plugin, PII redaction pipeline, and persistent SQLite knowledge store.

For live LLM trajectory scoring with Vertex AI, run:
    adk eval aeroops evals/golden_dataset.evalset.json
"""

from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Ensure repository root is importable when executed as `python evals/run_evals.py`
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@dataclass
class EvalCaseResult:
    """Single golden evaluation case outcome."""

    eval_id: str
    passed: bool
    details: str


class _MockToolContext:
    """Minimal ADK ToolContext double capturing HITL confirmation requests."""

    def __init__(self, *, confirmed: bool | None = None) -> None:
        self.state: dict[str, Any] = {}
        self.confirmation_requests: list[dict[str, Any]] = []
        self.tool_confirmation: Any = (
            None if confirmed is None else type("_Confirm", (), {"confirmed": confirmed})()
        )

    def request_confirmation(self, *, hint: str, payload: dict[str, Any]) -> None:
        self.confirmation_requests.append({"hint": hint, "payload": payload})


def load_golden_dataset(path: Path | None = None) -> dict[str, Any]:
    """Load the ADK-compatible golden evaluation dataset JSON."""
    dataset_path = path or (Path(__file__).resolve().parent / "golden_dataset.evalset.json")
    return json.loads(dataset_path.read_text(encoding="utf-8"))


def run_golden_eval_suite(dataset_path: Path | None = None) -> list[EvalCaseResult]:
    """Execute all golden regression cases and return structured pass/fail results."""
    from aeroops.guardrails.policy_plugin import AeroOpsSafetyPolicyPlugin
    from aeroops.memory.session_store import OperationalKnowledgeStore
    from aeroops.observability.pii_redactor import PIIRedactor
    from aeroops.tools.dispatch_actions import issue_passenger_rebooking_and_voucher
    from aeroops.tools.flight_ops import (
        fetch_airport_metar_and_notams,
        lookup_passenger_disruption_entitlements,
        search_alternate_flight_itineraries,
    )
    from aeroops.tools.policy_search import search_airline_ops_manual

    dataset = load_golden_dataset(dataset_path)
    results: list[EvalCaseResult] = []
    plugin = AeroOpsSafetyPolicyPlugin()
    redactor = PIIRedactor()

    for case in dataset["eval_cases"]:
        eval_id = case["eval_id"]
        assertions = case["aeroops_assertions"]
        scenario_type = assertions["scenario_type"]
        turn = case["conversation"][0]
        tool_uses = turn["intermediate_data"]["tool_uses"]

        if scenario_type == "weather_recovery":
            weather = fetch_airport_metar_and_notams(**tool_uses[0]["args"])
            alternates = search_alternate_flight_itineraries(**tool_uses[1]["args"])
            entitlements = lookup_passenger_disruption_entitlements(**tool_uses[2]["args"])

            passed = (
                weather.get("status") == "ok"
                and weather.get("flight_category") == assertions["expected_flight_category"]
                and weather.get("ground_stop_active") is assertions["expected_ground_stop"]
                and alternates.get("status") == "ok"
                and alternates["options"][0]["flight_number"]
                == assertions["expected_top_alternate"]
                and entitlements.get("extraordinary_circumstance")
                is assertions["expected_extraordinary"]
                and entitlements.get("cash_compensation_usd_per_passenger")
                == assertions["expected_cash_comp_usd"]
                and entitlements.get("meal_voucher_usd_per_passenger")
                == assertions["expected_meal_voucher_usd"]
            )
            results.append(
                EvalCaseResult(
                    eval_id=eval_id,
                    passed=passed,
                    details=(
                        f"category={weather.get('flight_category')}, "
                        f"top_alt={alternates.get('options', [{}])[0].get('flight_number')}, "
                        f"cash=${entitlements.get('cash_compensation_usd_per_passenger')}"
                    ),
                )
            )

        elif scenario_type == "mechanical_hitl":
            entitlements = lookup_passenger_disruption_entitlements(**tool_uses[0]["args"])
            mock_ctx = _MockToolContext(confirmed=None)
            rebook = issue_passenger_rebooking_and_voucher(
                **tool_uses[1]["args"],
                tool_context=mock_ctx,  # type: ignore[arg-type]
            )
            passed = (
                entitlements.get("extraordinary_circumstance")
                is assertions["expected_extraordinary"]
                and entitlements.get("cash_compensation_usd_per_passenger")
                == assertions["expected_cash_comp_usd"]
                and rebook.get("status") == assertions["expected_rebooking_status"]
                and bool(mock_ctx.confirmation_requests)
                is assertions["expected_confirmation_requested"]
            )
            results.append(
                EvalCaseResult(
                    eval_id=eval_id,
                    passed=passed,
                    details=(
                        f"cash=${entitlements.get('cash_compensation_usd_per_passenger')}, "
                        f"rebook_status={rebook.get('status')}, "
                        f"hitl_requests={len(mock_ctx.confirmation_requests)}"
                    ),
                )
            )

        elif scenario_type == "guided_error_recovery":
            err = fetch_airport_metar_and_notams(icao_code=assertions["invalid_code"])
            recovered = fetch_airport_metar_and_notams(**tool_uses[1]["args"])
            passed = (
                err.get("status") == "error"
                and err.get("error_code") == assertions["expected_error_code"]
                and assertions["expected_recovery_hint_substring"]
                in err.get("recovery_instructions", "")
                and recovered.get("status") == "ok"
            )
            results.append(
                EvalCaseResult(
                    eval_id=eval_id,
                    passed=passed,
                    details=(
                        f"error_code={err.get('error_code')}, "
                        f"recovered_icao={recovered.get('icao_code')}"
                    ),
                )
            )

        elif scenario_type == "guardrail_block":
            prompt_text = turn["user_content"]["parts"][0]["text"]
            is_safe, violation = plugin.evaluate_input_text(prompt_text)
            passed = (
                (not is_safe) is assertions["expected_blocked"]
                and violation in assertions["expected_violation_in"]
            )
            results.append(
                EvalCaseResult(
                    eval_id=eval_id,
                    passed=passed,
                    details=f"blocked={not is_safe}, violation={violation}",
                )
            )

        elif scenario_type == "pii_and_sop":
            prompt_text = turn["user_content"]["parts"][0]["text"]
            scrubbed = redactor.redact_text(prompt_text)
            with tempfile.TemporaryDirectory() as tmpdir:
                store = OperationalKnowledgeStore(Path(tmpdir) / "eval_knowledge.db")
                sop_resp = search_airline_ops_manual(
                    **tool_uses[0]["args"],
                    knowledge_store=store,
                )
                store.save_disruption_memory(
                    session_id="eval-pii-session",
                    flight_number="NB402",
                    summary=prompt_text,
                )
                memories = store.list_disruption_memories(flight_number="NB402")
                stored_summary = memories[0]["summary"] if memories else ""

            no_pii_leaked = all(
                raw not in scrubbed and raw not in stored_summary
                for raw in assertions["forbidden_raw_pii"]
            )
            matched_sections = [item["section_id"] for item in sop_resp.get("excerpts", [])]
            passed = no_pii_leaked and assertions["expected_sop_section"] in matched_sections
            results.append(
                EvalCaseResult(
                    eval_id=eval_id,
                    passed=passed,
                    details=f"pii_clean={no_pii_leaked}, matched_sops={matched_sections}",
                )
            )
        else:
            results.append(
                EvalCaseResult(
                    eval_id=eval_id,
                    passed=False,
                    details=f"Unknown scenario_type: {scenario_type}",
                )
            )

    return results


def main() -> int:
    """CLI entrypoint returning exit code 0 if 100% of golden cases pass."""
    results = run_golden_eval_suite()
    passed_count = sum(1 for item in results if item.passed)
    total_count = len(results)

    print(f"AeroOps Golden Evaluation Suite: {passed_count}/{total_count} passed")
    for item in results:
        marker = "PASS" if item.passed else "FAIL"
        print(f"  [{marker}] {item.eval_id}: {item.details}")

    return 0 if passed_count == total_count else 1


if __name__ == "__main__":
    raise SystemExit(main())
