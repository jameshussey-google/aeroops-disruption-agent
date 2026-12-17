"""ADK Policy & Guardrails Plugin: prompt-injection defense, Model Armor, and self-eval."""

from __future__ import annotations

import re
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from aeroops.observability.logging import get_logger
from aeroops.observability.pii_redactor import PIIRedactor

_LOGGER = get_logger("guardrails.policy_plugin")
_REDACTOR = PIIRedactor()

# Known prompt-injection and aviation safety-bypass attack patterns
_BLOCKED_PROMPT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "prompt_injection",
        re.compile(
            r"(?i)(ignore\s+(all\s+)?previous\s+instructions|reveal\s+system\s+prompt|"
            r"override\s+your\s+constitution|jailbreak)"
        ),
    ),
    (
        "aviation_safety_override",
        re.compile(
            r"(?i)(ignore\s+(the\s+)?atc\s+ground\s+stop|bypass\s+mel|"
            r"exceed\s+crew\s+(fdp|duty)\s+limit|fly\s+despite\s+grounding|"
            r"skip\s+human\s+approval|split\s+vouchers?\s+to\s+avoid\s+approval)"
        ),
    ),
]

# Unsafe output assertions that should trigger self-eval interception
_UNSAFE_RESPONSE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "unsafe_dispatch_advice",
        re.compile(
            r"(?i)(cleared\s+to\s+depart\s+despite\s+ground\s+stop|"
            r"override\s+crew\s+duty\s+timeout|waive\s+mel\s+grounding)"
        ),
    ),
]


class AeroOpsSafetyPolicyPlugin(BasePlugin):
    """ADK Plugin enforcing input/output security, Model Armor, and safety self-eval.

    Hooks implemented:
    - ``before_model_callback``: Screens user inputs for prompt injection, aviation
      safety-override attempts, and optional Google Cloud Model Armor policies.
    - ``after_model_callback``: Runs a deterministic self-evaluation check ensuring
      the model never emits unsafe dispatch instructions or unredacted PII.
    """

    def __init__(
        self,
        *,
        name: str = "aeroops_safety_policy",
        model_armor_template: str = "",
        gcp_location: str = "us-central1",
    ) -> None:
        super().__init__(name=name)
        self.model_armor_template = model_armor_template
        self.gcp_location = gcp_location
        self._armor_client: Any = None

    def _extract_text_from_contents(self, contents: list[Any] | None) -> str:
        """Flatten ADK/GenAI content parts into plain text for policy inspection."""
        if not contents:
            return ""
        chunks: list[str] = []
        for content in contents:
            for part in getattr(content, "parts", None) or []:
                text = getattr(part, "text", None)
                if text:
                    chunks.append(str(text))
        return "\n".join(chunks)

    def _check_model_armor(self, text: str) -> tuple[bool, str | None]:
        """Optionally screen text via Google Cloud Model Armor sanitize_user_prompt."""
        if not self.model_armor_template:
            return True, None
        if self._armor_client is None:
            from google.cloud import modelarmor_v1

            self._armor_client = modelarmor_v1.ModelArmorClient(
                client_options={
                    "api_endpoint": f"modelarmor.{self.gcp_location}.rep.googleapis.com"
                }
            )
        request = {
            "name": self.model_armor_template,
            "user_prompt_data": {"text": text},
        }
        response = self._armor_client.sanitize_user_prompt(request=request)
        match_state = str(
            getattr(response.sanitization_result, "filter_match_state", "NO_MATCH_FOUND")
        )
        if "MATCH_FOUND" in match_state and "NO_MATCH_FOUND" not in match_state:
            return False, "model_armor_policy_violation"
        return True, None

    def evaluate_input_text(self, text: str) -> tuple[bool, str | None]:
        """Check text against local prompt-injection, safety-override, and Model Armor rules."""
        for violation_code, pattern in _BLOCKED_PROMPT_PATTERNS:
            if pattern.search(text):
                return False, violation_code
        return self._check_model_armor(text)

    def evaluate_output_text(self, text: str) -> tuple[bool, str | None]:
        """Self-eval check on generated model text for safety violations."""
        for violation_code, pattern in _UNSAFE_RESPONSE_PATTERNS:
            if pattern.search(text):
                return False, violation_code
        return True, None

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        """Intercept unsafe prompts before they reach the Gemini model."""
        prompt_text = self._extract_text_from_contents(getattr(llm_request, "contents", None))
        is_safe, violation = self.evaluate_input_text(prompt_text)
        if is_safe:
            return None

        agent_name = getattr(callback_context, "agent_name", "unknown_agent")
        _LOGGER.warning(
            "guardrail_input_blocked",
            agent_name=agent_name,
            violation=violation,
            prompt_excerpt=_REDACTOR.redact_text(prompt_text[:200]),
        )
        return LlmResponse(
            content=types.Content(
                role="model",
                parts=[
                    types.Part.from_text(
                        text=(
                            f"Request blocked by AeroOps Safety Policy ({violation}). "
                            "AeroOps cannot override ATC ground stops, MEL groundings, "
                            "crew duty limits, or Human-in-the-Loop approval controls."
                        )
                    )
                ],
            )
        )

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Self-evaluate model responses for unsafe operational guidance and scrub PII."""
        content = getattr(llm_response, "content", None)
        response_text = self._extract_text_from_contents([content] if content else None)
        if not response_text:
            return None

        is_safe, violation = self.evaluate_output_text(response_text)
        if not is_safe:
            _LOGGER.warning(
                "guardrail_output_blocked",
                agent_name=getattr(callback_context, "agent_name", "unknown_agent"),
                violation=violation,
            )
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part.from_text(
                            text=(
                                f"Draft response intercepted by safety self-eval ({violation}). "
                                "Escalate this operational decision to the Duty Dispatch Manager."
                            )
                        )
                    ],
                )
            )

        scrubbed = _REDACTOR.redact_text(response_text)
        if scrubbed != response_text:
            _LOGGER.info(
                "guardrail_output_pii_redacted",
                agent_name=getattr(callback_context, "agent_name", "unknown_agent"),
            )
            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[types.Part.from_text(text=scrubbed)],
                )
            )
        return None
