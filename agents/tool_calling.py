"""OpenAI Tool Calling definitions and execution helpers (tool_calling.py).

Exposes customer-facing deterministic business actions from `logic/` to the
LLM orchestrator using strict OpenAI JSON schemas, `name2func` dispatch, and
recoverable error handling in `execute_tool_calls`.
"""

from __future__ import annotations

import difflib
import json
import re
import sqlite3
from datetime import datetime
from typing import Any, Callable

from logic import pricing_calc
from logic.database import (
    STATUS_ALIASES,
    count_musicians,
    count_venues,
    get_musicians,
    get_venues,
    save_lead,
)
from logic.rules_engine import check_availability_and_rules
from logic.rules_engine import check_date_availability as _raw_check_date_availability

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate_iso_date(date: str) -> str:
    """Validate that a date string uses strict YYYY-MM-DD format and is a real calendar date."""
    if not isinstance(date, str) or not _ISO_DATE_RE.match(date.strip()):
        raise ValueError(
            f"Invalid date '{date}'. Expected strict YYYY-MM-DD format (e.g., '2027-07-15')."
        )
    cleaned = date.strip()
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date '{cleaned}': {exc}.") from exc
    return cleaned


def _fallback_calculate_quote(
    date: str,
    location: str,
    guests_count: int,
    musical_style: str,
    band_size: int,
    sound_required: bool,
) -> dict[str, Any]:
    """Deterministic quote fallback aligned with rules_config.json until pricing_calc is implemented."""
    config = pricing_calc.load_pricing_config()
    base_rate = float(config.get("base_rate_per_musician", 1200.0))
    management_fee = float(config.get("management_fee", 2100.0))
    sound_total_fee = float(config.get("sound_total_fee", 3000.0))
    travel_tiers = config.get("travel_tiers", {})
    seasonal_cfg = config.get("seasonal_adjustments", {})

    base_musicians_cost = float(band_size) * base_rate
    normalized_loc = (location or "").strip().lower()
    travel_surcharge = (
        float(travel_tiers.get("tier_1_local", 0.0))
        if any(k in normalized_loc for k in ("ירושלים", "jerusalem"))
        else float(travel_tiers.get("tier_2_central", 800.0))
    )
    sound_equipment_cost = sound_total_fee if sound_required else 0.0
    subtotal = base_musicians_cost + management_fee + travel_surcharge + sound_equipment_cost
    multiplier = pricing_calc._get_seasonal_multiplier(date, seasonal_cfg)
    seasonal_adjustment = round(subtotal * (multiplier - 1.0), 2)
    total_exact_price = round(subtotal + seasonal_adjustment, 2)

    min_offset = float(config.get("customer_range_min_offset", 700.0))
    max_offset = float(config.get("customer_range_max_offset", 500.0))
    return {
        "customer_price_range": {
            "min_price": round(max(0.0, total_exact_price - min_offset), 2),
            "max_price": round(total_exact_price + max_offset, 2),
        },
        "manager_exact_breakdown": {
            "base_musicians_cost": round(base_musicians_cost, 2),
            "management_fee": round(management_fee, 2),
            "travel_surcharge": round(travel_surcharge, 2),
            "sound_equipment_cost": round(sound_equipment_cost, 2),
            "seasonal_adjustment": seasonal_adjustment,
            "total_exact_price": total_exact_price,
        },
    }


def check_date_availability(date: str) -> dict[str, Any]:
    """Check calendar availability, past-date validity, and >6-month confirmation flag."""
    cleaned_date = _validate_iso_date(date)
    res = check_availability_and_rules(date=cleaned_date)
    out: dict[str, Any] = {
        "date": cleaned_date,
        "available": bool(res.get("is_valid")),
        "is_valid": bool(res.get("is_valid")),
    }
    if res.get("disqualification_reason"):
        out["disqualification_reason"] = res["disqualification_reason"]
    if res.get("date_confirmation_needed"):
        out["date_confirmation_needed"] = True
        out["date_confirmation_note"] = res.get("date_confirmation_note")
    return out


def lookup_band_resources(
    resource_type: str,
    query: str | None = None,
    instrument: str | None = None,
    status: str | None = None,
    distance_category: int | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Read-only lookup of musicians/instruments/rates or recognized venues/travel tiers."""
    kind = (resource_type or "").strip().lower()
    if kind not in {"musicians", "venues"}:
        raise ValueError("resource_type must be either 'musicians' or 'venues'.")

    config = pricing_calc.load_pricing_config()

    if kind == "musicians":
        items = get_musicians(
            instrument=instrument,
            status=status,
            query=query,
            include_sound_crew=False,
            limit=limit,
        )
        total_count = count_musicians(
            instrument=instrument,
            status=status,
            query=query,
            include_sound_crew=False,
        )
        truncated = total_count > len(items)
        base_rate = float(config.get("base_rate_per_musician", 1200.0))
        result: dict[str, Any] = {
            "resource_type": "musicians",
            "found": bool(items),
            "count": len(items),
            "total_count": total_count,
            "truncated": truncated,
            "standard_musician_base_rate": base_rate,
            "items": items,
        }
        if not items:
            if query and query.strip():
                all_musicians = get_musicians(include_sound_crew=False, limit=200)
                names_map = {m["name"]: m for m in all_musicians}
                close = difflib.get_close_matches(query.strip(), list(names_map.keys()), n=3, cutoff=0.6)
                if close:
                    result["suggestions"] = [names_map[name] for name in close]
            result["note"] = (
                "No matching musicians found in the database. Do not invent musician names or rates. "
                "If 'suggestions' are provided, ask the customer if they meant one of those."
            )
        elif truncated:
            result["note"] = (
                f"Showing {len(items)} of {total_count} matching musicians. "
                "Narrow with instrument/query or raise limit before concluding an item is missing."
            )
        return result

    travel_tiers = config.get("travel_tiers", {})
    tier_map = {
        1: float(travel_tiers.get("tier_1_local", 0.0)),
        2: float(travel_tiers.get("tier_2_central", 800.0)),
        3: float(travel_tiers.get("tier_3_remote", 1600.0)),
    }
    venues = get_venues(
        query=query,
        distance_category=distance_category,
        limit=limit,
    )
    total_count = count_venues(
        query=query,
        distance_category=distance_category,
    )
    truncated = total_count > len(venues)
    enriched_venues = [
        {
            **venue,
            "travel_surcharge": tier_map.get(venue["distance_category"], 0.0),
        }
        for venue in venues
    ]
    result = {
        "resource_type": "venues",
        "found": bool(enriched_venues),
        "count": len(enriched_venues),
        "total_count": total_count,
        "truncated": truncated,
        "travel_tiers": {str(k): v for k, v in tier_map.items()},
        "items": enriched_venues,
    }
    if not enriched_venues:
        if query and query.strip():
            all_venues = get_venues(limit=200)
            venue_names = {v["venue_name"]: v for v in all_venues}
            close = difflib.get_close_matches(query.strip(), list(venue_names.keys()), n=3, cutoff=0.6)
            if close:
                result["suggestions"] = [
                    {**venue_names[name], "travel_surcharge": tier_map.get(venue_names[name]["distance_category"], 0.0)}
                    for name in close
                ]
        result["note"] = (
            "No matching venues found in the database. Do not invent venue recognition or travel surcharges. "
            "If 'suggestions' are provided, ask the customer if they meant one of those."
        )
    elif truncated:
        result["note"] = (
            f"Showing {len(enriched_venues)} of {total_count} matching venues. "
            "Narrow with query/distance_category or raise limit before concluding a venue is missing."
        )
    return result


def calculate_quote(
    date: str,
    location: str,
    guests_count: int,
    musical_style: str,
    band_size: int,
    sound_required: bool,
    requested_musicians: list[str] | None = None,
    wedding_format: str = "full_wedding",
    dj_overtime_half_hours: int = 0,
) -> dict[str, Any]:
    """Calculate a deterministic price range and exact manager breakdown.

    Delegates to `logic.pricing_calc.calculate_quote` and falls back to the
    app.py deterministic quote calculation if `pricing_calc` raises `NotImplementedError`.
    """
    cleaned_date = _validate_iso_date(date)
    if not isinstance(location, str) or not location.strip():
        raise ValueError("location must be a non-empty city or venue name.")
    if isinstance(guests_count, bool) or not isinstance(guests_count, int) or guests_count <= 0:
        raise ValueError("guests_count must be a positive integer.")
    if not isinstance(musical_style, str) or not musical_style.strip():
        raise ValueError("musical_style must be a non-empty string.")
    if isinstance(band_size, bool) or not isinstance(band_size, int) or band_size <= 0:
        raise ValueError("band_size must be a positive integer.")
    if not isinstance(sound_required, bool):
        raise ValueError("sound_required must be a boolean.")
    if requested_musicians is not None and not isinstance(requested_musicians, list):
        raise ValueError("requested_musicians must be a list of musician names or null.")
    if isinstance(dj_overtime_half_hours, bool) or not isinstance(dj_overtime_half_hours, int) or dj_overtime_half_hours < 0:
        raise ValueError("dj_overtime_half_hours must be a non-negative integer.")

    try:
        return pricing_calc.calculate_quote(
            cleaned_date,
            location.strip(),
            guests_count,
            musical_style.strip(),
            band_size,
            sound_required,
            requested_musicians=requested_musicians,
            wedding_format=wedding_format or "full_wedding",
            dj_overtime_half_hours=dj_overtime_half_hours,
        )
    except NotImplementedError:
        return _fallback_calculate_quote(
            cleaned_date,
            location.strip(),
            guests_count,
            musical_style.strip(),
            band_size,
            sound_required,
        )


tools: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "check_date_availability",
            "description": (
                "Check only whether a specific event date (YYYY-MM-DD) is available in the band's "
                "local booking calendar. Use this for quick date-only availability inquiries before "
                "full event parameters are known."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "Requested event date in YYYY-MM-DD format (e.g., '2027-07-15').",
                    },
                },
                "required": ["date"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_availability_and_rules",
            "description": (
                "Verify both calendar availability for the event date and business eligibility rules "
                "(guest count thresholds and supported event types). Always call this once event "
                "details are provided or updated mid-conversation before giving any quote."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "Mandatory event date in YYYY-MM-DD format (e.g., '2027-07-15').",
                    },
                    "location": {
                        "type": ["string", "null"],
                        "description": "Optional event city or venue name. Pass null if unknown.",
                    },
                    "guests_count": {
                        "type": ["integer", "null"],
                        "description": "Optional estimated number of guests. Pass null if unknown.",
                    },
                    "event_type": {
                        "type": ["string", "null"],
                        "description": (
                            "Optional event type (e.g., 'חתונה', 'בר מצווה', 'בת מצווה', "
                            "'אירוע חברה', 'אירוע פרטי'). Pass null if unknown."
                        ),
                    },
                    "budget": {
                        "type": ["number", "null"],
                        "description": (
                            "Optional customer budget in NIS if mentioned by the customer "
                            "(minimum 4,000 NIS). Pass null if unknown."
                        ),
                    },
                },
                "required": ["date"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculate_quote",
            "description": (
                "Compute the deterministic customer price range (min_price to max_price) and the "
                "internal manager exact breakdown. Call this only after check_availability_and_rules "
                "confirms the event is valid, and re-run it if any event parameter changes. "
                "Never share manager_exact_breakdown with the customer—share only customer_price_range."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "Event date in YYYY-MM-DD format.",
                    },
                    "location": {
                        "type": "string",
                        "description": "Event city or venue name (e.g., 'ירושלים', 'תל אביב').",
                    },
                    "guests_count": {
                        "type": "integer",
                        "description": "Estimated number of guests (positive integer).",
                    },
                    "musical_style": {
                        "type": "string",
                        "description": (
                            "Preferred musical style (e.g., 'ישראלי-חסידי', 'חסידי', 'ישראלי', "
                            "'מזרחי', 'כלייזמר', 'ג\\'אז')."
                        ),
                    },
                    "band_size": {
                        "type": "integer",
                        "description": "Number of musicians in the band (e.g., 4, 5, 6, or 7).",
                    },
                    "sound_required": {
                        "type": "boolean",
                        "description": "True if the band provides PA sound system and sound technician.",
                    },
                    "requested_musicians": {
                        "type": ["array", "null"],
                        "items": {"type": "string"},
                        "description": (
                            "Optional list of specific musician names requested from the band database "
                            "to replace standard musician slots."
                        ),
                    },
                    "wedding_format": {
                        "type": "string",
                        "enum": [
                            "full_wedding",
                            "one_round",
                            "chuppah_only",
                            "one_round_with_dj",
                            "two_rounds_with_dj",
                        ],
                        "description": (
                            "Wedding structure/format: 'full_wedding' (default, 2 rounds), "
                            "'one_round' (1 round, same band price), 'chuppah_only' (3-musician Chuppah & "
                            "reception package at 4,000 NIS + travel), 'one_round_with_dj' (band + 2,000 NIS DJ), "
                            "or 'two_rounds_with_dj' (band + 2,000 NIS DJ + soundman overtime)."
                        ),
                    },
                    "dj_overtime_half_hours": {
                        "type": "integer",
                        "description": (
                            "Required when wedding_format is 'two_rounds_with_dj': estimated extra DJ time "
                            "beyond the band's 5 standard hours, in half-hour units (e.g., 2 for 1 hour = 600 NIS "
                            "for the sound technician at 300 NIS per half hour). Use 0 for other formats."
                        ),
                    },
                },
                "required": [
                    "date",
                    "location",
                    "guests_count",
                    "musical_style",
                    "band_size",
                    "sound_required",
                ],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_lead",
            "description": (
                "Persist a qualified lead (after customer confirmation of the summary/price range) "
                "or a disqualified lead (rejected due to booked date or rule thresholds) to the CRM "
                "database with conversation transcript and backend results."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "client_name": {
                        "type": "string",
                        "description": "Customer or couple name.",
                    },
                    "lead_input": {
                        "type": "object",
                        "description": "Structured event parameters collected from the customer.",
                        "properties": {
                            "client_name": {"type": "string"},
                            "client_phone": {"type": ["string", "null"]},
                            "event_date": {"type": "string"},
                            "city": {"type": "string"},
                            "guests_count": {"type": ["integer", "null"]},
                            "event_type": {"type": "string"},
                            "band_size": {"type": ["integer", "null"]},
                            "sound_required": {"type": "boolean"},
                            "musical_style": {"type": "string"},
                        },
                        "required": [
                            "client_name",
                            "event_date",
                            "city",
                            "event_type",
                            "sound_required",
                        ],
                        "additionalProperties": False,
                    },
                    "status": {
                        "type": "string",
                        "enum": ["qualified", "disqualified", "ממתין לאישור", "מבוטלת"],
                        "description": "Use 'qualified' for valid confirmed leads or 'disqualified' for rejected leads.",
                    },
                    "transcript": {
                        "description": "Full conversation transcript as plain text or list of role/content messages.",
                        "anyOf": [
                            {"type": "string"},
                            {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "role": {"type": "string"},
                                        "content": {"type": "string"},
                                    },
                                    "required": ["role", "content"],
                                    "additionalProperties": False,
                                },
                            },
                        ],
                    },
                    "backend_response": {
                        "type": "object",
                        "description": "Combined validation and quote payload from check_availability_and_rules and calculate_quote.",
                        "properties": {
                            "is_valid": {"type": "boolean"},
                            "disqualification_reason": {"type": ["string", "null"]},
                            "customer_price_range": {
                                "type": ["object", "null"],
                                "properties": {
                                    "min_price": {"type": "number"},
                                    "max_price": {"type": "number"},
                                },
                                "required": ["min_price", "max_price"],
                                "additionalProperties": False,
                            },
                            "manager_exact_breakdown": {
                                "type": ["object", "null"],
                                "properties": {
                                    "base_musicians_cost": {"type": "number"},
                                    "management_fee": {"type": "number"},
                                    "travel_surcharge": {"type": "number"},
                                    "sound_equipment_cost": {"type": "number"},
                                    "seasonal_adjustment": {"type": "number"},
                                    "dj_addon_cost": {"type": "number"},
                                    "soundman_overtime_cost": {"type": "number"},
                                    "total_exact_price": {"type": "number"},
                                },
                                "required": [
                                    "base_musicians_cost",
                                    "management_fee",
                                    "travel_surcharge",
                                    "sound_equipment_cost",
                                    "seasonal_adjustment",
                                    "total_exact_price",
                                ],
                                "additionalProperties": False,
                            },
                        },
                        "required": [
                            "is_valid",
                            "disqualification_reason",
                            "customer_price_range",
                            "manager_exact_breakdown",
                        ],
                        "additionalProperties": False,
                    },
                    "client_phone": {
                        "type": ["string", "null"],
                        "description": "Optional customer phone number.",
                    },
                    "requested_instruments": {
                        "type": ["string", "null"],
                        "description": "Optional requested instruments (e.g., 'קלרינט, כינור').",
                    },
                    "conversation_summary": {
                        "type": ["string", "null"],
                        "description": "Optional concise Hebrew summary for the band manager dashboard.",
                    },
                },
                "required": [
                    "client_name",
                    "lead_input",
                    "status",
                    "transcript",
                    "backend_response",
                ],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "lookup_band_resources",
            "description": (
                "Read-only lookup of the band's SQLite database for exploratory questions about "
                "available musicians, instruments, individual musician rates/statuses, or recognized "
                "venues and their travel surcharge tiers—without needing all parameters required by "
                "calculate_quote. Never invent results if none are found."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "resource_type": {
                        "type": "string",
                        "enum": ["musicians", "venues"],
                        "description": "Which reference table to query: 'musicians' or 'venues'.",
                    },
                    "query": {
                        "type": ["string", "null"],
                        "description": (
                            "Optional search text (musician name, instrument, or notes; "
                            "or venue name/city/notes). Pass null to list entries."
                        ),
                    },
                    "instrument": {
                        "type": ["string", "null"],
                        "description": "Optional instrument filter when resource_type is 'musicians' (e.g., 'כינור', 'קלרינט', 'קאנון').",
                    },
                    "status": {
                        "type": ["string", "null"],
                        "description": "Optional musician status filter ('קבוע', 'מחליף', 'מיוחד').",
                    },
                    "distance_category": {
                        "type": ["integer", "null"],
                        "description": "Optional distance tier filter (1, 2, or 3) when resource_type is 'venues'.",
                    },
                    "limit": {
                        "type": ["integer", "null"],
                        "description": "Optional max rows to return (1-100, default 50).",
                    },
                },
                "required": ["resource_type"],
                "additionalProperties": False,
            },
        },
    },
]

name2func: dict[str, Callable[..., Any]] = {
    "check_date_availability": check_date_availability,
    "check_availability_and_rules": check_availability_and_rules,
    "calculate_quote": calculate_quote,
    "save_lead": save_lead,
    "lookup_band_resources": lookup_band_resources,
}


def _validate_and_prepare_args(func_name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Validate business/user-fixable constraints before invoking backend functions."""
    prepared = dict(args)

    if func_name == "lookup_band_resources":
        resource_type = str(prepared.get("resource_type") or "").strip().lower()
        if resource_type not in {"musicians", "venues"}:
            raise ValueError("resource_type must be 'musicians' or 'venues'.")
        prepared["resource_type"] = resource_type

        dist = prepared.get("distance_category")
        if dist is not None:
            if isinstance(dist, bool) or not isinstance(dist, int) or dist not in {1, 2, 3}:
                raise ValueError("distance_category must be 1, 2, or 3.")

        limit = prepared.get("limit")
        if limit is None:
            prepared["limit"] = 50
        else:
            if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 100):
                raise ValueError("limit must be an integer between 1 and 100.")

        for opt_str in ("query", "instrument", "status"):
            val = prepared.get(opt_str)
            if val is not None and not isinstance(val, str):
                raise ValueError(f"{opt_str} must be a string or null.")
        return prepared

    if func_name in {"check_date_availability", "check_availability_and_rules", "calculate_quote"}:
        if "date" not in prepared:
            raise ValueError("Missing required parameter 'date' (YYYY-MM-DD).")
        prepared["date"] = _validate_iso_date(prepared["date"])

    if func_name == "check_availability_and_rules":
        guests = prepared.get("guests_count")
        if guests is not None:
            if isinstance(guests, bool) or not isinstance(guests, int) or guests <= 0:
                raise ValueError("guests_count must be a positive integer.")

    if func_name == "save_lead":
        lead_input = prepared.get("lead_input")
        backend_response = prepared.get("backend_response")
        if not isinstance(lead_input, dict):
            raise ValueError("lead_input must be an object.")
        if not isinstance(backend_response, dict):
            raise ValueError("backend_response must be an object.")

        client_name = (prepared.get("client_name") or lead_input.get("client_name") or "").strip()
        if not client_name:
            raise ValueError("client_name is required and cannot be empty.")
        prepared["client_name"] = client_name

        event_date = lead_input.get("event_date")
        if event_date:
            lead_input["event_date"] = _validate_iso_date(event_date)

        status = str(prepared.get("status") or "").strip()
        if status.lower() not in STATUS_ALIASES and status not in STATUS_ALIASES:
            raise ValueError(
                f"Invalid lead status '{status}'. Expected 'qualified' or 'disqualified'."
            )

        for opt_key in ("client_phone", "requested_instruments", "conversation_summary"):
            if prepared.get(opt_key) is None:
                prepared[opt_key] = ""

    return prepared


def _extract_tool_call_fields(tool_call: Any) -> tuple[str, str, str]:
    """Extract (id, function_name, raw_arguments) from an OpenAI ToolCall object or dict."""
    if isinstance(tool_call, dict):
        tc_id = str(tool_call.get("id", ""))
        fn = tool_call.get("function") or {}
        return tc_id, str(fn.get("name", "")), str(fn.get("arguments", "{}"))
    return (
        str(tool_call.id),
        str(tool_call.function.name),
        str(tool_call.function.arguments),
    )


def execute_tool_calls(
    tool_calls: list[Any],
    *,
    session_id: str | None = None,
) -> list[dict[str, str]]:
    """Execute OpenAI tool calls safely and return properly formatted tool-role messages."""
    tool_messages: list[dict[str, str]] = []

    for tool_call in tool_calls:
        tool_call_id, func_name, raw_args = _extract_tool_call_fields(tool_call)

        if func_name not in name2func:
            content = (
                f"Error: Unknown tool '{func_name}'. "
                f"Available tools: {', '.join(sorted(name2func))}."
            )
            tool_messages.append(
                {"role": "tool", "tool_call_id": tool_call_id, "content": content}
            )
            continue

        try:
            parsed_args = json.loads(raw_args) if raw_args else {}
        except json.JSONDecodeError as exc:
            content = (
                f"Error: Invalid JSON arguments for tool '{func_name}': {exc}. "
                "Please retry with a valid JSON object."
            )
            tool_messages.append(
                {"role": "tool", "tool_call_id": tool_call_id, "content": content}
            )
            continue

        if not isinstance(parsed_args, dict):
            content = (
                f"Error: Arguments for tool '{func_name}' must be a JSON object, "
                f"got {type(parsed_args).__name__}."
            )
            tool_messages.append(
                {"role": "tool", "tool_call_id": tool_call_id, "content": content}
            )
            continue

        try:
            prepared_args = _validate_and_prepare_args(func_name, parsed_args)
            if func_name == "save_lead" and session_id and not prepared_args.get("session_id"):
                prepared_args["session_id"] = session_id
            result = name2func[func_name](**prepared_args)
            content = json.dumps(result, ensure_ascii=False)
        except (ValueError, TypeError, KeyError, sqlite3.Error, OSError) as exc:
            content = f"Error executing '{func_name}': {exc}"

        tool_messages.append(
            {
                "role": "tool",
                "tool_call_id": tool_call_id,
                "content": content,
            }
        )

    return tool_messages
