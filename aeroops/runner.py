"""Production runtime bootstrap wiring ADK Runner, persistence, OTel tracing, and JSON logs."""

from __future__ import annotations

import argparse
import asyncio
import uuid
from typing import Any

from google.adk.runners import Runner
from google.genai import types

from aeroops.agent import build_app
from aeroops.config import AeroOpsConfig
from aeroops.memory.session_store import build_memory_service, build_session_service
from aeroops.observability.logging import configure_structured_logging, get_logger
from aeroops.observability.tracing import configure_tracing, trace_span

_LOGGER = get_logger("runner")


def create_runner(config: AeroOpsConfig | None = None) -> Runner:
    """Initialize structured logging, OpenTelemetry tracing, persistence, and ADK Runner."""
    cfg = config or AeroOpsConfig.from_env()
    configure_structured_logging(
        gcp_project=cfg.gcp_project,
        enable_cloud_dlp=cfg.enable_cloud_dlp,
    )
    configure_tracing(
        service_name=cfg.app_name,
        gcp_project=cfg.gcp_project,
        enable_cloud_trace=cfg.enable_cloud_trace,
    )

    adk_app = build_app(cfg)
    session_service = build_session_service(cfg)
    memory_service = build_memory_service(cfg)

    return Runner(
        app=adk_app,
        session_service=session_service,
        memory_service=memory_service,
    )


async def run_disruption_query(
    prompt: str,
    *,
    user_id: str = "ops_controller_01",
    session_id: str | None = None,
    config: AeroOpsConfig | None = None,
) -> dict[str, Any]:
    """Execute a single conversational turn through the instrumented AeroOps Runner."""
    cfg = config or AeroOpsConfig.from_env()
    runner = create_runner(cfg)
    active_session_id = session_id or f"irops-{uuid.uuid4().hex[:10]}"

    existing = await runner.session_service.get_session(
        app_name=cfg.app_name,
        user_id=user_id,
        session_id=active_session_id,
    )
    if existing is None:
        await runner.session_service.create_session(
            app_name=cfg.app_name,
            user_id=user_id,
            session_id=active_session_id,
            state={"airline": "Nimbus Air", "session_id": active_session_id},
        )

    user_content = types.Content(
        role="user",
        parts=[types.Part.from_text(text=prompt)],
    )

    final_chunks: list[str] = []
    with trace_span(
        "aeroops.turn",
        attributes={"aeroops.session_id": active_session_id, "aeroops.user_id": user_id},
    ):
        async for event in runner.run_async(
            user_id=user_id,
            session_id=active_session_id,
            new_message=user_content,
        ):
            content = getattr(event, "content", None)
            if content is not None:
                for part in getattr(content, "parts", None) or []:
                    text = getattr(part, "text", None)
                    if text:
                        final_chunks.append(str(text))

    response_text = "\n".join(final_chunks).strip()
    _LOGGER.info(
        "aeroops_turn_completed",
        session_id=active_session_id,
        response_chars=len(response_text),
    )
    return {
        "session_id": active_session_id,
        "response": response_text,
    }


def main() -> None:
    """CLI entrypoint for quick local disruption triage queries."""
    parser = argparse.ArgumentParser(
        description="Run a Nimbus Air flight disruption triage query via AeroOps ADK Runner."
    )
    parser.add_argument("prompt", help="Disruption prompt to submit to AeroOps.")
    parser.add_argument("--session-id", default=None, help="Optional persistent session ID.")
    parser.add_argument("--user-id", default="ops_controller_01", help="Controller user ID.")
    args = parser.parse_args()

    result = asyncio.run(
        run_disruption_query(
            args.prompt,
            user_id=args.user_id,
            session_id=args.session_id,
        )
    )
    print(f"[session={result['session_id']}]\n{result['response']}")


if __name__ == "__main__":
    main()
