"""Flight operations analysis tools: METAR/NOTAMs, alternate itineraries, and EU261 entitlements."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from aeroops.observability.tracing import trace_span
from aeroops.schemas import (
    AirportWeatherRequest,
    AirportWeatherResponse,
    AlternateItineraryRequest,
    AlternateItineraryResponse,
    CabinClass,
    CandidateFlight,
    DisruptionReason,
    EntitlementLookupRequest,
    EntitlementLookupResponse,
    ToolErrorResponse,
)

# Strictly synthetic aviation telemetry for Nimbus Air training scenarios
_SYNTHETIC_AIRPORT_WEATHER: dict[str, dict[str, Any]] = {
    "EGLL": {
        "airport_name": "London Heathrow Airport",
        "metar_raw": "EGLL 171220Z 25028G41KT 1800 +RA BKN006 OVC011 08/07 Q0996 TEMPO 0900",
        "flight_category": "IFR",
        "ground_stop_active": True,
        "estimated_departure_delay_minutes": 145,
        "active_notams": [
            "NOTAM A4821/26: RWY 27R CLOSED FOR SURFACE WATER INSPECTION UNTIL 1500Z.",
            "NOTAM A4829/26: ATC GROUND STOP IN EFFECT FOR NORTH ATLANTIC DEPARTURES.",
        ],
    },
    "KJFK": {
        "airport_name": "John F. Kennedy International Airport",
        "metar_raw": "KJFK 171215Z 31014KT 10SM FEW045 04/M03 A3012",
        "flight_category": "VFR",
        "ground_stop_active": False,
        "estimated_departure_delay_minutes": 15,
        "active_notams": ["NOTAM 12/088: TWY B BETWEEN K AND L CLOSED TO GROUP VI AIRCRAFT."],
    },
    "EHAM": {
        "airport_name": "Amsterdam Airport Schiphol",
        "metar_raw": "EHAM 171225Z 24022G34KT 4500 -SHRA BKN012 07/05 Q1001",
        "flight_category": "MVFR",
        "ground_stop_active": False,
        "estimated_departure_delay_minutes": 40,
        "active_notams": ["NOTAM A3190/26: POLDERBAAN RWY 18R/36L CROSSWIND ADVISORY."],
    },
    "EDDF": {
        "airport_name": "Frankfurt Airport",
        "metar_raw": "EDDF 171220Z 26012KT 9999 SCT030 06/02 Q1010",
        "flight_category": "VFR",
        "ground_stop_active": False,
        "estimated_departure_delay_minutes": 10,
        "active_notams": [],
    },
}

_IATA_TO_ICAO_HINTS: dict[str, str] = {
    "LHR": "EGLL",
    "JFK": "KJFK",
    "AMS": "EHAM",
    "FRA": "EDDF",
}

_SYNTHETIC_ALTERNATE_FLIGHTS: dict[tuple[str, str], list[dict[str, Any]]] = {
    ("LHR", "JFK"): [
        {
            "flight_number": "NB408",
            "origin_iata": "LHR",
            "destination_iata": "JFK",
            "departure_utc": "2026-12-17T16:45:00Z",
            "arrival_utc": "2026-12-17T19:55:00Z",
            "available_seats": 14,
            "cabin_class": CabinClass.ECONOMY,
            "on_time_probability": 0.89,
            "partner_carrier": False,
        },
        {
            "flight_number": "NB412",
            "origin_iata": "LHR",
            "destination_iata": "JFK",
            "departure_utc": "2026-12-17T19:30:00Z",
            "arrival_utc": "2026-12-17T22:35:00Z",
            "available_seats": 6,
            "cabin_class": CabinClass.BUSINESS,
            "on_time_probability": 0.92,
            "partner_carrier": False,
        },
        {
            "flight_number": "AP902",
            "origin_iata": "LHR",
            "destination_iata": "JFK",
            "departure_utc": "2026-12-17T18:10:00Z",
            "arrival_utc": "2026-12-17T21:20:00Z",
            "available_seats": 22,
            "cabin_class": CabinClass.ECONOMY,
            "on_time_probability": 0.84,
            "partner_carrier": True,
        },
    ],
    ("LHR", "AMS"): [
        {
            "flight_number": "NB114",
            "origin_iata": "LHR",
            "destination_iata": "AMS",
            "departure_utc": "2026-12-17T15:20:00Z",
            "arrival_utc": "2026-12-17T17:40:00Z",
            "available_seats": 19,
            "cabin_class": CabinClass.ECONOMY,
            "on_time_probability": 0.91,
            "partner_carrier": False,
        },
    ],
}


def fetch_airport_metar_and_notams(
    icao_code: str,
    include_notams: bool = True,
) -> dict[str, Any]:
    """Retrieve synthetic METAR weather, flight category, ground stops, and active NOTAMs.

    Args:
        icao_code: Four-letter uppercase ICAO airport code (for example, ``EGLL`` for
            London Heathrow, ``KJFK`` for New York JFK, ``EHAM`` for Amsterdam Schiphol,
            or ``EDDF`` for Frankfurt). Do not pass 3-letter IATA codes.
        include_notams: When ``True``, includes active runway and airspace NOTAM advisories
            in the response payload.

    Returns:
        Dictionary validated against ``AirportWeatherResponse`` containing ``metar_raw``,
        ``flight_category``, ``ground_stop_active``, ``estimated_departure_delay_minutes``,
        and ``active_notams``. On invalid input or unknown airport, returns a guided
        ``ToolErrorResponse`` explaining how to recover.
    """
    normalized = icao_code.strip().upper()
    with trace_span(
        "tool.fetch_airport_metar_and_notams",
        attributes={"aeroops.icao_code": normalized},
    ):
        try:
            req = AirportWeatherRequest(icao_code=normalized, include_notams=include_notams)
        except ValidationError as exc:
            hint = ""
            if normalized in _IATA_TO_ICAO_HINTS:
                hint = (
                    f" You passed 3-letter IATA code '{normalized}'; retry with its 4-letter "
                    f"ICAO equivalent '{_IATA_TO_ICAO_HINTS[normalized]}'."
                )
            err_msg = exc.errors()[0]["msg"]
            return ToolErrorResponse(
                error_code="INVALID_ICAO_CODE",
                message=f"Airport code '{icao_code}' is not a valid 4-letter ICAO code: {err_msg}.",
                recovery_instructions=(
                    "Convert the airport to a 4-letter uppercase ICAO code (supported stations: "
                    f"{', '.join(sorted(_SYNTHETIC_AIRPORT_WEATHER))}) and retry "
                    "fetch_airport_metar_and_notams." + hint
                ),
            ).model_dump()

        station = _SYNTHETIC_AIRPORT_WEATHER.get(req.icao_code)
        if not station:
            return ToolErrorResponse(
                error_code="AIRPORT_NOT_FOUND",
                message=f"No synthetic METAR telemetry is loaded for station '{req.icao_code}'.",
                recovery_instructions=(
                    "Query one of the monitored Nimbus Air stations "
                    f"({', '.join(sorted(_SYNTHETIC_AIRPORT_WEATHER))}) or escalate to "
                    "Flight Dispatch for manual METAR lookup."
                ),
            ).model_dump()

        response = AirportWeatherResponse(
            icao_code=req.icao_code,
            airport_name=station["airport_name"],
            metar_raw=station["metar_raw"],
            flight_category=station["flight_category"],
            ground_stop_active=station["ground_stop_active"],
            estimated_departure_delay_minutes=station["estimated_departure_delay_minutes"],
            active_notams=station["active_notams"] if req.include_notams else [],
        )
        return response.model_dump()


def search_alternate_flight_itineraries(
    origin_iata: str,
    destination_iata: str,
    passenger_count: int = 1,
    cabin_class: str = "economy",
    max_departure_window_hours: int = 12,
) -> dict[str, Any]:
    """Search synthetic Nimbus Air and partner flights with available seat inventory.

    Args:
        origin_iata: Three-letter uppercase IATA departure airport code (e.g., ``LHR``).
        destination_iata: Three-letter uppercase IATA arrival airport code (e.g., ``JFK``).
        passenger_count: Number of seats required for the rebooking (1 to 250).
        cabin_class: Target cabin class (``economy``, ``premium_economy``, or ``business``).
        max_departure_window_hours: Search window in hours from current time (1 to 48).

    Returns:
        Dictionary validated against ``AlternateItineraryResponse`` listing ranked
        candidate flights meeting seat capacity and cabin requirements, or a guided
        ``ToolErrorResponse`` with recovery instructions when inputs fail validation
        or no direct seats are available.
    """
    with trace_span(
        "tool.search_alternate_flight_itineraries",
        attributes={
            "aeroops.origin_iata": origin_iata.strip().upper(),
            "aeroops.destination_iata": destination_iata.strip().upper(),
            "aeroops.passenger_count": passenger_count,
        },
    ):
        try:
            req = AlternateItineraryRequest(
                origin_iata=origin_iata.strip().upper(),
                destination_iata=destination_iata.strip().upper(),
                passenger_count=passenger_count,
                cabin_class=CabinClass(cabin_class.strip().lower()),
                max_departure_window_hours=max_departure_window_hours,
            )
        except (ValidationError, ValueError) as exc:
            return ToolErrorResponse(
                error_code="INVALID_ITINERARY_QUERY",
                message=f"Invalid itinerary search parameters: {exc}",
                recovery_instructions=(
                    "Pass 3-letter uppercase IATA codes (e.g., origin_iata='LHR', "
                    "destination_iata='JFK'), passenger_count between 1 and 250, and "
                    "cabin_class in {'economy', 'premium_economy', 'business'}, then retry."
                ),
            ).model_dump()

        raw_options = _SYNTHETIC_ALTERNATE_FLIGHTS.get((req.origin_iata, req.destination_iata), [])
        matching = [
            CandidateFlight(**item)
            for item in raw_options
            if item["available_seats"] >= req.passenger_count
            and item["cabin_class"] == req.cabin_class
        ]
        if not matching:
            return ToolErrorResponse(
                error_code="NO_MATCHING_INVENTORY",
                message=(
                    f"No {req.cabin_class.value} flights found from {req.origin_iata} to "
                    f"{req.destination_iata} with at least {req.passenger_count} seats."
                ),
                recovery_instructions=(
                    "Retry with an alternate cabin_class (e.g., 'economy' or 'business'), "
                    "check connecting hub routes such as LHR -> AMS, or request a fleet "
                    "aircraft swap via escalate_aircraft_swap_to_dispatch."
                ),
            ).model_dump()

        matching.sort(key=lambda flight: flight.on_time_probability, reverse=True)
        return AlternateItineraryResponse(
            origin_iata=req.origin_iata,
            destination_iata=req.destination_iata,
            options=matching,
        ).model_dump(mode="json")


def lookup_passenger_disruption_entitlements(
    flight_number: str,
    delay_minutes: int,
    distance_km: int,
    disruption_reason: str,
) -> dict[str, Any]:
    """Calculate EU261 / UK261 cash compensation, meal vouchers, and hotel eligibility.

    Args:
        flight_number: Disrupted flight designator (e.g., ``NB402``).
        delay_minutes: Projected or actual arrival delay in minutes (0 to 10080).
        distance_km: Great-circle route distance in kilometers (e.g., ``5540`` for LHR-JFK).
        disruption_reason: Root cause enum string: ``weather``, ``atc_ground_stop``,
            ``mechanical``, ``crew_duty_timeout``, or ``late_inbound_aircraft``.

    Returns:
        Dictionary validated against ``EntitlementLookupResponse`` detailing statutory
        per-passenger compensation, meal voucher amount, hotel requirement, and SOP
        citation, or a guided ``ToolErrorResponse`` on invalid inputs.
    """
    with trace_span(
        "tool.lookup_passenger_disruption_entitlements",
        attributes={
            "aeroops.flight_number": flight_number.strip().upper(),
            "aeroops.delay_minutes": delay_minutes,
        },
    ):
        try:
            req = EntitlementLookupRequest(
                flight_number=flight_number.strip().upper(),
                delay_minutes=delay_minutes,
                distance_km=distance_km,
                disruption_reason=DisruptionReason(disruption_reason.strip().lower()),
            )
        except (ValidationError, ValueError) as exc:
            valid_reasons = ", ".join(r.value for r in DisruptionReason)
            return ToolErrorResponse(
                error_code="INVALID_ENTITLEMENT_INPUT",
                message=f"Entitlement calculation input failed validation: {exc}",
                recovery_instructions=(
                    f"Use a valid flight_number (e.g., 'NB402'), non-negative delay_minutes, "
                    f"distance_km >= 50, and disruption_reason in {{{valid_reasons}}}."
                ),
            ).model_dump()

        extraordinary = req.disruption_reason in {
            DisruptionReason.WEATHER,
            DisruptionReason.ATC_GROUND_STOP,
        }

        cash_comp = 0.0
        if not extraordinary and req.delay_minutes >= 180:
            if req.distance_km < 1500:
                cash_comp = 275.0
            elif req.distance_km <= 3500:
                cash_comp = 440.0
            else:
                cash_comp = 660.0

        meal_voucher = 25.0 if req.delay_minutes >= 120 else 0.0
        hotel_required = req.delay_minutes >= 360

        return EntitlementLookupResponse(
            flight_number=req.flight_number,
            extraordinary_circumstance=extraordinary,
            cash_compensation_usd_per_passenger=cash_comp,
            meal_voucher_usd_per_passenger=meal_voucher,
            hotel_required=hotel_required,
            policy_citation="SOP-IROPS-01 (Nimbus Air EU261/UK261 & Duty-of-Care Matrix)",
        ).model_dump()
