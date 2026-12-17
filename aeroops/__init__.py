"""AeroOps — Synthetic Flight Disruption & Passenger Rebooking ADK Multi-Agent System."""

from __future__ import annotations

from typing import Any

__all__ = [
    "agent",
    "app",
    "build_app",
    "build_root_agent",
    "root_agent",
]


def __getattr__(name: str) -> Any:
    """Lazily expose ADK discovery symbols without eager SDK side effects on subpackage imports."""
    if name == "agent":
        from aeroops import agent as agent_module

        return agent_module
    if name in {"app", "build_app", "build_root_agent", "root_agent"}:
        from aeroops import agent as agent_module

        return getattr(agent_module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
