"""Location Normalization, Matching, and Distance Tier Resolution (logic/locations.py).

Shared deterministic location resolution used by `rules_engine.py` and `pricing_calc.py`:
- Normalizes Hebrew gershayim/geresh variants and common city abbreviations (e.g., פ"ת -> פתח תקווה).
- Evaluates blocked locations using whole-word boundaries (so "חולון" is not blocked by "חול").
- Resolves venues and cities with longest-match priority (so "מודיעין עילית" is not confused with "מודיעין").
- Detects ambiguous venue names (e.g., "גאיה" -> ["גאיה (חדרה)", "גאיה (נס ציונה)"]) instead of guessing.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

_ABBREVIATIONS: dict[str, str] = {
    'פ"ת': "פתח תקווה",
    "פ'ת": "פתח תקווה",
    'ת"א': "תל אביב",
    "ת'א": "תל אביב",
    "תל אביב יפו": "תל אביב",
    "תל אביב-יפו": "תל אביב",
    'ר"ג': "רמת גן",
    "ר'ג": "רמת גן",
    'ב"ש': "באר שבע",
    "ב'ש": "באר שבע",
    'ראשל"צ': "ראשון לציון",
    "ראשל'צ": "ראשון לציון",
    'ב"ב': "בני ברק",
    "ב'ב": "בני ברק",
    'כפ"ס': "כפר סבא",
    "כפ'ס": "כפר סבא",
    'כ"ס': "כפר סבא",
    'הוד"ש': "הוד השרון",
    "הוד'ש": "הוד השרון",
    "י-ם": "ירושלים",
    'י"ם': "ירושלים",
    'ק"ש': "קריית שמונה",
    "קרית שמונה": "קריית שמונה",
    "קרית גת": "קריית גת",
    "קרית מלאכי": "קריית מלאכי",
    "קרית אונו": "קריית אונו",
    "קרית אתא": "קריית אתא",
    "קרית ביאליק": "קריית ביאליק",
    "קרית מוצקין": "קריית מוצקין",
    "קרית ים": "קריית ים",
    'מ"ע': "מודיעין עילית",
    'גב"ש': "גבעת שמואל",
    'ק"ג': "קריית גת",
    'א"ת': "אזור תעשיה",
    "אזור תעשייה": "אזור תעשיה",
}

# Sensible distance categories aligned with seed_data.py:
# 1 = Local / Jerusalem / Shfela / Center (0 NIS)
# 2 = Sharon North / Haifa / North Valleys / Be'er Sheva (800 NIS)
# 3 = Far North / Golan / Deep Negev (1,600 NIS)
KNOWN_CITY_TIERS: dict[str, int] = {
    # Tier 1 (0 NIS)
    "ירושלים": 1,
    "jerusalem": 1,
    "מבשרת ציון": 1,
    "מעלה אדומים": 1,
    "בית שמש": 1,
    "גבעת זאב": 1,
    "גוש עציון": 1,
    "אפרת": 1,
    "מושב אורה": 1,
    "שער בנימין": 1,
    "מעלה החמישה": 1,
    "שורש": 1,
    "מודיעין": 1,
    "מודיעין עילית": 1,
    "מבוא חורון": 1,
    "שילת": 1,
    "פתח תקווה": 1,
    "תל אביב": 1,
    "רמת גן": 1,
    "גבעתיים": 1,
    "בני ברק": 1,
    "גבעת שמואל": 1,
    "קריית אונו": 1,
    "אור יהודה": 1,
    "יהוד": 1,
    "חולון": 1,
    "בת ים": 1,
    "ראשון לציון": 1,
    "נס ציונה": 1,
    "רחובות": 1,
    "יבנה": 1,
    "לוד": 1,
    "רמלה": 1,
    "אשדוד": 1,
    "אשקלון": 1,
    "גדרה": 1,
    "מזכרת בתיה": 1,
    "גבעת ברנר": 1,
    "שוהם": 1,
    "ראש העין": 1,
    "אלעד": 1,
    "כפר סבא": 1,
    "רעננה": 1,
    "הוד השרון": 1,
    "הרצליה": 1,
    "רמת השרון": 1,
    "כפר חבד": 1,
    "כנות": 1,
    "מסמיה": 1,
    "ברכיה": 1,
    "שדה יואב": 1,
    "חפץ חיים": 1,
    "בת עין": 1,
    "פדואל": 1,
    "אריאל": 1,
    # Tier 2 (800 NIS)
    "נתניה": 2,
    "עמק חפר": 2,
    "חדרה": 2,
    "פרדס חנה": 2,
    "פרדס חנה כרכור": 2,
    "כרכור": 2,
    "אור עקיבא": 2,
    "קיסריה": 2,
    "בנימינה": 2,
    "זכרון יעקב": 2,
    "עגור": 2,
    "יקנעם": 2,
    "יקנעם עילית": 2,
    "חיפה": 2,
    "קריית אתא": 2,
    "קריית ביאליק": 2,
    "קריית מוצקין": 2,
    "קריית ים": 2,
    "נשר": 2,
    "טירת כרמל": 2,
    "עמק יזרעאל": 2,
    "עפולה": 2,
    "מגדל העמק": 2,
    "נצרת": 2,
    "נוף הגליל": 2,
    "טבריה": 2,
    "בית שאן": 2,
    "כפר תבור": 2,
    "באר שבע": 2,
    "להבים": 2,
    "מיתר": 2,
    "עומר": 2,
    "נתיבות": 2,
    "שדרות": 2,
    "אופקים": 2,
    "קריית גת": 2,
    "קריית מלאכי": 2,
    "השרון": 2,
    "שרון": 2,
    # Tier 3 (1,600 NIS)
    "נהריה": 3,
    "עכו": 3,
    "כרמיאל": 3,
    "מעלות": 3,
    "מעלות תרשיחא": 3,
    "צפת": 3,
    "ראש פינה": 3,
    "חצור הגלילית": 3,
    "קריית שמונה": 3,
    "מטולה": 3,
    "קצרין": 3,
    "רמת הגולן": 3,
    "דימונה": 3,
    "ערד": 3,
    "ירוחם": 3,
    "ים המלח": 3,
    "עין בוקק": 3,
}

_VENUE_PREFIX_RE = re.compile(
    r"^(?:[בלמה]?-?)?(?:אולמי|אולם|גן אירועים|גני|גן|מתחם|יקב)\s+"
)
_HEBREW_PREP_RE = re.compile(r"^[בלמה]-?")


@dataclass(frozen=True)
class LocationResolution:
    """Result of deterministic location/venue resolution."""

    status: str  # "resolved" | "ambiguous" | "unrecognized"
    distance_category: int | None = None
    matched_name: str | None = None
    candidates: tuple[str, ...] = ()


def normalize_location_text(text: str) -> str:
    """Normalize quotes/gershayim, hyphens, whitespace, and Hebrew city abbreviations."""
    if not text:
        return ""
    s = text.strip()
    # Unify Hebrew gershayim/geresh and smart quotes
    s = (
        s.replace("״", '"')
        .replace("”", '"')
        .replace("“", '"')
        .replace("׳", "'")
        .replace("’", "'")
        .replace("‘", "'")
    )
    # Collapse whitespace
    s = re.sub(r"\s+", " ", s)

    # Expand abbreviations with optional Hebrew single-letter prefix (e.g., בפ"ת -> בפתח תקווה)
    for abbr, full in sorted(_ABBREVIATIONS.items(), key=lambda kv: len(kv[0]), reverse=True):
        pattern = re.compile(
            rf"(?<!\w)([הוובלמכש]?){re.escape(abbr)}(?!\w)",
            flags=re.IGNORECASE,
        )
        s = pattern.sub(lambda m, f=full: f"{m.group(1)}{f}", s)

    # Normalize hyphens between Hebrew words (e.g. "פתח-תקווה" -> "פתח תקווה", keep "י-ם" handled above)
    s = re.sub(r"(?<=[\u0590-\u05FF])-(?=[\u0590-\u05FF])", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _contains_whole_phrase(haystack: str, phrase: str, allow_hebrew_prefix: bool = True) -> bool:
    """Return True if `phrase` appears in `haystack` on word boundaries (optionally with Hebrew prefix)."""
    if not haystack or not phrase:
        return False
    prefix = r"(?:[הוובלמכש]-?)?" if allow_hebrew_prefix else ""
    pattern = re.compile(
        rf"(?<!\w){prefix}{re.escape(phrase)}(?!\w)",
        flags=re.IGNORECASE,
    )
    return bool(pattern.search(haystack))


def is_blocked_location(location: str, blocked_locations: list[str]) -> bool:
    """Return True if `location` matches a blocked location on word boundaries.

    Avoids substring false positives such as blocking 'חולון' because of 'חול'.
    """
    if not location or not location.strip():
        return False
    normalized = normalize_location_text(location).lower()
    for blocked in blocked_locations:
        b_norm = normalize_location_text(str(blocked)).lower()
        if not b_norm:
            continue
        if _contains_whole_phrase(normalized, b_norm, allow_hebrew_prefix=True):
            return True
    return False


def _strip_location_prefixes(text: str) -> str:
    """Strip common venue/preposition prefixes for clean comparison."""
    s = normalize_location_text(text)
    s = _VENUE_PREFIX_RE.sub("", s).strip()
    if len(s) > 2 and s[0] in {"ב", "ל", "מ"} and " " not in s.split()[0]:
        # Only strip single-letter prefix if the remaining word isn't part of a known city/venue itself
        pass
    return s


def _fetch_venues(db_path: Path | None) -> list[tuple[str, str, int]]:
    """Fetch (venue_name, address, distance_category) rows from SQLite."""
    if db_path is None or not db_path.exists():
        return []
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT venue_name, address, distance_category FROM venues")
        rows = cursor.fetchall()
        return [
            (str(v or "").strip(), str(a or "").strip(), int(c or 1))
            for v, a, c in rows
        ]
    except sqlite3.Error:
        return []
    finally:
        if conn is not None:
            conn.close()


def resolve_location(location: str, db_path: Path | None = None) -> LocationResolution:
    """Resolve a location/venue string into a deterministic tier, ambiguity, or unrecognized status."""
    normalized = normalize_location_text(location)
    if not normalized:
        return LocationResolution(status="unrecognized")

    lowered = normalized.lower()
    stripped_venue = _VENUE_PREFIX_RE.sub("", normalized).strip()
    # Also prepare a version with leading Hebrew preposition stripped (e.g., "בחולון" -> "חולון", "בגאיה" -> "גאיה")
    prep_stripped = (
        stripped_venue[1:].strip()
        if len(stripped_venue) >= 3 and stripped_venue[0] in {"ב", "ל", "מ"}
        else stripped_venue
    )
    candidate_queries = []
    for q in (normalized, stripped_venue, prep_stripped):
        if q and q not in candidate_queries:
            candidate_queries.append(q)

    venues = _fetch_venues(db_path)

    # 1. Exact match on venue_name
    for v_name, _addr, cat in venues:
        v_norm = normalize_location_text(v_name).lower()
        if any(q.lower() == v_norm for q in candidate_queries):
            return LocationResolution(status="resolved", distance_category=cat, matched_name=v_name)

    # 2. Match against venue_name (whole-word/phrase, detecting ambiguity like "גאיה")
    venue_matches: list[tuple[str, str, int]] = []
    for v_name, addr, cat in venues:
        v_norm = normalize_location_text(v_name)
        v_base = re.sub(r"\s*\([^)]*\)\s*", " ", v_norm).strip()
        if (
            _contains_whole_phrase(normalized, v_norm)
            or (v_base and len(v_base) >= 2 and _contains_whole_phrase(normalized, v_base))
            or any(len(q) >= 2 and _contains_whole_phrase(v_norm, q, allow_hebrew_prefix=False) for q in candidate_queries)
        ):
            venue_matches.append((v_name, addr, cat))

    if len(venue_matches) == 1:
        v_name, _addr, cat = venue_matches[0]
        return LocationResolution(status="resolved", distance_category=cat, matched_name=v_name)

    if len(venue_matches) > 1:
        # Try disambiguating using address/city mentioned in the same location string (e.g., "גאיה חדרה")
        narrowed = [
            (v_name, addr, cat)
            for v_name, addr, cat in venue_matches
            if addr and _contains_whole_phrase(normalized, normalize_location_text(addr))
        ]
        if len(narrowed) == 1:
            v_name, _addr, cat = narrowed[0]
            return LocationResolution(status="resolved", distance_category=cat, matched_name=v_name)
        # Pick longest exact venue_name match if one strictly contains the query and others don't
        return LocationResolution(
            status="ambiguous",
            candidates=tuple(v_name for v_name, _addr, _cat in venue_matches),
        )

    # 3. Longest-match against venue addresses AND known cities (so "מודיעין עילית" beats "מודיעין")
    city_candidates: list[tuple[int, str, int]] = []
    for _v_name, addr, cat in venues:
        addr_norm = normalize_location_text(addr)
        if addr_norm and _contains_whole_phrase(normalized, addr_norm):
            city_candidates.append((len(addr_norm), addr_norm, cat))

    for city, cat in KNOWN_CITY_TIERS.items():
        city_norm = normalize_location_text(city)
        if _contains_whole_phrase(lowered, city_norm.lower()):
            city_candidates.append((len(city_norm), city_norm, cat))

    if city_candidates:
        # Prefer longest match; if tie, prefer first
        city_candidates.sort(key=lambda item: item[0], reverse=True)
        _length, matched_city, cat = city_candidates[0]
        return LocationResolution(status="resolved", distance_category=cat, matched_name=matched_city)

    return LocationResolution(status="unrecognized")
