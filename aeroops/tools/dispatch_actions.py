"""HITL-governed dispatch and passenger rebooking execution tools."""

from __future__ import annotations

from typing import Any

from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from aeroops.guardrails.hitl import request_human_confirmation_if_needed
from aeroops.observability.logging import get_logger
from aeroops.observability.tracing import trace_span
from aeroops.schemas import (
    AircraftSwapRequest,
    RebookingActionRequest,
    ToolErrorResponse,
)

_LOGGER = get_logger("tools.dispatch_actions")


def issue_passenger_rebooking_and_voucher(
    booking_reference: str,
    original_flight_number: str,
    target_flight_number: str,
    passenger_count: int,
    total_voucher_usd: float,
    justification: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Commit a passenger rebooking onto an alternate flight and issue approved vouchers.

    Enforces an explicit Human-in-the-Loop (HITL) approval hook via ADK
    ``tool_context.request_confirmation`` whenever ``total_voucher_usd >= 250.0``
    or ``passenger_count > 1``.

    Args:
        booking_reference: Six-character alphanumeric PNR code (e.g., ``NMB84K``).
        original_flight_number: Disrupted original flight number (e.g., ``NB402``).
        target_flight_number: Confirmed alternate flight number (must differ from original).
        passenger_count: Number of passengers covered by this rebooking (1 to 250).
        total_voucher_usd: Combined meal/hotel/EU261 voucher total in USD.
        justification: Concise operational reason citing weather, delay, or SOP rule
            (minimum 10 characters).
        tool_context: ADK ``ToolContext`` injected automatically for state & HITL hooks.

    Returns:
        Structured dictionary with ``status`` equal to ``"ok"`` (committed),
        ``"pending_human_approval"`` (paused awaiting controller confirmation),
        ``"rejected"`` (controller declined), or ``"error"`` with recovery steps.
    """
    with trace_span(
        "tool.issue_passenger_rebooking_and_voucher",
        attributes={
            "aeroops.original_flight": original_flight_number.strip().upper(),
            "aeroops.target_flight": target_flight_number.strip().upper(),
            "aeroops.passenger_count": passenger_count,
            "aeroops.total_voucher_usd": total_voucher_usd,
        },
    ):
        try:
            req = RebookingActionRequest(
                booking_reference=booking_reference.strip().upper(),
                original_flight_number=original_flight_number.strip().upper(),
                target_flight_number=target_flight_number.strip().upper(),
                passenger_count=passenger_count,
                total_voucher_usd=total_voucher_usd,
                justification=justification.strip(),
            )
        except ValidationError as exc:
            err_msg = exc.errors()[0]["msg"]
            return ToolErrorResponse(
                error_code="INVALID_REBOOKING_REQUEST",
                message=f"Rebooking parameters failed strict schema validation: {err_msg}",
                recovery_instructions=(
                    "Ensure booking_reference is 6 uppercase alphanumeric chars (e.g., 'NMB84K'), "
                    "target_flight_number differs from original_flight_number, total_voucher_usd "
                    "is non-negative, and justification is at least 10 characters."
                ),
            ).model_dump()

        decision = request_human_confirmation_if_needed(
            tool_context=tool_context,
            action_type="passenger_rebooking",
            summary_hint=(
                f"Rebook {req.passenger_count} pax on PNR {req.booking_reference} from "
                f"{req.original_flight_number} to {req.target_flight_number} with "
                f"${req.total_voucher_usd:.2f} total vouchers."
            ),
            payload=req.model_dump(),
            passenger_count=req.passenger_count,
            total_voucher_usd=req.total_voucher_usd,
        )

        if decision.approval_status == "pending_human_approval":
            return {
                "status": "pending_human_approval",
                "action_type": "passenger_rebooking",
                "triggers": list(decision.reasons),
                "proposed_rebooking": req.model_dump(),
                "message": (
                    "Execution paused for Human Operations Controller confirmation. "
                    "Do not retry until approval is granted."
                ),
            }

        if decision.approval_status == "rejected":
            return {
                "status": "rejected",
                "action_type": "passenger_rebooking",
                "message": (
                    "Operations Controller rejected this rebooking/voucher request. "
                    "Ask the controller for revised constraints before proposing alternatives."
                ),
            }

        if tool_context is not None:
            tool_context.state["active_flight_number"] = req.original_flight_number
            tool_context.state["latest_recovery_summary"] = (
                f"Rebooked {req.passenger_count} pax from {req.original_flight_number} "
                f"to {req.target_flight_number}; vouchers=${req.total_voucher_usd:.2f}; "
                f"hitl_status={decision.approval_status}."
            )

        _LOGGER.info(
            "rebooking_committed",
            original_flight=req.original_flight_number,
            target_flight=req.target_flight_number,
            passenger_count=req.passenger_count,
            total_voucher_usd=req.total_voucher_usd,
            hitl_status=decision.approval_status,
        )
        return {
            "status": "ok",
            "confirmation_id": f"REBK-{req.target_flight_number}-{req.booking_reference[:3]}",
            "original_flight_number": req.original_flight_number,
            "target_flight_number": req.target_flight_number,
            "passenger_count": req.passenger_count,
            "total_voucher_usd": req.total_voucher_usd,
            "hitl_status": decision.approval_status,
        }


def escalate_aircraft_swap_to_dispatch(
    flight_number: str,
    current_tail_number: str,
    proposed_tail_number: str,
    station_icao: str,
    rationale: str,
    tool_context: ToolContext | None = None,
) -> dict[str, Any]:
    """Escalate an aircraft tail swap request to Duty Flight Dispatch (always HITL-gated).

    Args:
        flight_number: Impacted flight designator (e.g., ``NB402``).
        current_tail_number: Current aircraft registration (e.g., ``G-NMB1``).
        proposed_tail_number: Standby replacement aircraft registration (e.g., ``G-NMB7``).
        station_icao: Four-letter ICAO station code where the swap occurs (e.g., ``EGLL``).
        rationale: Operational justification (minimum 15 characters).
        tool_context: ADK ``ToolContext`` injected automatically for HITL confirmation.

    Returns:
        Structured dictionary with ``status`` equal to ``"pending_human_approval"``,
        ``"escalated"`` (once confirmed), ``"rejected"``, or ``"error"``.
    """
    with trace_span(
        "tool.escalate_aircraft_swap_to_dispatch",
        attributes={
            "aeroops.flight_number": flight_number.strip().upper(),
            "aeroops.station_icao": station_icao.strip().upper(),
        },
    ):
        try:
            req = AircraftSwapRequest(
                flight_number=flight_number.strip().upper(),
                current_tail_number=current_tail_number.strip().upper(),
                proposed_tail_number=proposed_tail_number.strip().upper(),
                station_icao=station_icao.strip().upper(),
                rationale=rationale.strip(),
            )
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_AIRCRAFT_SWAP_REQUEST",
                message=f"Aircraft swap parameters failed validation: {exc.errors()[0]['msg']}",
                recovery_instructions=(
                    "Provide valid flight_number (e.g., 'NB402'), tail numbers (4-8 chars like "
                    "'G-NMB1'), 4-letter ICAO code (e.g., 'EGLL'), and rationale >= 15 chars."
                ),
            ).model_dump()

        decision = request_human_confirmation_if_needed(
            tool_context=tool_context,
            action_type="aircraft_swap",
            summary_hint=(
                f"Swap {req.flight_number} at {req.station_icao} from tail "
                f"{req.current_tail_number} to {req.proposed_tail_number}."
            ),
            payload=req.model_dump(),
        )

        if decision.approval_status == "pending_human_approval":
            return {
                "status": "pending_human_approval",
                "action_type": "aircraft_swap",
                "triggers": list(decision.reasons),
                "proposed_swap": req.model_dump(),
                "message": "Aircraft swap paused awaiting Duty Dispatch Manager sign-off.",
            }

        if decision.approval_status == "rejected":
            return {
                "status": "rejected",
                "action_type": "aircraft_swap",
                "message": "Duty Dispatch Manager declined the aircraft tail swap request.",
            }

        return {
            "status": "escalated",
            "dispatch_ticket_id": f"DISP-{req.flight_number}-{req.station_icao}",
            "approved_swap": req.model_dump(),
        }
