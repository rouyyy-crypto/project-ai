"""Pricing Calculation Module (logic/pricing_calc.py).

Core Responsibility:
--------------------
Pure mathematical, deterministic price calculations backed by `rules_config.json`
and the local SQLite database (`musicians` and `venues` tables).
Eliminates LLM hallucinations by calculating quotes strictly via code and data.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from logic.database import get_db_path
from logic.locations import resolve_location

_DEFAULT_PRICING_CONFIG: dict[str, Any] = {
    "base_rate_per_musician": 1200.0,
    "management_fee": 2100.0,
    "sound_total_fee": 3000.0,
    "chuppah_only_base_price": 4000.0,
    "chuppah_only_musician_deduction": 900.0,
    "dj_addon_fee": 2000.0,
    "soundman_overtime_per_half_hour": 300.0,
    "band_overtime_per_half_hour": 100.0,
    "travel_tiers": {
        "tier_1_local": 0.0,
        "tier_2_central": 800.0,
        "tier_3_remote": 1600.0,
    },
    "seasonal_adjustments": {
        "peak_multiplier": 1.05,
        "winter_discount_multiplier": 0.90,
        "standard_multiplier": 1.00,
        "peak_months": [3, 4, 8, 9],
        "winter_months": [11, 12, 1, 2],
        "standard_months": [5, 6, 7, 10],
    },
    "customer_range_min_offset": 700.0,
    "customer_range_max_offset": 500.0,
}

_HOME_BASE_LOCATIONS = {"ירושלים", "jerusalem"}

SUPPORTED_WEDDING_FORMATS = (
    "full_wedding",
    "one_round",
    "chuppah_only",
    "one_round_with_dj",
    "two_rounds_with_dj",
)

_WEDDING_FORMAT_ALIASES: dict[str, str] = {
    "full_wedding": "full_wedding",
    "full": "full_wedding",
    "חתונה מלאה": "full_wedding",
    "שני סבבים": "full_wedding",
    "two_rounds": "full_wedding",
    "2_rounds": "full_wedding",
    "one_round": "one_round",
    "סבב אחד": "one_round",
    "1_round": "one_round",
    "chuppah_only": "chuppah_only",
    "chuppah": "chuppah_only",
    "רק כיסא כלה וחופה": "chuppah_only",
    "רק כסא כלה וחופה": "chuppah_only",
    "כיסא כלה וחופה": "chuppah_only",
    "כסא כלה וחופה": "chuppah_only",
    "חופה בלבד": "chuppah_only",
    "one_round_with_dj": "one_round_with_dj",
    "1_round_dj": "one_round_with_dj",
    "סבב אחד + dj": "one_round_with_dj",
    "סבב אחד ו-dj": "one_round_with_dj",
    "סבב אחד ודיג'יי": "one_round_with_dj",
    "two_rounds_with_dj": "two_rounds_with_dj",
    "2_rounds_dj": "two_rounds_with_dj",
    "שני סבבים + dj": "two_rounds_with_dj",
    "2 סבבים + dj": "two_rounds_with_dj",
    "שני סבבים ו-dj": "two_rounds_with_dj",
    "שני סבבים ודיג'יי": "two_rounds_with_dj",
}


def normalize_wedding_format(wedding_format: str | None) -> str:
    """Normalize wedding format string or Hebrew alias into a canonical format key."""
    if wedding_format is None or not str(wedding_format).strip():
        return "full_wedding"
    cleaned = str(wedding_format).strip().lower()
    canonical = _WEDDING_FORMAT_ALIASES.get(cleaned)
    if canonical is None:
        raise ValueError(
            f"Unsupported wedding_format '{wedding_format}'. "
            f"Expected one of: {', '.join(SUPPORTED_WEDDING_FORMATS)}."
        )
    return canonical


def _get_config_path() -> Path:
    """Resolve rules_config.json path."""
    return Path(__file__).resolve().parent / "rules_config.json"


def load_pricing_config() -> dict[str, Any]:
    """Load the pricing section from rules_config.json with safe defaults."""
    config = dict(_DEFAULT_PRICING_CONFIG)
    config_path = _get_config_path()
    if config_path.is_file():
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            pricing_section = raw.get("pricing")
            if isinstance(pricing_section, dict):
                config.update(pricing_section)
        except (json.JSONDecodeError, OSError):
            pass
    return config


_load_pricing_config = load_pricing_config


def _load_thresholds_config() -> dict[str, Any]:
    """Load the thresholds section from rules_config.json with safe defaults."""
    defaults: dict[str, Any] = {
        "min_band_size": 5,
        "chuppah_only_min_band_size": 3,
    }
    config_path = _get_config_path()
    if config_path.is_file():
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            thresholds_section = raw.get("thresholds")
            if isinstance(thresholds_section, dict):
                defaults.update(thresholds_section)
        except (json.JSONDecodeError, OSError):
            pass
    return defaults


def _normalize_requested_musicians(
    requested_musicians: list[str] | str | None,
) -> list[str]:
    """Normalize optional requested musician names into a deduplicated-checked list."""
    if not requested_musicians:
        return []
    if isinstance(requested_musicians, str):
        raw_items = requested_musicians.split(",")
    else:
        raw_items = list(requested_musicians)

    cleaned_items: list[str] = []
    seen_lower: set[str] = set()
    for item in raw_items:
        if not isinstance(item, str) or not item.strip():
            continue
        cleaned = item.strip()
        key = cleaned.lower()
        if key in seen_lower:
            raise ValueError(
                f"הנגן '{cleaned}' נבחר יותר מפעם אחת. יש לבחור כל נגן פעם אחת בלבד."
            )
        seen_lower.add(key)
        cleaned_items.append(cleaned)
    return cleaned_items


def _fetch_requested_musician_rates(
    names: list[str],
    fallback_rate: float,
    resolved_db: Path,
) -> tuple[list[float], list[str]]:
    """Fetch individual musician rates from SQLite, excluding soundmen and duplicate DB matches."""
    if not names:
        return [], []

    notes: list[str] = []
    special_rates: list[float] = []
    seen_ids: set[int] = set()
    db_available = resolved_db.exists()

    conn: sqlite3.Connection | None = None
    try:
        if db_available:
            conn = sqlite3.connect(resolved_db)
        for name in names:
            rate: float | None = None
            if conn is not None:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT id_musician, name, instrument, rate FROM musicians "
                    "WHERE TRIM(name) = ? AND instrument != 'סאונדמן' LIMIT 1",
                    (name,),
                )
                row = cursor.fetchone()
                if row is None:
                    cursor.execute(
                        "SELECT id_musician, name, instrument, rate FROM musicians "
                        "WHERE name LIKE ? AND instrument != 'סאונדמן' ORDER BY id_musician LIMIT 1",
                        (f"%{name}%",),
                    )
                    row = cursor.fetchone()

                if row is None:
                    # Check if the requested person is actually a soundman (not a band musician)
                    cursor.execute(
                        "SELECT name FROM musicians WHERE (TRIM(name) = ? OR name LIKE ?) "
                        "AND instrument = 'סאונדמן' LIMIT 1",
                        (name, f"%{name}%"),
                    )
                    soundman_row = cursor.fetchone()
                    if soundman_row is not None:
                        raise ValueError(
                            f"'{soundman_row[0]}' מוגדר כסאונדמן ולא כנגן בהרכב. "
                            "ניתן לבקש סאונדמן ספציפי בהערות ההפקה, אך לא כנגן במניין חברי הלהקה."
                        )
                else:
                    musician_id, matched_name, _instrument, matched_rate = row
                    if musician_id in seen_ids:
                        raise ValueError(
                            f"הנגן '{matched_name}' נבחר יותר מפעם אחת (שם כפול). יש לבחור כל נגן פעם אחת בלבד."
                        )
                    seen_ids.add(int(musician_id))
                    rate = float(matched_rate)

            if rate is None:
                special_rates.append(fallback_rate)
                notes.append(
                    f"הנגן '{name}' לא נמצא במסד הנתונים, ולכן חושב לפי תעריף הבסיס ({fallback_rate:,.0f} ₪)."
                )
            else:
                special_rates.append(rate)
    except sqlite3.Error:
        remaining = len(names) - len(special_rates)
        special_rates.extend([fallback_rate] * max(0, remaining))
        notes.append("שגיאה בגישה לטבלת הנגנים; הנגנים המבוקשים חושבו לפי תעריף בסיס.")
    finally:
        if conn is not None:
            conn.close()

    return special_rates, notes


def _lookup_musicians_cost(
    band_size: int,
    base_rate: float,
    requested_musicians: list[str] | str | None,
    resolved_db: Path,
) -> tuple[float, list[str]]:
    """Calculate total musician cost, replacing base slots with specific DB rates when requested."""
    names = _normalize_requested_musicians(requested_musicians)
    if len(names) > band_size:
        raise ValueError(
            f"Requested {len(names)} specific musicians, which exceeds band_size ({band_size})."
        )

    if not names:
        return float(band_size) * base_rate, []

    special_rates, notes = _fetch_requested_musician_rates(names, base_rate, resolved_db)
    standard_slots = band_size - len(names)
    total_cost = (float(standard_slots) * base_rate) + sum(special_rates)
    return total_cost, notes


def _lookup_travel_surcharge(
    location: str,
    travel_tiers: dict[str, Any],
    resolved_db: Path,
) -> tuple[float, bool, str | None]:
    """Resolve travel surcharge from venues table and known cities; raise on ambiguity."""
    tier_map = {
        1: float(travel_tiers.get("tier_1_local", 0.0)),
        2: float(travel_tiers.get("tier_2_central", 800.0)),
        3: float(travel_tiers.get("tier_3_remote", 1600.0)),
    }
    cleaned = location.strip()
    lowered = cleaned.lower()

    if any(home in lowered for home in _HOME_BASE_LOCATIONS):
        return tier_map[1], True, None

    res = resolve_location(cleaned, resolved_db)
    if res.status == "ambiguous":
        raise ValueError(
            f"המיקום '{cleaned}' דו-משמעי ותואם למספר אולמות: {', '.join(res.candidates)}. "
            "יש לברר מול הלקוח לאיזה אולם בדיוק הכוונה לפני חישוב הצעת המחיר."
        )
    if res.status == "resolved":
        return tier_map.get(int(res.distance_category or 1), 0.0), True, None

    note = (
        f"מיקום האולם '{cleaned}' לא זוהה במאגר האולמות — המחיר חושב ללא תוספת מרחק, "
        "ובאם האולם רחוק מהאזורים הרגילים תהיה עלות נוספת של תוספת מרחק."
    )
    return 0.0, False, note


def _get_seasonal_multiplier(date_str: str, seasonal_cfg: dict[str, Any]) -> float:
    """Return the seasonal multiplier for the event month."""
    parsed = datetime.strptime(date_str.strip(), "%Y-%m-%d")
    month = parsed.month

    peak_months = set(seasonal_cfg.get("peak_months", [3, 4, 8, 9]))
    winter_months = set(seasonal_cfg.get("winter_months", [11, 12, 1, 2]))

    if month in peak_months:
        return float(seasonal_cfg.get("peak_multiplier", 1.05))
    if month in winter_months:
        return float(seasonal_cfg.get("winter_discount_multiplier", 0.90))
    return float(seasonal_cfg.get("standard_multiplier", 1.00))


def calculate_quote(
    date: str,
    location: str,
    guests_count: int,
    musical_style: str,
    band_size: int,
    sound_required: bool,
    requested_musicians: list[str] | str | None = None,
    wedding_format: str = "full_wedding",
    dj_overtime_half_hours: int = 0,
    band_overtime_half_hours: int = 0,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Calculate deterministic customer price range and exact manager cost breakdown."""
    if not isinstance(date, str) or not date.strip():
        raise ValueError("date must be a non-empty YYYY-MM-DD string.")
    if not isinstance(location, str) or not location.strip():
        raise ValueError("location must be a non-empty city or venue name.")
    if isinstance(guests_count, bool) or not isinstance(guests_count, int) or guests_count <= 0:
        raise ValueError("guests_count must be a positive integer.")
    if not isinstance(musical_style, str) or not musical_style.strip():
        raise ValueError("musical_style must be a non-empty string.")
    if isinstance(band_size, bool) or not isinstance(band_size, int) or band_size <= 0:
        raise ValueError("band_size must be a positive integer.")
    if not isinstance(sound_required, bool):
        raise TypeError("sound_required must be a boolean.")
    if isinstance(dj_overtime_half_hours, bool) or not isinstance(dj_overtime_half_hours, int) or dj_overtime_half_hours < 0:
        raise ValueError("dj_overtime_half_hours must be a non-negative integer.")
    if isinstance(band_overtime_half_hours, bool) or not isinstance(band_overtime_half_hours, int) or band_overtime_half_hours < 0:
        raise ValueError("band_overtime_half_hours must be a non-negative integer.")

    normalized_format = normalize_wedding_format(wedding_format)
    thresholds = _load_thresholds_config()
    min_band_size = int(thresholds.get("min_band_size", 5))
    chuppah_min_band_size = int(thresholds.get("chuppah_only_min_band_size", 3))

    if normalized_format == "chuppah_only":
        if band_size < chuppah_min_band_size:
            raise ValueError(
                f"גודל הרכב מינימלי לחופת כיסא כלה הוא {chuppah_min_band_size} נגנים (הוזן: {band_size})."
            )
    else:
        if band_size < min_band_size:
            raise ValueError(
                f"גודל הרכב מינימלי ללהקה באירוע הוא {min_band_size} נגנים כולל הזמר (הוזן: {band_size})."
            )

    config = _load_pricing_config()
    resolved_db = get_db_path(db_path)

    travel_tiers = config.get("travel_tiers", {})
    travel_surcharge, location_recognized, location_note = _lookup_travel_surcharge(
        location=location,
        travel_tiers=travel_tiers,
        resolved_db=resolved_db,
    )

    if normalized_format == "chuppah_only":
        package_base = float(config.get("chuppah_only_base_price", 4000.0))
        deduction = float(config.get("chuppah_only_musician_deduction", 900.0))
        base_rate = float(config.get("base_rate_per_musician", 1200.0))
        names = _normalize_requested_musicians(requested_musicians)
        if len(names) > band_size:
            raise ValueError(
                f"Requested {len(names)} specific musicians for chuppah_only, which exceeds band_size ({band_size})."
            )
        package_names = names[:chuppah_min_band_size]
        extra_names = names[chuppah_min_band_size:]
        package_rates, notes = _fetch_requested_musician_rates(package_names, deduction, resolved_db)
        extra_rates, extra_notes = _fetch_requested_musician_rates(extra_names, base_rate, resolved_db)
        notes.extend(extra_notes)
        if location_note:
            notes.append(location_note)

        extra_unnamed_slots = max(0, (band_size - chuppah_min_band_size) - len(extra_names))
        base_musicians_cost = round(
            package_base
            - (len(package_names) * deduction)
            + sum(package_rates)
            + sum(extra_rates)
            + (float(extra_unnamed_slots) * base_rate),
            2,
        )
        management_fee = 0.0
        sound_equipment_cost = 0.0
        seasonal_adjustment = 0.0
        dj_addon_cost = 0.0
        soundman_overtime_cost = 0.0
        band_overtime_cost = 0.0
        if band_overtime_half_hours > 0:
            notes.append("שעות נוספות להקה אינן חלות על פורמט כיסא כלה וחופה בלבד.")
        total_exact_price = round(base_musicians_cost + travel_surcharge, 2)
        min_price = total_exact_price
        max_price = total_exact_price
        is_exact_package = True
    else:
        base_rate = float(config.get("base_rate_per_musician", 1200.0))
        management_fee = float(config.get("management_fee", 2100.0))
        sound_total_fee = float(config.get("sound_total_fee", 3000.0))
        seasonal_cfg = config.get("seasonal_adjustments", {})

        base_musicians_cost, notes = _lookup_musicians_cost(
            band_size=band_size,
            base_rate=base_rate,
            requested_musicians=requested_musicians,
            resolved_db=resolved_db,
        )
        if location_note:
            notes.append(location_note)

        sound_equipment_cost = sound_total_fee if sound_required else 0.0
        subtotal = base_musicians_cost + management_fee + travel_surcharge + sound_equipment_cost
        multiplier = _get_seasonal_multiplier(date, seasonal_cfg)
        seasonal_adjustment = round(subtotal * (multiplier - 1.0), 2)

        dj_addon_cost = (
            float(config.get("dj_addon_fee", 2000.0))
            if normalized_format in {"one_round_with_dj", "two_rounds_with_dj"}
            else 0.0
        )
        soundman_overtime_cost = (
            float(dj_overtime_half_hours) * float(config.get("soundman_overtime_per_half_hour", 300.0))
            if normalized_format in {"one_round_with_dj", "two_rounds_with_dj"}
            else 0.0
        )
        band_overtime_cost = (
            float(band_overtime_half_hours)
            * float(band_size)
            * float(config.get("band_overtime_per_half_hour", 100.0))
        )

        total_exact_price = round(
            subtotal + seasonal_adjustment + dj_addon_cost + soundman_overtime_cost + band_overtime_cost,
            2,
        )
        min_offset = float(config.get("customer_range_min_offset", 700.0))
        max_offset = float(config.get("customer_range_max_offset", 500.0))
        min_price = round(max(0.0, total_exact_price - min_offset), 2)
        max_price = round(total_exact_price + max_offset, 2)
        is_exact_package = False

    result: dict[str, Any] = {
        "wedding_format": normalized_format,
        "is_exact_package": is_exact_package,
        "customer_price_range": {
            "min_price": min_price,
            "max_price": max_price,
        },
        "manager_exact_breakdown": {
            "base_musicians_cost": round(base_musicians_cost, 2),
            "management_fee": round(management_fee, 2),
            "travel_surcharge": round(travel_surcharge, 2),
            "sound_equipment_cost": round(sound_equipment_cost, 2),
            "seasonal_adjustment": seasonal_adjustment,
            "dj_addon_cost": round(dj_addon_cost, 2),
            "soundman_overtime_cost": round(soundman_overtime_cost, 2),
            "band_overtime_cost": round(band_overtime_cost, 2),
            "total_exact_price": total_exact_price,
        },
        "location_recognized": location_recognized,
    }
    if notes:
        result["pricing_notes"] = notes

    return result
