"""Multi-agent ADK hierarchy and App definition for AeroOps (Nimbus Air Operations).

Orchestration pattern:
- Coordinator (`aeroops_coordinator`, Fast tier) routes requests between:
  1. `flight_ops_pipeline` (`SequentialAgent`):
     - Stage 1: `weather_and_notam_analyst` (Fast tier / Gemini Flash) — METAR & NOTAM extraction
     - Stage 2: `rebooking_strategist` (Reasoning tier / Gemini Pro) — multi-constraint EU261 +
       alternate itinerary synthesis with strict `DisruptionRecoveryPlan` output schema
     - Stage 3: `dispatch_and_rebooking_executor` (Fast tier / Gemini Flash) — HITL-governed
       rebooking/voucher commitment and aircraft tail-swap escalation
  2. `aviation_policy_researcher` (Fast tier / Gemini Flash) — SOP & regulatory lookup

App-level capabilities:
- `EventsCompactionConfig` + `ContextCacheConfig` to prevent context bloat
- `AeroOpsSafetyPolicyPlugin` enforcing prompt-injection defense, Model Armor, safety self-eval,
  and PII scrubbing
- Tool-level intent-vs-outcome callbacks + non-blocking async memory consolidation callback
"""

from __future__ import annotations

from google.adk.agents import LlmAgent, SequentialAgent
from google.adk.apps import App

from aeroops.config import AeroOpsConfig, ModelTier, select_model_tier_for_task
from aeroops.guardrails.policy_plugin import AeroOpsSafetyPolicyPlugin
from aeroops.memory.async_consolidation import after_agent_async_memory_callback
from aeroops.memory.compaction import (
    build_context_cache_config,
    build_events_compaction_config,
)
from aeroops.observability.intent_tracker import (
    after_tool_outcome_callback,
    before_tool_intent_callback,
)
from aeroops.prompts import (
    COORDINATOR_CONSTITUTION,
    DISPATCH_EXECUTOR_INSTRUCTION,
    POLICY_RESEARCHER_INSTRUCTION,
    REBOOKING_STRATEGIST_INSTRUCTION,
    WEATHER_ANALYST_INSTRUCTION,
)
from aeroops.schemas import DisruptionRecoveryPlan
from aeroops.tools.dispatch_actions import (
    escalate_aircraft_swap_to_dispatch,
    issue_passenger_rebooking_and_voucher,
)
from aeroops.tools.flight_ops import (
    fetch_airport_metar_and_notams,
    lookup_passenger_disruption_entitlements,
    search_alternate_flight_itineraries,
)
from aeroops.tools.policy_search import search_airline_ops_manual


def build_root_agent(config: AeroOpsConfig | None = None) -> LlmAgent:
    """Construct the multi-agent AeroOps hierarchy with strategic Flash/Pro routing."""
    cfg = config or AeroOpsConfig.from_env()

    weather_tier = select_model_tier_for_task("metar_parse")
    strategy_tier = select_model_tier_for_task(
        "recovery_planning",
        has_regulatory_constraints=True,
    )
    execution_tier = select_model_tier_for_task("dispatch_execution")
    policy_tier = select_model_tier_for_task("policy_lookup")

    weather_and_notam_analyst = LlmAgent(
        name="weather_and_notam_analyst",
        model=cfg.resolve_model(weather_tier),
        description=(
            "Extracts live METAR/TAF conditions, flight categories, ground stops, and "
            "runway NOTAMs for disrupted airport ICAO stations."
        ),
        instruction=WEATHER_ANALYST_INSTRUCTION,
        tools=[fetch_airport_metar_and_notams],
        output_key="weather_assessment",
        before_tool_callback=before_tool_intent_callback,
        after_tool_callback=after_tool_outcome_callback,
    )

    rebooking_strategist = LlmAgent(
        name="rebooking_strategist",
        model=cfg.resolve_model(strategy_tier),
        description=(
            "Performs deep multi-constraint disruption recovery planning across alternate "
            "flight inventory, EU261/UK261 entitlements, and Nimbus Air SOPs."
        ),
        instruction=REBOOKING_STRATEGIST_INSTRUCTION,
        tools=[
            search_alternate_flight_itineraries,
            lookup_passenger_disruption_entitlements,
            search_airline_ops_manual,
        ],
        output_schema=DisruptionRecoveryPlan,
        output_key="recovery_plan",
        before_tool_callback=before_tool_intent_callback,
        after_tool_callback=after_tool_outcome_callback,
    )

    dispatch_and_rebooking_executor = LlmAgent(
        name="dispatch_and_rebooking_executor",
        model=cfg.resolve_model(execution_tier),
        description=(
            "Executes HITL-governed passenger rebookings, voucher awards, and aircraft "
            "tail-swap escalations once recovery plans are approved."
        ),
        instruction=DISPATCH_EXECUTOR_INSTRUCTION,
        tools=[
            issue_passenger_rebooking_and_voucher,
            escalate_aircraft_swap_to_dispatch,
        ],
        output_key="execution_result",
        before_tool_callback=before_tool_intent_callback,
        after_tool_callback=after_tool_outcome_callback,
        after_agent_callback=after_agent_async_memory_callback,
    )

    flight_ops_pipeline = SequentialAgent(
        name="flight_ops_pipeline",
        description=(
            "Deterministic 3-stage irregular operations recovery pipeline: "
            "(1) weather/NOTAM triage -> (2) deep Pro recovery planning -> "
            "(3) HITL-gated dispatch and rebooking execution."
        ),
        sub_agents=[
            weather_and_notam_analyst,
            rebooking_strategist,
            dispatch_and_rebooking_executor,
        ],
    )

    aviation_policy_researcher = LlmAgent(
        name="aviation_policy_researcher",
        model=cfg.resolve_model(policy_tier),
        description=(
            "Answers Nimbus Air irregular operations SOP, EU261/UK261 eligibility, "
            "Minimum Connection Time (MCT), and safety compliance questions."
        ),
        instruction=POLICY_RESEARCHER_INSTRUCTION,
        tools=[search_airline_ops_manual],
        output_key="policy_guidance",
        before_tool_callback=before_tool_intent_callback,
        after_tool_callback=after_tool_outcome_callback,
    )

    return LlmAgent(
        name="aeroops_coordinator",
        model=cfg.resolve_model(ModelTier.FAST),
        description=(
            "Root Nimbus Air Flight Disruption & Passenger Recovery Coordinator. "
            "Delegates policy inquiries to aviation_policy_researcher and active "
            "disruptions to the sequential flight_ops_pipeline."
        ),
        instruction=COORDINATOR_CONSTITUTION,
        sub_agents=[flight_ops_pipeline, aviation_policy_researcher],
        before_tool_callback=before_tool_intent_callback,
        after_tool_callback=after_tool_outcome_callback,
        after_agent_callback=after_agent_async_memory_callback,
    )


def build_app(config: AeroOpsConfig | None = None) -> App:
    """Build the full ADK App with compaction, context caching, and safety policy plugin."""
    cfg = config or AeroOpsConfig.from_env()
    coordinator = build_root_agent(cfg)
    safety_plugin = AeroOpsSafetyPolicyPlugin(
        model_armor_template=cfg.model_armor_template,
        gcp_location=cfg.gcp_location,
    )
    return App(
        name=cfg.app_name,
        root_agent=coordinator,
        events_compaction_config=build_events_compaction_config(cfg),
        context_cache_config=build_context_cache_config(cfg),
        plugins=[safety_plugin],
    )


# Standard ADK discovery exports (`adk web`, `adk run`, `adk api_server`)
root_agent = build_root_agent()
app = build_app()
