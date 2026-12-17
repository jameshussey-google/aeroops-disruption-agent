"""Explicit Human-in-the-Loop (HITL) approval gates for high-stakes aviation actions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from google.adk.tools.tool_context import ToolContext

from aeroops.config import AeroOpsConfig
from aeroops.observability.logging import get_logger

_LOGGER = get_logger("guardrails.hitl")


@dataclass(frozen=True)
class HITLDecision:
    """Result of evaluating whether an action requires human Operations Controller sign-off."""

    requires_approval: bool
    reasons: tuple[str, ...]
    approval_status: str  # "not_required" | "pending_human_approval" | "approved" | "rejected"


def evaluate_hitl_requirement(
    *,
    action_type: str,
    passenger_count: int = 1,
    total_voucher_usd: float = 0.0,
    config: AeroOpsConfig | None = None,
) -> list[str]:
    """Return the policy triggers requiring explicit human confirmation.

    High-stakes triggers:
    - Any aircraft swap or flight diversion escalation.
    - Total voucher / EU261 compensation >= ``hitl_compensation_threshold_usd`` ($250).
    - Group rebooking affecting more than ``hitl_passenger_group_threshold`` (1) passenger.
    """
    cfg = config or AeroOpsConfig.from_env()
    reasons: list[str] = []

    if action_type == "aircraft_swap":
        reasons.append(
            "Aircraft tail swaps and operational diversions always require "
            "Duty Dispatch Manager authorization."
        )
    if total_voucher_usd >= cfg.hitl_compensation_threshold_usd:
        reasons.append(
            f"Total compensation/voucher (${total_voucher_usd:.2f}) meets or exceeds "
            f"the ${cfg.hitl_compensation_threshold_usd:.2f} autonomous limit."
        )
    if passenger_count > cfg.hitl_passenger_group_threshold:
        reasons.append(
            f"Group rebooking affects {passenger_count} passengers "
            f"(autonomous threshold: {cfg.hitl_passenger_group_threshold})."
        )
    return reasons


def request_human_confirmation_if_needed(
    *,
    tool_context: ToolContext | None,
    action_type: str,
    summary_hint: str,
    payload: dict[str, Any],
    passenger_count: int = 1,
    total_voucher_usd: float = 0.0,
    config: AeroOpsConfig | None = None,
) -> HITLDecision:
    """Pause execution via ADK ``tool_context.request_confirmation`` on high-stakes actions.

    When an action crosses configured safety/financial thresholds:
    1. If ``tool_context.tool_confirmation`` is not yet present, invokes
       ``tool_context.request_confirmation(hint=..., payload=...)`` and returns
       ``pending_human_approval`` so execution halts cleanly.
    2. If confirmation is present with ``confirmed=True``, returns ``approved``.
    3. If confirmation is present with ``confirmed=False``, returns ``rejected``.
    """
    reasons = evaluate_hitl_requirement(
        action_type=action_type,
        passenger_count=passenger_count,
        total_voucher_usd=total_voucher_usd,
        config=config,
    )
    if not reasons:
        return HITLDecision(
            requires_approval=False,
            reasons=(),
            approval_status="not_required",
        )

    confirmation = getattr(tool_context, "tool_confirmation", None) if tool_context else None
    if confirmation is None:
        if tool_context is not None and hasattr(tool_context, "request_confirmation"):
            tool_context.request_confirmation(
                hint=f"HUMAN APPROVAL REQUIRED: {summary_hint} | Triggers: {'; '.join(reasons)}",
                payload={"action_type": action_type, "triggers": reasons, **payload},
            )
        _LOGGER.warning(
            "hitl_gate_paused",
            action_type=action_type,
            triggers=reasons,
            passenger_count=passenger_count,
            total_voucher_usd=total_voucher_usd,
        )
        return HITLDecision(
            requires_approval=True,
            reasons=tuple(reasons),
            approval_status="pending_human_approval",
        )

    if getattr(confirmation, "confirmed", False):
        _LOGGER.info("hitl_gate_approved", action_type=action_type, triggers=reasons)
        return HITLDecision(
            requires_approval=True,
            reasons=tuple(reasons),
            approval_status="approved",
        )

    _LOGGER.warning("hitl_gate_rejected", action_type=action_type, triggers=reasons)
    return HITLDecision(
        requires_approval=True,
        reasons=tuple(reasons),
        approval_status="rejected",
    )
