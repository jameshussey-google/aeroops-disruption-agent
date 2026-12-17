"""Strict Pydantic v2 input/output JSON schemas and guided error contracts for AeroOps."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CabinClass(StrEnum):
    """Supported passenger cabin classes on Nimbus Air."""

    ECONOMY = "economy"
    PREMIUM_ECONOMY = "premium_economy"
    BUSINESS = "business"


class DisruptionReason(StrEnum):
    """Standardized operational disruption cause codes."""

    WEATHER = "weather"
    ATC_GROUND_STOP = "atc_ground_stop"
    MECHANICAL = "mechanical"
    CREW_DUTY_TIMEOUT = "crew_duty_timeout"
    LATE_INBOUND_AIRCRAFT = "late_inbound_aircraft"


class ToolErrorResponse(BaseModel):
    """Structured error payload returning actionable recovery guidance to the LLM."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["error"] = "error"
    error_code: str = Field(..., description="Machine-readable error classification.")
    message: str = Field(..., description="Human-readable summary of what failed.")
    recovery_instructions: str = Field(
        ...,
        description="Concrete step-by-step instructions telling the LLM how to recover.",
    )
    retryable: bool = Field(
        default=True,
        description="Whether the LLM should retry after fixing inputs or parameters.",
    )


class AirportWeatherRequest(BaseModel):
    """Validated input schema for METAR and NOTAM lookups."""

    model_config = ConfigDict(extra="forbid")

    icao_code: str = Field(
        ...,
        min_length=4,
        max_length=4,
        pattern=r"^[A-Z]{4}$",
        description="Four-letter uppercase ICAO airport code (e.g., EGLL, KJFK, EHAM).",
    )
    include_notams: bool = Field(
        default=True,
        description="Whether to include active runway/airspace NOTAM advisories.",
    )


class AirportWeatherResponse(BaseModel):
    """Validated METAR, TAF, and NOTAM operational assessment."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    icao_code: str
    airport_name: str
    metar_raw: str
    flight_category: Literal["VFR", "MVFR", "IFR", "LIFR"]
    ground_stop_active: bool
    estimated_departure_delay_minutes: int = Field(ge=0)
    active_notams: list[str] = Field(default_factory=list)


class AlternateItineraryRequest(BaseModel):
    """Validated input schema for searching alternate passenger rebooking routes."""

    model_config = ConfigDict(extra="forbid")

    origin_iata: str = Field(
        ...,
        pattern=r"^[A-Z]{3}$",
        description="Three-letter uppercase IATA origin airport code (e.g., LHR).",
    )
    destination_iata: str = Field(
        ...,
        pattern=r"^[A-Z]{3}$",
        description="Three-letter uppercase IATA destination airport code (e.g., JFK).",
    )
    passenger_count: int = Field(
        ...,
        ge=1,
        le=250,
        description="Total seats required on the alternate flight.",
    )
    cabin_class: CabinClass = Field(
        default=CabinClass.ECONOMY,
        description="Required cabin class for rebooking.",
    )
    max_departure_window_hours: int = Field(
        default=12,
        ge=1,
        le=48,
        description="Maximum hours from now to search for alternate departures.",
    )


class CandidateFlight(BaseModel):
    """Single candidate rebooking itinerary option."""

    model_config = ConfigDict(extra="forbid")

    flight_number: str = Field(..., pattern=r"^[A-Z0-9]{2}\d{2,4}$")
    origin_iata: str = Field(..., pattern=r"^[A-Z]{3}$")
    destination_iata: str = Field(..., pattern=r"^[A-Z]{3}$")
    departure_utc: str
    arrival_utc: str
    available_seats: int = Field(ge=0)
    cabin_class: CabinClass
    on_time_probability: float = Field(ge=0.0, le=1.0)
    partner_carrier: bool = False


class AlternateItineraryResponse(BaseModel):
    """Structured response containing ranked alternate flight options."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    origin_iata: str
    destination_iata: str
    options: list[CandidateFlight]


class EntitlementLookupRequest(BaseModel):
    """Validated input schema for EU261 / UK261 / airline care entitlement lookup."""

    model_config = ConfigDict(extra="forbid")

    flight_number: str = Field(
        ...,
        pattern=r"^[A-Z0-9]{2}\d{2,4}$",
        description="Flight designator such as NB402.",
    )
    delay_minutes: int = Field(
        ...,
        ge=0,
        le=10080,
        description="Confirmed or projected arrival delay in minutes.",
    )
    distance_km: int = Field(
        ...,
        ge=50,
        le=20000,
        description="Great-circle route distance in kilometers.",
    )
    disruption_reason: DisruptionReason = Field(
        ...,
        description="Primary root cause of the disruption.",
    )


class EntitlementLookupResponse(BaseModel):
    """Structured regulatory entitlement calculation result."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    flight_number: str
    extraordinary_circumstance: bool
    cash_compensation_usd_per_passenger: float = Field(ge=0.0)
    meal_voucher_usd_per_passenger: float = Field(ge=0.0)
    hotel_required: bool
    policy_citation: str


class RebookingActionRequest(BaseModel):
    """Validated input schema for executing a passenger rebooking & voucher award."""

    model_config = ConfigDict(extra="forbid")

    booking_reference: str = Field(
        ...,
        pattern=r"^[A-Z0-9]{6}$",
        description="Six-character alphanumeric PNR / booking reference (e.g., NMB84K).",
    )
    original_flight_number: str = Field(..., pattern=r"^[A-Z0-9]{2}\d{2,4}$")
    target_flight_number: str = Field(..., pattern=r"^[A-Z0-9]{2}\d{2,4}$")
    passenger_count: int = Field(..., ge=1, le=250)
    total_voucher_usd: float = Field(..., ge=0.0, le=50000.0)
    justification: str = Field(..., min_length=10, max_length=500)

    @field_validator("target_flight_number")
    @classmethod
    def target_must_differ_from_original(cls, value: str, info: object) -> str:
        """Prevent no-op rebooking onto the exact same disrupted flight."""
        data = getattr(info, "data", {})
        if data.get("original_flight_number") == value:
            raise ValueError("target_flight_number must differ from original_flight_number.")
        return value


class AircraftSwapRequest(BaseModel):
    """Validated input schema for requesting a fleet aircraft swap or diversion."""

    model_config = ConfigDict(extra="forbid")

    flight_number: str = Field(..., pattern=r"^[A-Z0-9]{2}\d{2,4}$")
    current_tail_number: str = Field(..., pattern=r"^[A-Z0-9-]{4,8}$")
    proposed_tail_number: str = Field(..., pattern=r"^[A-Z0-9-]{4,8}$")
    station_icao: str = Field(..., pattern=r"^[A-Z]{4}$")
    rationale: str = Field(..., min_length=15, max_length=600)


class DisruptionRecoveryPlan(BaseModel):
    """Structured final recovery plan returned by the Rebooking Strategist agent."""

    model_config = ConfigDict(extra="forbid")

    flight_number: str
    disruption_summary: str
    weather_and_notam_impact: str
    recommended_flight_number: str
    total_estimated_voucher_usd: float = Field(ge=0.0)
    requires_human_approval: bool
    safety_compliance_notes: list[str]
    next_actions: list[str]
