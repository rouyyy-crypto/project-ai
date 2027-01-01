"""Rules Engine Module (logic/rules_engine.py).

Core Responsibility:
--------------------
Deterministic availability verification and business rule threshold evaluation.
This module strictly decouples business validation from Generative AI logic.

Functions:
----------
1. `check_availability_and_rules(date, location=None, guests_count=None, event_type=None)`
   - Checks if date is booked in the local SQLite database (`booked_dates` table).
   - Validates threshold constraints if optional parameters are provided.
   - Conforms to Section 8.1 of DESIGN.md and supports Scenario 1 (date-only check).
2. `check_date_availability(date)`
   - Lightweight helper returning True if available, False if already booked.
"""

import json
import re
import sqlite3
from datetime import date as dt_date
from datetime import datetime
from pathlib import Path
from typing import Any

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Python date.weekday(): 0=Monday .. 6=Sunday
HEBREW_WEEKDAYS: tuple[str, ...] = (
    "יום שני",
    "יום שלישי",
    "יום רביעי",
    "יום חמישי",
    "יום שישי",
    "שבת",
    "יום ראשון",
)


def validate_iso_date(date: str) -> str:
    """Validate strict YYYY-MM-DD format and verify it is a real calendar date."""
    if not isinstance(date, str) or not _ISO_DATE_RE.match(date.strip()):
        raise ValueError(
            f"פורמט תאריך לא תקין: '{date}'. נדרש YYYY-MM-DD (למשל '2027-07-15')."
        )
    cleaned = date.strip()
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"תאריך לא קיים בלוח השנה: '{cleaned}'.") from exc
    return cleaned


def get_hebrew_weekday(date: str) -> str:
    """Return the deterministic Hebrew weekday name for a YYYY-MM-DD date."""
    parsed = datetime.strptime(validate_iso_date(date), "%Y-%m-%d").date()
    return HEBREW_WEEKDAYS[parsed.weekday()]

from logic.locations import is_blocked_location, resolve_location


def _get_db_path(custom_path: str | None = None) -> Path:
    """Resolve database path relative to project root or use custom path."""
    if custom_path:
        return Path(custom_path)
    # Default: band_data.db in data/ directory
    data_db = Path(__file__).resolve().parent.parent / "data" / "band_data.db"
    if data_db.exists():
        return data_db
    # Fallback to data/band_data.db relative path
    return data_db


def _get_config_path() -> Path:
    """Resolve rules_config.json path."""
    return Path(__file__).resolve().parent / "rules_config.json"


def check_date_availability(date: str, db_path: str | None = None) -> bool:
    """Check if a specific date (YYYY-MM-DD) is free in the database.

    Returns True if available, False if already booked.
    """
    resolved_db = _get_db_path(db_path)
    if not resolved_db.exists():
        # Fallback safe check if DB file is not yet initialized
        return True

    try:
        conn = sqlite3.connect(resolved_db)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT 1 FROM booked_dates WHERE event_date = ? LIMIT 1",
            (date.strip(),),
        )
        row = cursor.fetchone()
        conn.close()
        return row is None
    except sqlite3.Error:
        return True


def _is_location_recognized(
    location: str,
    home_base_locations: list[str],
    db_path: str | None = None,
) -> bool:
    """Return True if location matches a home base or a known venue/city."""
    cleaned = location.strip()
    lowered = cleaned.lower()
    if any(home.lower() in lowered for home in home_base_locations):
        return True
    resolved_db = _get_db_path(db_path)
    return resolve_location(cleaned, resolved_db).status == "resolved"


def check_availability_and_rules(
    date: str,
    location: str | None = None,
    guests_count: int | None = None,
    event_type: str | None = None,
    budget: float | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """Verify calendar availability, date sanity, distance/location rules, and thresholds."""
    # Load thresholds from config if available
    config_path = _get_config_path()
    thresholds: dict[str, Any] = {}
    if config_path.exists():
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                thresholds = data.get("thresholds", {})
        except (json.JSONDecodeError, OSError):
            thresholds = {}

    # 0. Date sanity checks (strict YYYY-MM-DD, past date & >6 months confirmation)
    try:
        cleaned_date = validate_iso_date(date)
        parsed_date = datetime.strptime(cleaned_date, "%Y-%m-%d").date()
        weekday_he = HEBREW_WEEKDAYS[parsed_date.weekday()]
    except ValueError as exc:
        return {
            "is_valid": False,
            "disqualification_reason": str(exc),
        }

    today = dt_date.today()
    if parsed_date < today:
        return {
            "is_valid": False,
            "weekday_he": weekday_he,
            "disqualification_reason": "התאריך המבוקש כבר עבר ולא ניתן לקבוע אליו אירוע.",
        }

    confirm_days = int(thresholds.get("date_confirmation_days", 180))
    date_confirmation_needed = (parsed_date - today).days > confirm_days
    date_confirmation_note = (
        "התאריך המבוקש רחוק ביותר מ-6 חודשים מהיום — יש לוודא מול הלקוח שאכן התכוון לתאריך זה."
        if date_confirmation_needed
        else None
    )

    # 1. Calendar availability check (Mandatory gate)
    if not check_date_availability(cleaned_date, db_path=db_path):
        return {
            "is_valid": False,
            "weekday_he": weekday_he,
            "disqualification_reason": "Requested date is already booked.",
        }

    min_guests = thresholds.get("min_guests", 50)
    max_guests = thresholds.get("max_guests", 1500)
    min_budget = float(thresholds.get("min_budget", 4000.0))
    supported_types = thresholds.get("supported_event_types", [])
    home_base_locations = thresholds.get("home_base_locations", ["ירושלים", "jerusalem"])
    blocked_locations = thresholds.get(
        "blocked_locations",
        ["חו\"ל", "חול", "abroad", "אילת", "eilat", "מצפה רמון", "mitzpe ramon"],
    )

    # 2. Location & geographic distance boundary checks (if provided)
    if location and location.strip():
        if is_blocked_location(location, blocked_locations):
            return {
                "is_valid": False,
                "requires_manager_escalation": True,
                "disqualification_reason": (
                    "אירועים בחו\"ל או דרומה ממצפה רמון (כולל אילת והערבה) דורשים שיחה וטיפול ישיר "
                    "מול מנהל הלהקה — אין לסוכן הרשאה לתמחר אירועים באזורים אלו."
                ),
            }
        loc_lower = location.strip().lower()
        if not any(home.lower() in loc_lower for home in home_base_locations):
            loc_res = resolve_location(location, _get_db_path(db_path))
            if loc_res.status == "ambiguous":
                return {
                    "is_valid": False,
                    "is_ambiguous": True,
                    "location_candidates": list(loc_res.candidates),
                    "disqualification_reason": (
                        f"המיקום '{location.strip()}' תואם ליותר מאולם אחד "
                        f"({', '.join(loc_res.candidates)}). יש לברר מול הלקוח לאיזה אולם בדיוק הכוונה."
                    ),
                }
            if loc_res.status != "resolved":
                return {
                    "is_valid": False,
                    "requires_manager_escalation": True,
                    "disqualification_reason": (
                        f"המיקום '{location.strip()}' אינו מופיע ברשימת הערים והאולמות המוכרים במערכת — "
                        "יש להעביר את הפנייה לטיפול ישיר של מנהל הלהקה."
                    ),
                }

    # 3. Minimum budget check (if provided)
    if budget is not None and float(budget) < min_budget:
        return {
            "is_valid": False,
            "disqualification_reason": (
                f"תקציב של {float(budget):,.0f} ₪ נמוך מהמינימום האפשרי ({min_budget:,.0f} ₪ "
                "עבור חבילת כיסא כלה וחופה בלבד)."
            ),
        }

    # 4. Guest count threshold check (if provided)
    if guests_count is not None:
        if guests_count < min_guests:
            return {
                "is_valid": False,
                "disqualification_reason": f"Guest count ({guests_count}) is below minimum threshold of {min_guests}.",
            }
        if guests_count > max_guests:
            return {
                "is_valid": False,
                "disqualification_reason": f"Guest count ({guests_count}) exceeds maximum supported threshold of {max_guests}.",
            }

    # 5. Event type verification (if provided)
    if event_type and supported_types:
        normalized_event = event_type.strip().lower()
        normalized_supported = [t.lower() for t in supported_types]
        if not any(t in normalized_event or normalized_event in t for t in normalized_supported):
            return {
                "is_valid": False,
                "disqualification_reason": f"Event type '{event_type}' is not supported.",
            }

    result: dict[str, Any] = {
        "is_valid": True,
        "weekday_he": weekday_he,
        "disqualification_reason": None,
    }
    if date_confirmation_needed:
        result["date_confirmation_needed"] = True
        result["date_confirmation_note"] = date_confirmation_note
    return result
