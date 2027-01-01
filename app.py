"""Wedding Band Hybrid AI Booking Agent — Gradio UI Entry Point (app.py).

Routes:
-------
- `/`         Direct shareable Customer Chat link (WhatsApp-style RTL interface + quick-reply starters).
- `/manager`  Dedicated Band Manager CRM Dashboard (KPI cards, status filters, lead inspector, status actions).
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import os
import re
import threading
import uuid
from pathlib import Path
from typing import Any

import gradio as gr

from logic.database import (
    STATUS_CANCELLED,
    STATUS_CLOSED,
    STATUS_IN_PROGRESS,
    STATUS_READY,
    add_booked_date,
    add_musician,
    add_venue,
    delete_booked_date,
    delete_lead,
    delete_musician,
    delete_venue,
    get_booked_date_conflict,
    get_lead_by_id,
    get_lead_statistics,
    get_leads,
    get_venues,
    init_db,
    list_booked_dates,
    list_musicians,
    list_venues,
    load_pricing_config,
    load_thresholds_config,
    save_lead,
    save_pricing_config,
    save_thresholds_config,
    update_booked_date,
    update_lead_details,
    update_lead_status,
    update_lead_transcript,
    update_musician,
    update_musician_rate,
    update_venue,
    upsert_in_progress_lead,
)
from logic.locations import KNOWN_CITY_TIERS, normalize_location_text
from logic.rules_engine import check_availability_and_rules, validate_iso_date

logger = logging.getLogger(__name__)

WEDDING_FORMAT_CHOICES: list[tuple[str, str]] = [
    ("לא צוין", ""),
    ("חתונה מלאה (שני סבבים)", "full_wedding"),
    ("סבב אחד", "one_round"),
    ("כיסא כלה וחופה בלבד", "chuppah_only"),
    ("סבב אחד + DJ", "one_round_with_dj"),
    ("שני סבבים + DJ", "two_rounds_with_dj"),
]
WEDDING_FORMAT_LABELS: dict[str, str] = {val: label for label, val in WEDDING_FORMAT_CHOICES if val}

DATA_DIR = Path(__file__).resolve().parent / "data"
RULES_CONFIG_PATH = Path(__file__).resolve().parent / "logic" / "rules_config.json"

INITIAL_BOT_MESSAGE = (
    "שלום וברוכים הבאים! 🎶 אני העוזר הדיגיטלי של להקת האירועים שלנו.\n"
    "אפשר לכתוב לי כאן בחופשיות כמו בוואטסאפ, או להתחיל בלחיצה על אחת האפשרויות המהירות למטה "
    "כדי שנוכל לבדוק זמינות, לענות על שאלות טכניות/רפרטואר או להעריך טווח מחיר לאירוע שלכם."
)

QUICK_START_OPTIONS: list[tuple[str, str]] = [
    ("💍 חתונה", "מדובר בחתונה, נשמח לבדוק פרטים והצעה ראשונית."),
    ("💑 השארת שם הזוג וטלפון", "נשמח להשאיר את שמות הזוג ופרטי קשר לחזרה."),
    ("🎉 בר/בת מצווה או אירוע חברה", "מדובר באירוע בר מצווה / אירוע חברה, מה האפשרויות?"),
    ("🔊 הגברה ומפרט טכני", "האם אתם עושים הגברה גם בכסא כלה וגם בחופה בנוסף לבמה המרכזית?"),
    ("🎵 שיר חופה מיוחד ורפרטואר", "האם אתם מכינים עיבודים מיוחדים לשיר כניסת כלה לחופה?"),
    (
        "🎻 מעוניין לשמוע על טווח נגנים אפשרי",
        "מעוניין לשמוע על טווח נגנים אפשרי — אילו גדלי הרכבים ואפשרויות קיימות אצלכם?",
    ),
]

FILTER_CHOICES: list[tuple[str, str]] = [
    ("הכל", "הכל"),
    ("בתהליך", STATUS_IN_PROGRESS),
    ("מוכנות (ממתינות לאישור)", STATUS_READY),
    ("סגורות", STATUS_CLOSED),
    ("מבוטלות", STATUS_CANCELLED),
]

APP_CSS = """
.gradio-container {
    direction: rtl;
    text-align: center;
    font-family: 'Segoe UI', Tahoma, Arial, sans-serif;
    max-width: 1200px !important;
    margin: 0 auto !important;
}

.gradio-container h1,
.gradio-container h2,
.gradio-container h3,
.gradio-container p,
.gradio-container label,
.gradio-container span[data-testid="block-info"],
.gradio-container .prose,
.gradio-container .markdown-text,
.gradio-container input,
.gradio-container textarea,
.gradio-container select {
    text-align: center !important;
}

.gradio-container .wrap,
.gradio-container .gr-form,
.gradio-container fieldset,
.gradio-container [role="radiogroup"] {
    justify-content: center !important;
    text-align: center !important;
}

/* WhatsApp-style Customer Chat (fixed-height viewport layout) */
.gradio-container:has(.wa-shell) {
    padding: 4px 12px !important;
}

.gradio-container:has(.wa-shell) footer {
    display: none !important;
}

.wa-shell {
    width: 100% !important;
    max-width: 720px !important;
    margin: 0 auto !important;
    display: flex !important;
    flex-direction: column !important;
    gap: 0 !important;
    border-radius: 16px;
    overflow: hidden;
    box-shadow: 0 8px 28px rgba(0, 0, 0, 0.08);
    border: 1px solid #d9e2dc;
    background: #efeae2;
    text-align: center;
}

.wa-header {
    flex: 0 0 auto !important;
    background: linear-gradient(135deg, #075e54, #128c7e);
    color: #ffffff !important;
    padding: 8px 16px;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    text-align: center;
    gap: 2px;
}

.wa-header,
.wa-header * {
    color: #ffffff !important;
}

.wa-header-title {
    font-size: 1.2rem;
    font-weight: 700;
    margin: 0;
    color: #ffffff !important;
}

.wa-header-sub {
    font-size: 0.86rem;
    opacity: 0.94;
    margin-top: 2px;
    color: #e6fffa !important;
}

.wa-online-pill {
    background: rgba(255, 255, 255, 0.2);
    padding: 4px 12px;
    border-radius: 999px;
    font-size: 0.8rem;
    white-space: nowrap;
    color: #ffffff !important;
}

.wa-chatbot {
    background: #efeae2 !important;
    border: none !important;
    text-align: center !important;
}

.wa-chatbot .message,
.wa-chatbot .message p,
.wa-chatbot .message li {
    text-align: center !important;
}

.wa-chatbot .message ul {
    list-style: none;
    padding: 0;
}

.wa-quick-strip {
    flex: 0 0 auto !important;
    flex-grow: 0 !important;
    height: auto !important;
    min-height: 0 !important;
    padding: 4px 10px !important;
    gap: 0 !important;
    background: #f7f5f0;
    border-top: 1px solid #e3ded5;
    text-align: center;
}

.wa-quick-strip > .gr-row,
.wa-quick-strip .gr-row {
    flex: 0 0 auto !important;
    min-height: 0 !important;
    margin: 0 !important;
    padding: 0 !important;
    justify-content: center !important;
}

.wa-quick-toggle-wrap {
    display: flex !important;
    justify-content: center !important;
    align-items: center !important;
}

button.wa-quick-toggle-btn,
.wa-quick-toggle-btn button {
    width: auto !important;
    min-width: 0 !important;
    flex: 0 0 auto !important;
    border-radius: 999px !important;
    font-size: 0.78rem !important;
    font-weight: 600 !important;
    padding: 4px 14px !important;
    min-height: 28px !important;
    line-height: 1.2 !important;
    background: #ffffff !important;
    border: 1px solid #cde0d8 !important;
    color: #075e54 !important;
    margin: 0 auto !important;
}

button.wa-quick-toggle-btn:hover,
.wa-quick-toggle-btn button:hover {
    background: #e7f6f1 !important;
    border-color: #128c7e !important;
}

.wa-quick-options-row {
    margin-top: 6px !important;
    flex-wrap: wrap !important;
    gap: 6px !important;
    justify-content: center !important;
}

.wa-quick-btn button {
    border-radius: 999px !important;
    font-size: 0.84rem !important;
    padding: 6px 12px !important;
    background: #ffffff !important;
    border: 1px solid #cde0d8 !important;
    color: #075e54 !important;
    text-align: center !important;
}

.wa-quick-btn button:hover {
    background: #e7f6f1 !important;
    border-color: #128c7e !important;
}

.wa-calendar-row {
    direction: rtl !important;
    background: #ffffff;
    border: 1px solid #cde0d8;
    border-radius: 12px;
    padding: 8px 12px !important;
    margin-top: 8px !important;
    align-items: center !important;
    justify-content: center !important;
    gap: 10px !important;
}

.wa-input-bar {
    flex: 0 0 auto !important;
    flex-grow: 0 !important;
    min-height: 0 !important;
    background: #f0f2f5;
    padding: 6px 10px 8px 10px;
    border-top: 1px solid #dde2e5;
    justify-content: center !important;
    align-items: center !important;
}

/* Send button: text on top, left-pointing send icon underneath */
button.wa-send-btn,
.wa-send-btn button {
    display: flex !important;
    flex-direction: column !important;
    align-items: center !important;
    justify-content: center !important;
    gap: 4px !important;
    padding: 7px 14px !important;
    line-height: 1.15 !important;
    min-height: 52px !important;
}

button.wa-send-btn::after,
.wa-send-btn button::after {
    content: "";
    display: block;
    width: 16px;
    height: 16px;
    flex-shrink: 0;
    background-color: #ffffff;
    -webkit-mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath d='M2 12L21 3L16 12L21 21Z'/%3E%3C/svg%3E") no-repeat center / contain;
    mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath d='M2 12L21 3L16 12L21 21Z'/%3E%3C/svg%3E") no-repeat center / contain;
}

button.wa-reset-btn,
.wa-reset-btn button {
    white-space: nowrap !important;
    min-height: 52px !important;
}

/* Manager Dashboard */
.mgr-page {
    direction: rtl !important;
    width: 100% !important;
}

.mgr-header-wrap {
    width: 100% !important;
}

.mgr-header {
    width: 100%;
    box-sizing: border-box;
    background: linear-gradient(135deg, #0f172a 0%, #1e3a5f 55%, #1e293b 100%);
    color: #ffffff !important;
    padding: 18px 24px;
    border-radius: 16px;
    border: 1px solid rgba(148, 163, 184, 0.35);
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.14);
    display: flex;
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    gap: 20px;
    margin-bottom: 12px;
    direction: rtl;
}

.mgr-icon-badge {
    flex: 0 0 auto;
    width: 52px;
    height: 52px;
    border-radius: 14px;
    background: rgba(255, 255, 255, 0.14);
    border: 1px solid rgba(255, 255, 255, 0.25);
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 1.65rem;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.2);
}

.mgr-title-center {
    flex: 1 1 auto;
    text-align: center !important;
    padding: 0 8px;
}

.mgr-title-center h2 {
    margin: 0 !important;
    font-size: 1.5rem !important;
    font-weight: 800 !important;
    color: #ffffff !important;
    letter-spacing: 0.2px;
    text-shadow: 0 2px 6px rgba(0, 0, 0, 0.35);
    text-align: center !important;
}

.mgr-subtitle {
    font-size: 0.9rem !important;
    color: #cbd5e1 !important;
    margin-top: 6px !important;
    text-align: center !important;
}

.mgr-link-pill {
    flex: 0 0 auto;
    background: rgba(255, 255, 255, 0.14);
    border: 1px solid rgba(147, 197, 253, 0.45);
    padding: 8px 14px;
    border-radius: 12px;
    font-size: 0.86rem;
    color: #f8fafc !important;
    text-align: center;
    white-space: nowrap;
    direction: rtl;
    unicode-bidi: embed;
}

.mgr-login-card {
    width: 100% !important;
    max-width: 480px !important;
    margin: 18px auto 0 auto !important;
    display: flex !important;
    flex-direction: column !important;
    gap: 12px !important;
    direction: rtl !important;
}

.mgr-login-card input,
.mgr-login-card label,
.mgr-login-card span[data-testid="block-info"] {
    direction: rtl !important;
    unicode-bidi: plaintext !important;
}

.mgr-link-pill a {
    color: #93c5fd !important;
    font-weight: 700 !important;
    text-decoration: underline;
}

@media (max-width: 780px) {
    .mgr-header {
        flex-direction: column;
        text-align: center;
    }
}

.kpi-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
    gap: 12px;
    margin: 6px 0 14px 0;
    direction: rtl !important;
}

.kpi-card {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 14px;
    padding: 14px 18px;
    box-shadow: 0 2px 10px rgba(15, 23, 42, 0.04);
    direction: rtl !important;
    text-align: right !important;
}

.kpi-label {
    font-size: 0.85rem;
    color: #64748b;
    margin-bottom: 6px;
    text-align: right !important;
}

.kpi-value {
    font-size: 1.65rem;
    font-weight: 700;
    color: #0f172a;
    text-align: right !important;
}

.kpi-ready { border-left: 5px solid #f59e0b !important; }
.kpi-in-progress { border-left: 5px solid #06b6d4 !important; }
.kpi-closed { border-left: 5px solid #10b981 !important; }
.kpi-cancelled { border-left: 5px solid #ef4444 !important; }
.kpi-total { border-left: 5px solid #3b82f6 !important; }
.kpi-rate { border-left: 5px solid #8b5cf6 !important; }

/* Filter & Refresh row: RTL side-by-side on one row */
.mgr-controls-row {
    direction: rtl !important;
    display: flex !important;
    flex-direction: row !important;
    flex-wrap: nowrap !important;
    justify-content: space-between !important;
    align-items: center !important;
    gap: 16px !important;
    width: 100% !important;
}

.mgr-controls-row > .mgr-filter-radio {
    flex: 1 1 auto !important;
    min-width: 0 !important;
    width: auto !important;
}

.mgr-controls-row > .mgr-refresh-btn {
    flex: 0 0 auto !important;
    width: auto !important;
    min-width: 150px !important;
    white-space: nowrap !important;
}

.mgr-filter-radio,
.mgr-filter-radio fieldset {
    direction: rtl !important;
    text-align: right !important;
}

.mgr-filter-radio span[data-testid="block-info"],
.mgr-filter-radio label > span {
    text-align: right !important;
}

.mgr-filter-radio .wrap,
.mgr-filter-radio [role="radiogroup"] {
    display: flex !important;
    flex-direction: row !important;
    flex-wrap: wrap !important;
    justify-content: flex-start !important;
    align-items: center !important;
    gap: 8px !important;
    direction: rtl !important;
}

.mgr-filter-radio .wrap label {
    white-space: nowrap !important;
    width: auto !important;
}

/* Table: Title RIGHT, Search LEFT, Columns RTL */
.mgr-table,
.mgr-table .table-container,
.mgr-table .table-wrap,
.mgr-table .virtual-table-viewport,
.mgr-table .header-table,
.mgr-table .header-table tr,
.mgr-table .virtual-body,
.mgr-table .virtual-row {
    direction: rtl !important;
}

.mgr-table .header-row {
    direction: rtl !important;
    display: flex !important;
    flex-direction: row !important;
    justify-content: space-between !important;
    align-items: center !important;
}

.mgr-table .header-row .label {
    margin-right: 0 !important;
    margin-left: auto !important;
    flex: 0 1 auto !important;
    text-align: right !important;
}

.mgr-table .header-row .label p {
    text-align: right !important;
}

.mgr-table .header-row .toolbar {
    margin-right: auto !important;
    margin-left: 0 !important;
}

.mgr-table table,
.mgr-table th,
.mgr-table td,
.mgr-table .cell-wrap {
    text-align: center !important;
    justify-content: center !important;
}

/* Detail section: RTL layout, centered inner text, colored left border */
.mgr-detail-row {
    direction: rtl !important;
}

.detail-card {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-left: 5px solid #64748b !important;
    border-radius: 12px;
    padding: 14px 16px;
    margin-bottom: 10px;
    direction: rtl;
    text-align: center !important;
}

.quote-range-box {
    background: #eff6ff;
    border: 1px solid #bfdbfe;
    border-left: 5px solid #2563eb !important;
    border-radius: 12px;
    padding: 14px 16px;
    direction: rtl;
    text-align: center !important;
}

.quote-exact-box {
    background: #ecfdf5;
    border: 1px solid #a7f3d0;
    border-left: 5px solid #059669 !important;
    border-radius: 12px;
    padding: 14px 16px;
    direction: rtl;
    text-align: center !important;
}

.quote-exact-box ul {
    list-style: none;
    padding: 0;
    margin: 8px 0 0 0;
    line-height: 1.7;
    text-align: center !important;
}

.disq-box {
    background: #fef2f2;
    border: 1px solid #fecaca;
    border-left: 5px solid #dc2626 !important;
    border-radius: 12px;
    padding: 14px 16px;
    direction: rtl;
    text-align: center !important;
}

.transcript-box {
    background: #f8fafc;
    border: 1px solid #e2e8f0;
    border-radius: 10px;
    padding: 12px 14px;
    max-height: 290px;
    overflow-y: auto;
    white-space: pre-wrap;
    line-height: 1.6;
    font-size: 0.92rem;
    direction: rtl;
    text-align: center !important;
}
"""


def _new_chat_state() -> dict[str, Any]:
    """Initialize per-session conversational state for the UI preview adapter."""
    return {
        "session_id": uuid.uuid4().hex[:12],
        "event_date": None,
        "location": None,
        "guests_count": None,
        "event_type": None,
        "musical_style": None,
        "band_size": None,
        "sound_required": True,
        "client_name": None,
        "client_phone": None,
        "last_quote": None,
        "is_valid": None,
        "disqualification_reason": None,
        "lead_saved": False,
        "lead_status": STATUS_IN_PROGRESS,
        "conversation_summary": "",
    }


def _load_rules_config() -> dict[str, Any]:
    """Load rules_config.json as the authoritative fallback source for pricing and rules."""
    if RULES_CONFIG_PATH.is_file():
        try:
            raw = json.loads(RULES_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _compute_quote(
    date: str,
    location: str,
    guests_count: int,
    musical_style: str,
    band_size: int,
    sound_required: bool,
) -> dict[str, Any]:
    """Delegate directly to logic.pricing_calc.calculate_quote (single source of truth)."""
    from logic.pricing_calc import calculate_quote

    return calculate_quote(date, location, guests_count, musical_style, band_size, sound_required)


def _parse_and_normalize_date(text: str) -> str | None:
    """Extract and normalize dates in YYYY-MM-DD or DD-MM-YYYY (with - / .) to YYYY-MM-DD.

    Supports Hebrew prefixes like ב-20-05-2027, ל-20/05/2027 or free-standing dates.
    """
    # Match ISO format: YYYY-MM-DD or YYYY/MM/DD or YYYY.MM.DD
    iso_match = re.search(r"(?:^|[^\d])(20\d{2})[-/.](0[1-9]|1[0-2])[-/.](0[1-9]|[12]\d|3[01])(?:$|[^\d])", text)
    if iso_match:
        year, month, day = iso_match.groups()
        candidate = f"{year}-{month}-{day}"
        try:
            return validate_iso_date(candidate)
        except ValueError:
            return None

    # Match European/Israeli format: DD-MM-YYYY or DD/MM/YYYY or DD.MM.YYYY
    dmy_match = re.search(r"(?:^|[^\d])(0[1-9]|[12]\d|3[01])[-/.](0[1-9]|1[0-2])[-/.](20\d{2})(?:$|[^\d])", text)
    if dmy_match:
        day, month, year = dmy_match.groups()
        candidate = f"{year}-{month}-{day}"
        try:
            return validate_iso_date(candidate)
        except ValueError:
            return None

    return None


_COMMON_CITIES: tuple[str, ...] = (
    "ירושלים",
    "תל אביב",
    "חיפה",
    "ראשון לציון",
    "פתח תקווה",
    "אשדוד",
    "נתניה",
    "באר שבע",
    "מודיעין",
    "רעננה",
    "חדרה",
    "נס ציונה",
    "הרצליה",
    "רחובות",
)


def _get_known_locations() -> list[str]:
    """Return known venue names and cities derived from the venues DB table + major cities."""
    candidates: set[str] = set(_COMMON_CITIES) | set(KNOWN_CITY_TIERS.keys())
    for venue in get_venues(limit=100):
        for field in ("venue_name", "address"):
            val = (venue.get(field) or "").strip()
            if len(val) >= 2:
                candidates.add(val)
                # Also index base name before parenthetical city, e.g. "גאיה (חדרה)" -> "גאיה"
                if "(" in val:
                    base = val.split("(", 1)[0].strip()
                    if len(base) >= 2:
                        candidates.add(base)
    return sorted(candidates, key=len, reverse=True)


def _get_event_type_candidates() -> list[tuple[str, str]]:
    """Derive supported event types from rules_config.json alongside common Hebrew aliases."""
    supported = _load_rules_config().get("thresholds", {}).get("supported_event_types", [])
    pairs: list[tuple[str, str]] = [("מתחתנים", "חתונה")]
    for ev in supported:
        if isinstance(ev, str) and ev.strip():
            pairs.append((ev.strip(), ev.strip()))
    # Unsupported common event types so rules_engine can evaluate and reject cleanly if asked
    for unsupported in ("מסיבת רווקות", "מסיבת רווקים", "הופעה פתוחה", "פסטיבל"):
        pairs.append((unsupported, unsupported))
    return sorted(pairs, key=lambda pair: len(pair[0]), reverse=True)


_AMBIGUOUS_VENUE_NAMES: frozenset[str] = frozenset({"ארץ", "יער"})


def _match_location_in_text(text: str, loc: str) -> bool:
    """Match a venue or city name using Hebrew word/prefix boundaries to avoid substring false positives."""
    if loc in _AMBIGUOUS_VENUE_NAMES:
        # Short common Hebrew nouns ("ארץ", "יער") only match when explicitly framed as a venue.
        return bool(
            re.search(
                rf"(?<!\w)[בלמ]?(?:אולמי|אולם|גן אירועים|גני|גן|מתחם)\s+{re.escape(loc)}(?!\w)",
                text,
            )
        )
    return bool(
        re.search(
            rf"(?<!\w)(?:[הוובלמכש]{{0,2}}-?)?{re.escape(loc)}(?!\w)",
            text,
        )
    )


def _extract_state_updates(text: str, state: dict[str, Any]) -> bool:
    """Extract event parameters from Hebrew message using DB venues & rules_config.json."""
    changed = False

    extracted_date = _parse_and_normalize_date(text)
    if extracted_date and state["event_date"] != extracted_date:
        state["event_date"] = extracted_date
        state["is_valid"] = None
        state["disqualification_reason"] = None
        state["last_quote"] = None
        state["lead_saved"] = False
        changed = True

    guests_match = re.search(r"(\d{2,4})\s*(?:אורח|אורחים|מוזמנים)", text)
    if guests_match:
        new_guests = int(guests_match.group(1))
        if state["guests_count"] != new_guests:
            state["guests_count"] = new_guests
            changed = True

    for keyword, canonical in _get_event_type_candidates():
        if keyword in text and state["event_type"] != canonical:
            state["event_type"] = canonical
            changed = True
            break

    normalized_loc_text = normalize_location_text(text)
    for loc in _get_known_locations():
        if _match_location_in_text(normalized_loc_text, loc) and state["location"] != loc:
            state["location"] = loc
            changed = True
            break

    for style in ("ישראלי-חסידי", "יהודי-חסידי", "חסידי", "יהודי", "ישראלי", "מזרחי", "כלייזמר", "פיוטים"):
        if style in text and state["musical_style"] != style:
            state["musical_style"] = style
            changed = True
            break

    band_num_match = re.search(r"(?:^|[^\d])([3-9]|1[0-2])\s*נגנים", text)
    if band_num_match:
        parsed_size = int(band_num_match.group(1))
        if state["band_size"] != parsed_size:
            state["band_size"] = parsed_size
            changed = True
    elif any(k in text for k in ("הרכב מצומצם", "הרכב אינטימי", "שלישייה")):
        if state["band_size"] != 3:
            state["band_size"] = 3
            changed = True
    elif any(k in text for k in ("מינימלי", "חמישייה")):
        if state["band_size"] != 5:
            state["band_size"] = 5
            changed = True
    elif any(k in text for k in ("שישייה", "להוסיף נגן", "להוסיף גם כינור", "נגן סולו נוסף")) and state["band_size"] != 6:
        state["band_size"] = 6
        changed = True

    phone_match = re.search(r"(05\d[-\s]?\d{7})", text)
    if phone_match:
        state["client_phone"] = phone_match.group(1)

    _NON_NAME_WORDS = (
        "מתעניינים",
        "מתעניין",
        "רוצה",
        "רוצים",
        "שואל",
        "שואלים",
        "מחפש",
        "מחפשים",
        "בודק",
        "בודקים",
        "חושב",
        "מעוניין",
        "מעוניינים",
        "שמח",
        "אשמח",
        "נשמח",
    )
    couple_match = re.search(
        r"(?:אנחנו|שמנו|השמות שלנו|שמות הזוג|הזוג)\s*:?\s*([א-ת]{2,}\s+ו[א-ת]{2,})",
        text,
    )
    if couple_match:
        candidate = couple_match.group(1).strip()
        if not any(w in candidate.split() for w in _NON_NAME_WORDS):
            state["client_name"] = candidate
    else:
        name_match = re.search(
            r"(?:שמי|קוראים לי|קוראים לנו|אני)\s+([א-ת]{2,}(?:\s+ו[א-ת]{2,}|\s+[א-ת]{2,})?)",
            text,
        )
        if name_match:
            candidate = name_match.group(1).strip()
            if not any(w in candidate.split() for w in _NON_NAME_WORDS):
                state["client_name"] = candidate

    return changed


def _determine_conversation_stage(state: dict[str, Any]) -> str:
    """Return a clear Hebrew label describing what stage the conversation is currently in."""
    if state.get("is_valid") is False:
        return "נפסל / סונן (לא עומד בתנאים)"
    if state.get("lead_saved") and state.get("is_valid"):
        return "אושר והועבר למנהל"
    if state.get("last_quote"):
        return "ניתנה הצעת מחיר — ממתין לאישור לקוח"
    if state.get("event_date") and state.get("is_valid"):
        missing = [
            label
            for key, label in (
                ("location", "מיקום"),
                ("guests_count", "אורחים"),
                ("event_type", "סוג אירוע"),
                ("band_size", "הרכב"),
            )
            if not state.get(key)
        ]
        if missing:
            return f"תאריך פנוי — באיסוף פרטים (חסר: {', '.join(missing)})"
        return "תאריך פנוי — מוכן לחישוב הצעת מחיר"
    return "תחילת שיחה — איסוף פרטים ראשוני"


def _build_conversation_summary(state: dict[str, Any]) -> str:
    """Create a concise Hebrew summary of extracted event parameters for the Manager Dashboard."""
    parts = [
        f"שלב נוכחי: {_determine_conversation_stage(state)}",
        f"סוג אירוע: {state.get('event_type') or 'לא צוין'}",
        f"תאריך: {state.get('event_date') or 'לא צוין'}",
        f"מיקום/אולם: {state.get('location') or 'לא צוין'}",
        f"מספר אורחים: {state.get('guests_count') or 'לא צוין'}",
        f"סגנון מוזיקלי: {state.get('musical_style') or 'לא צוין'}",
        f"גודל הרכב: {state.get('band_size') or 'לא צוין'} נגנים",
    ]
    if state.get("disqualification_reason"):
        parts.append(f"סיבת סינון: {state['disqualification_reason']}")
    return " | ".join(parts)


_OFFLINE_KB_LOCK = threading.Lock()
_OFFLINE_KB_CACHE: dict[str, Any] = {"signature": None, "sections": []}

_HEBREW_STOPWORDS = {
    "את",
    "אתם",
    "אנחנו",
    "אני",
    "הוא",
    "היא",
    "הם",
    "הן",
    "זה",
    "זאת",
    "של",
    "על",
    "עם",
    "אל",
    "אם",
    "כי",
    "גם",
    "רק",
    "או",
    "לא",
    "כן",
    "יש",
    "אין",
    "מה",
    "מי",
    "איך",
    "מתי",
    "איפה",
    "כמה",
    "למה",
    "האם",
    "אפשר",
    "יכול",
    "יכולים",
    "רוצה",
    "רוצים",
    "צריך",
    "צריכים",
    "בבקשה",
    "תודה",
    "שלום",
    "היי",
    "לי",
    "לנו",
    "לכם",
    "שלי",
    "שלנו",
    "שלכם",
    "בנוסף",
    "לגבי",
    "עבור",
}

# Generic domain nouns that appear across almost every KB section and should not drive topic matching alone
_GENERIC_DOMAIN_TOKENS = {
    "אירוע",
    "אירועים",
    "חתונה",
    "חתונות",
    "להקה",
    "להקת",
    "זוג",
    "זוגות",
    "ערב",
    "אולם",
    "אולמות",
    "מוזיקה",
    "מוזיקלי",
    "מוזיקלית",
    "אורח",
    "אורחים",
    "קהל",
    "חברים",
}

_TOPIC_HINTS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("טווח נגנים", "גדלי הרכבים", "כמה נגנים", "אפשרויות הרכב", "הרכב בסיסי", "הרכב מורחב", "כלי סולו", "קלרינט", "כינור", "סקסופון", "קמנצ'ה", "קמנצה", "קאנון", "דג'מבה"),
        ("הרכב", "כלי נגינה", "סולו", "מצומצם"),
    ),
    (
        ("הגברה", "סאונד", "כסא כלה", "כיסא כלה", "חופה", "חשמל", "במה", "דציבל", "רעש", "ווליום", "עוצמה", "שעות", "הארכה", "חצי שעה"),
        ("הגברה", "סאונד", "במה", "דציבל", "לוח זמנים", "ווליום"),
    ),
    (
        ("רפרטואר", "שיר", "שירים", "עיבוד", "עיבודים", "כניסת כלה", "סגנון", "זום", "טופס", "בקשות"),
        ("רפרטואר", "שירים", "תיאום מוזיקלי", "זהות מוזיקלית"),
    ),
    (
        ("תשלום", "מקדמה", "מזומן", "העברה", "ביטול", "ביטולים", "כוח עליון", "מלחמה"),
        ("תשלומים", "מקדמה", "ביטולים"),
    ),
    (
        ("מעורב", "נפרדת", "הרקדה", "דתיים", "חילוניים", "מחליף", "גיבוי", "מילואים", "חולה", "כשרות", "שולחן ספקים", "מנות ספקים", "אוכל", "ארוחה"),
        ("גיבוי", "הרקדה", "כשרות", "מעורב"),
    ),
)

_OFFLINE_KB_FALLBACK_NOTICE = (
    "ℹ️ לא מצאתי סעיף מתאים מספיק במסמכי הידע הרשמיים של הלהקה עבור השאלה הזו במצב לא-מקוון.\n"
    "כדי לא למסור מידע חלקי או שגוי, אשמח אם תחדדו את השאלה (למשל לגבי הרכבים וכלי נגינה, "
    "הגברה ומפרט טכני, רפרטואר ושירים מיוחדים, מדיניות תשלום/ביטולים או כשרות וגיבוי) — "
    "או שתשאירו פרטים ונעביר למנהל הלהקה."
)


def _tokenize_hebrew(text: str) -> set[str]:
    """Extract normalized Hebrew/alphanumeric tokens, adding prefix-stripped stems."""
    raw_tokens = re.findall(r"[\w\"׳״']+", (text or "").lower())
    tokens: set[str] = set()
    for tok in raw_tokens:
        cleaned = tok.strip("\"'׳״.,!?;:()[]")
        if len(cleaned) < 2 or cleaned in _HEBREW_STOPWORDS or cleaned in _GENERIC_DOMAIN_TOKENS:
            continue
        stripped = cleaned[1:] if (len(cleaned) >= 4 and cleaned[0] in {"ה", "ו", "ב", "ל", "מ", "כ", "ש"}) else ""
        if stripped and stripped in _GENERIC_DOMAIN_TOKENS:
            continue
        tokens.add(cleaned)
        if stripped and stripped not in _HEBREW_STOPWORDS:
            tokens.add(stripped)
    return tokens


def _flush_kb_section(
    sections: list[dict[str, str]],
    filename: str,
    title: str,
    body_lines: list[str],
) -> None:
    """Append a parsed Markdown KB section if it has non-empty body text."""
    body = "\n".join(body_lines).strip()
    if body and body != "---":
        sections.append({"file": filename, "title": title, "body": body})


def _load_kb_sections() -> list[dict[str, str]]:
    """Auto-discover and parse data/*.txt Markdown sections with mtime-based cache invalidation."""
    if not DATA_DIR.is_dir():
        return []

    txt_files = sorted(p for p in DATA_DIR.glob("*.txt") if p.is_file())
    sig_items: list[tuple[str, int, int]] = []
    for file_path in txt_files:
        try:
            st = file_path.stat()
            sig_items.append((file_path.name, st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    signature = tuple(sig_items)

    with _OFFLINE_KB_LOCK:
        if _OFFLINE_KB_CACHE["signature"] == signature:
            return list(_OFFLINE_KB_CACHE["sections"])

        sections: list[dict[str, str]] = []
        for file_path in txt_files:
            try:
                raw_text = file_path.read_text(encoding="utf-8")
            except OSError:
                continue

            current_h2 = ""
            current_title = file_path.stem
            body_lines: list[str] = []

            for line in raw_text.splitlines():
                stripped = line.strip()
                if stripped.startswith("# ") and not stripped.startswith("## "):
                    continue
                if stripped.startswith("## "):
                    _flush_kb_section(sections, file_path.name, current_title, body_lines)
                    body_lines = []
                    current_h2 = stripped[3:].strip()
                    current_title = current_h2
                elif stripped.startswith("### "):
                    _flush_kb_section(sections, file_path.name, current_title, body_lines)
                    body_lines = []
                    sub = stripped[4:].strip()
                    current_title = f"{current_h2} — {sub}" if current_h2 else sub
                elif stripped == "---":
                    continue
                else:
                    body_lines.append(line)
            _flush_kb_section(sections, file_path.name, current_title, body_lines)

        _OFFLINE_KB_CACHE["signature"] = signature
        _OFFLINE_KB_CACHE["sections"] = sections
        return list(sections)


_AVAILABILITY_CLAUSE_RE = re.compile(
    r"(?:היי|שלום)?[,\s]*(?:והאם|האם)?\s*(?:אתם\s+)?(?:פנויים|זמינים)\s*"
    r"(?:ב-?|ל-?|בתאריך\s*)?(?:\d{2,4}[-/.]\d{1,2}[-/.]\d{2,4})?\s*\??"
)
_QUOTE_CLAUSE_RE = re.compile(
    r"(?:,\s*|\s+|^)(?:אז\s+)?(?:מה\s+המחיר|כמה\s+(?:זה\s+)?עולה|מה\s+הטווח|מה\s+הצעת\s+המחיר|"
    r"אפשר\s+הצעת\s+מחיר|תוכלו\s+לתת\s+הצעת\s+מחיר)"
    r"(?:\s+(?:לחתונה|לבר\s*מצווה|לבת\s*מצווה|לאירוע(?:\s+חברה|\s+פרטי)?|"
    r"להרכב(?:\s+מינימלי|\s+מורחב|\s+מצומצם|\s+של\s+\d+\s+נגנים)?))?"
    r"(?=\s*(?:$|[?!.,]))\s*\??"
)


def _looks_like_unanswered_kb_question(text: str) -> bool:
    """Detect whether the user asked a non-booking/non-quote question missing from offline KB."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False

    # Strip date-availability and pure band-quote inquiry clauses so mixed messages evaluate cleanly
    remainder = _AVAILABILITY_CLAUSE_RE.sub(" ", cleaned)
    remainder = _QUOTE_CLAUSE_RE.sub(" ", remainder).strip(" ,.-!?")
    if not remainder:
        return False

    # If the remaining text still asks a question (or had '?' outside the stripped clauses)
    if "?" in remainder or (
        "?" in cleaned
        and len(remainder) >= 4
        and any(
            cue in remainder
            for cue in ("האם", "איך", "מה", "מתי", "אפשר", "יש", "אתם", "תאורה", "מגנטים", "דיג'יי", "חצוצרה")
        )
    ):
        return True

    question_cues = (
        "האם ",
        "איך ",
        "מה ",
        "מתי ",
        "אפשר ",
        "יש לכם",
        "אתם עושים",
        "אתם מביאים",
        "אתם מנגנים",
        "תאורה",
        "מגנטים",
        "דיג'יי",
    )
    return any(cue in remainder for cue in question_cues)


def _kb_snippet_answer(text: str) -> list[str]:
    """Retrieve grounded sections directly from data/*.txt for offline fallback responses."""
    sections = _load_kb_sections()
    if not sections:
        return []

    query_lower = (text or "").lower()
    query_tokens = _tokenize_hebrew(text)
    hint_terms: set[str] = set()
    for trigger_phrases, target_terms in _TOPIC_HINTS:
        if any(
            re.search(rf"(?<!\w)[הוובלמכש]{{0,2}}{re.escape(phrase)}(?!\w)", query_lower)
            for phrase in trigger_phrases
        ):
            hint_terms.update(target_terms)

    scored: list[tuple[int, dict[str, str]]] = []
    for sec in sections:
        title_lower = sec["title"].lower()
        body_lower = sec["body"].lower()
        title_tokens = _tokenize_hebrew(sec["title"])
        body_tokens = _tokenize_hebrew(sec["body"])

        score = 0
        score += 3 * len(query_tokens & title_tokens)
        score += 1 * len(query_tokens & body_tokens)

        for term in hint_terms:
            if term in title_lower:
                score += 4
            elif term in body_lower:
                score += 2

        if score > 0:
            scored.append((score, sec))

    scored.sort(key=lambda item: item[0], reverse=True)
    # Require a strong relevance score (>= 5) to avoid misleading partial matches
    relevant = [sec for score, sec in scored if score >= 5][:2]
    if not relevant:
        return []

    return [f"📌 **{sec['title']}** *(מתוך {sec['file']})*\n{sec['body']}" for sec in relevant]


def _preview_agent_reply(
    user_message: str,
    history: list[dict[str, Any]],
    state: dict[str, Any],
) -> str:
    """UI Preview conversation adapter using real rules_engine + database + DESIGN.md mock pricing.

    Once `agents/orchestrator.py` is implemented by the AI module owner, this adapter
    can be replaced or bypassed by calling `agents.orchestrator` directly.
    """
    try:
        from agents.orchestrator import _load_dotenv_if_present, handle_message  # type: ignore[import-not-found]

        _load_dotenv_if_present()
        if (
            os.getenv("GEMINI_API_KEY")
            or os.getenv("GOOGLE_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or os.getenv("OPENAI_ADMIN_KEY")
        ):
            return handle_message(user_message, history, state)
    except ImportError as exc:
        print(f"[app.py] Falling back to preview adapter (orchestrator unavailable): {exc}")

    params_changed = _extract_state_updates(user_message, state)
    replies: list[str] = []

    # 1. Check availability & rules whenever a date is known and parameters changed
    if state["event_date"] and (params_changed or state["is_valid"] is None):
        rule_res = check_availability_and_rules(
            date=state["event_date"],
            location=state["location"],
            guests_count=state["guests_count"],
            event_type=state["event_type"],
        )
        state["is_valid"] = rule_res["is_valid"]
        state["disqualification_reason"] = rule_res["disqualification_reason"]

        if not rule_res["is_valid"]:
            reason = rule_res["disqualification_reason"] or "חריגה מתנאי הסף."
            state["last_quote"] = None
            state["lead_status"] = STATUS_CANCELLED
            if not state["lead_saved"]:
                save_lead(
                    client_name=state.get("client_name") or "זוג מתעניין (תצוגת צ'אט)",
                    lead_input={
                        "client_name": state.get("client_name") or "זוג מתעניין",
                        "client_phone": state.get("client_phone") or "",
                        "event_date": state.get("event_date") or "",
                        "city": state.get("location") or "",
                        "guests_count": state.get("guests_count"),
                        "event_type": state.get("event_type") or "",
                        "band_size": state.get("band_size"),
                        "musical_style": state.get("musical_style") or "",
                        "sound_required": state.get("sound_required", True),
                    },
                    status=STATUS_CANCELLED,
                    transcript=history + [{"role": "user", "content": user_message}],
                    backend_response={
                        "is_valid": False,
                        "disqualification_reason": reason,
                        "customer_price_range": None,
                        "manager_exact_breakdown": None,
                    },
                    conversation_summary=_build_conversation_summary(state),
                    session_id=state.get("session_id"),
                    conversation_stage="נפסל / סונן (לא עומד בתנאים)",
                )
                state["lead_saved"] = True
                state["lead_status"] = STATUS_CANCELLED

            kb_notes = _kb_snippet_answer(user_message)
            msg = (
                f"בדקתי ביומן שלנו לגבי **{state['event_date']}** — לצערנו לא נוכל לקיים את האירוע ({reason}).\n"
                "אם יש לכם גמישות בתאריך או בפרטים, אשמח לבדוק תאריך חלופי!"
            )
            if kb_notes:
                msg += "\n\n" + "\n".join(kb_notes)
            elif _looks_like_unanswered_kb_question(user_message):
                msg += "\n\n" + _OFFLINE_KB_FALLBACK_NOTICE
            return msg

    # 2. Grounded KB snippets from data/*.txt
    kb_answers = _kb_snippet_answer(user_message)
    replies.extend(kb_answers)

    # 3. Date confirmed available but missing some mandatory details
    if state["event_date"] and state["is_valid"]:
        state["lead_saved"] = False
        state["lead_status"] = STATUS_IN_PROGRESS
        if not replies:
            replies.append(f"📅 התאריך **{state['event_date']}** פנוי ביומן שלנו!")

    # 4. Confirmation to forward lead to band manager
    confirm_words = ("אשמח", "מאשר", "תשלח", "שיחזור אלינו", "לסגור", "להעביר למנהל", "מעולה, תודה")
    if any(w in user_message for w in confirm_words) and state.get("last_quote") and state.get("is_valid"):
        if not state["lead_saved"]:
            quote = state["last_quote"]
            save_lead(
                client_name=state.get("client_name") or "זוג מתעניין (תצוגת צ'אט)",
                lead_input={
                    "client_name": state.get("client_name") or "זוג מתעניין",
                    "client_phone": state.get("client_phone") or "",
                    "event_date": state.get("event_date") or "",
                    "city": state.get("location") or "",
                    "guests_count": state.get("guests_count"),
                    "event_type": state.get("event_type") or "חתונה",
                    "band_size": state.get("band_size") or 5,
                    "musical_style": state.get("musical_style") or "",
                    "sound_required": state.get("sound_required", True),
                },
                status=STATUS_READY,
                transcript=history + [{"role": "user", "content": user_message}],
                backend_response={
                    "is_valid": True,
                    "disqualification_reason": None,
                    **quote,
                },
                conversation_summary=_build_conversation_summary(state),
                session_id=state.get("session_id"),
                conversation_stage="אושר והועבר למנהל",
            )
            state["lead_saved"] = True
            state["lead_status"] = STATUS_READY
        return (
            "נהדר! ✅ העברתי את פרטי האירוע, סיכום השיחה והמפרט אל מנהל הלהקה.\n"
            "המנהל יעבור על הפרטים ויחזור אליכם בהקדם עם הצעה מסודרת וסופית."
        )

    # 5. If mandatory quote details exist, calculate and show range ONLY (never fixed final price)
    asking_band_range = any(k in user_message for k in ("טווח נגנים", "גדלי הרכבים", "אפשרויות הרכב"))
    has_quote_params = bool(
        state["event_date"]
        and state["is_valid"]
        and state["location"]
        and state["guests_count"]
        and (
            state["band_size"]
            or (not asking_band_range and ("הרכב" in user_message or "מחיר" in user_message))
        )
    )
    if has_quote_params:
        band_size = state["band_size"] or 5
        state["band_size"] = band_size
        quote = _compute_quote(
            date=state["event_date"],
            location=state["location"],
            guests_count=state["guests_count"],
            musical_style=state["musical_style"] or "ישראלי-חסידי",
            band_size=band_size,
            sound_required=state["sound_required"],
        )
        state["last_quote"] = quote
        state["lead_saved"] = False  # Allow re-saving if parameters updated mid-chat
        pr = quote["customer_price_range"]
        if band_size == 3:
            lineup_desc = "הרכב מצומצם של 3 נגנים (גיטריסט ששר, קלרינט או סקסופון, ומתופף דג'מבה לקבלת פנים וחופה)"
        elif band_size == 5:
            lineup_desc = "הרכב מינימלי של 5 נגנים (זמר, תופים, קלידים, גיטרה + כלי סולו לבחירה: קלרינט/כינור/סקסופון)"
        else:
            lineup_desc = f"הרכב של {band_size} נגנים"
        replies.append(
            f"📋 **סיכום פרטים וטווח מחיר משוער:**\n"
            f"- **תאריך:** {state['event_date']} | **מיקום:** {state['location']} | **אורחים:** ~{state['guests_count']}\n"
            f"- **הרכב:** {lineup_desc}, כולל **טכנאי סאונד ומערכת הגברה מלאה**\n"
            f"- **טווח מחיר משוער ללקוח:** ₪{pr['min_price']:,.0f} – ₪{pr['max_price']:,.0f} *(הערכה ראשונית בלבד, לא מחיר סופי)*\n\n"
            "האם תרצו שאעביר את הפנייה למנהל הלהקה לחזרה ואישור סופי?"
        )
        if not kb_answers and _looks_like_unanswered_kb_question(user_message):
            replies.append(_OFFLINE_KB_FALLBACK_NOTICE)
        return "\n\n".join(replies)

    if not kb_answers and _looks_like_unanswered_kb_question(user_message):
        replies.append(_OFFLINE_KB_FALLBACK_NOTICE)

    # 6. Ask cleanly for missing mandatory parameters
    missing = []
    if not state["event_date"]:
        missing.append("תאריך האירוע (לדוגמה: 2027-07-15)")
    if not state["event_type"]:
        missing.append("סוג האירוע (חתונה / בר מצווה / אירוע חברה)")
    if not state["location"]:
        missing.append("מיקום / עיר")
    if not state["guests_count"]:
        missing.append("כמות אורחים משוערת")
    if not state["band_size"]:
        missing.append("גודל הרכב מועדף (למשל הרכב מינימלי של 5 נגנים או מורחב)")
    if not state["client_name"]:
        missing.append("שמות הזוג (למשל: נועם ותמר)")

    if missing:
        replies.append(
            "כדי שאוכל לבדוק זמינות ולהעריך עבורכם טווח מחיר, אשמח לדעת:\n• "
            + "\n• ".join(missing)
        )
    return "\n\n".join(replies)


def on_customer_send(
    user_message: str,
    history: list[dict[str, Any]],
    state: dict[str, Any],
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Handle sending a chat message from input box or quick-reply option button."""
    text = (user_message or "").strip()
    if not text:
        return "", history, state
    if not state.get("session_id"):
        state["session_id"] = uuid.uuid4().hex[:12]

    _extract_state_updates(text, state)
    reply = _preview_agent_reply(text, history, state)
    updated_history = history + [
        {"role": "user", "content": text},
        {"role": "assistant", "content": reply},
    ]

    if not state.get("lead_saved"):
        upsert_in_progress_lead(
            session_id=state["session_id"],
            lead_input={
                "client_name": state.get("client_name") or "לקוח בשיחה פעילה",
                "client_phone": state.get("client_phone") or "",
                "event_date": state.get("event_date") or "",
                "city": state.get("location") or "",
                "guests_count": state.get("guests_count"),
                "event_type": state.get("event_type") or "",
                "band_size": state.get("band_size"),
                "musical_style": state.get("musical_style") or "",
                "sound_required": state.get("sound_required", True),
            },
            transcript=updated_history,
            conversation_summary=state.get("conversation_summary") or _build_conversation_summary(state),
            conversation_stage=_determine_conversation_stage(state),
            backend_response=state.get("last_quote"),
            reopen_if_cancelled=bool(state.get("is_valid")),
        )
    else:
        update_lead_transcript(state["session_id"], updated_history)

    return "", updated_history, state


def on_customer_reset() -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Reset the customer chat to its initial welcome greeting."""
    return "", [{"role": "assistant", "content": INITIAL_BOT_MESSAGE}], _new_chat_state()


def on_toggle_calendar(is_open: bool) -> tuple[bool, Any, bool, Any]:
    """Toggle the inline calendar date picker and close quick-reply options."""
    next_open = not is_open
    return next_open, gr.update(visible=next_open), False, gr.update(visible=False)


def on_toggle_quick_options(is_open: bool) -> tuple[bool, Any, bool, Any]:
    """Toggle the collapsible quick-reply starter buttons and close the calendar."""
    next_open = not is_open
    return next_open, gr.update(visible=next_open), False, gr.update(visible=False)


def on_check_selected_date(
    selected_date: str | None,
    history: list[dict[str, Any]],
    state: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any], bool, Any]:
    """Check availability for a user-selected calendar date (no hardcoded default date)."""
    cleaned = (selected_date or "").strip()
    if not cleaned:
        gr.Warning("אנא בחרו תאריך ביומן לפני לחיצה על בדיקת זמינות.")
        return history, state, True, gr.update(visible=True)
    date_only = cleaned.split()[0]
    prompt = f"היי, אתם פנויים ב-{date_only}?"
    _, updated_history, updated_state = on_customer_send(prompt, history, state)
    return updated_history, updated_state, False, gr.update(visible=False)


def _format_currency(val: Any) -> str:
    if val is None or val == "":
        return "—"
    return f"₪{float(val):,.0f}"


def _build_kpi_html(stats: dict[str, Any]) -> str:
    """Render clean KPI statistic cards for the Manager Dashboard."""
    cards = [
        ("סה\"כ פניות מתועדות", stats["total"], "kpi-total"),
        ("בתהליך (שיחות פעילות)", stats["in_progress"], "kpi-in-progress"),
        ("מוכנות (ממתינות לאישור)", stats["ready"], "kpi-ready"),
        ("סגורות (עסקאות שנסגרו)", stats["closed"], "kpi-closed"),
        ("מבוטלות (סוננו / אילוצים)", stats["cancelled"], "kpi-cancelled"),
        ("שיעור סגירה", f"{stats['close_rate_pct']}%", "kpi-rate"),
    ]
    cards_html = "".join(
        f"""
        <div class="kpi-card {css_cls}">
            <div class="kpi-label">{html.escape(label)}</div>
            <div class="kpi-value">{html.escape(str(value))}</div>
        </div>
        """
        for label, value, css_cls in cards
    )
    return f'<div class="kpi-grid">{cards_html}</div>'


def _leads_to_table_rows(leads: list[dict[str, Any]]) -> list[list[Any]]:
    rows: list[list[Any]] = []
    for lead in leads:
        if lead["status"] == STATUS_CANCELLED:
            range_str = "לא ניתנה (סונן)"
        elif lead.get("min_price") is not None and lead.get("max_price") is not None:
            range_str = f"₪{lead['min_price']:,.0f} – ₪{lead['max_price']:,.0f}"
        else:
            range_str = "—"

        rows.append(
            [
                lead["id_lead"],
                lead.get("client_name") or "—",
                lead.get("event_date") or "—",
                lead.get("event_type") or "—",
                lead.get("venue_name") or "—",
                lead.get("guests_count") or "—",
                lead.get("band_size") if lead.get("band_size") is not None else "—",
                range_str,
                _format_currency(lead.get("quoted_price")),
                lead.get("status") or "—",
                lead.get("conversation_stage") or "—",
            ]
        )
    return rows


def _render_lead_details(lead_id: int | None) -> tuple[str, str, str, str]:
    """Return HTML panels for (summary+transcript, customer range, manager exact breakdown, header)."""
    if not lead_id:
        empty = "<div class='detail-card'>בחרו שיחה מהטבלה או מהרשימה כדי לצפות בסיכום השיחה ובהצעות המחיר.</div>"
        return empty, empty, empty, "לא נבחרה שיחה"

    lead = get_lead_by_id(int(lead_id))
    if not lead:
        missing = "<div class='detail-card'>הפנייה המבוקשת לא נמצאה במסד הנתונים.</div>"
        return missing, missing, missing, "פנייה לא נמצאה"

    header = f"שיחה #{lead['id_lead']} — {lead.get('client_name') or 'לקוח'} ({lead.get('status')})"

    event_sound_label = "כולל הגברה וסאונד" if lead.get("sound_required", 1) else "ללא הגברה"
    guests_val = lead.get("guests_count")
    band_size_val = lead.get("band_size")
    wf_raw = (lead.get("wedding_format") or "").strip()
    wf_label = WEDDING_FORMAT_LABELS.get(wf_raw, wf_raw or "—")
    event_details_parts = [
        f"<strong>סוג אירוע:</strong> {html.escape(str(lead.get('event_type') or '—'))}",
        f"<strong>פורמט:</strong> {html.escape(str(wf_label))}",
        f"<strong>תאריך:</strong> {html.escape(str(lead.get('event_date') or '—'))}",
        f"<strong>מיקום/אולם:</strong> {html.escape(str(lead.get('venue_name') or '—'))}",
        f"<strong>אורחים:</strong> {html.escape(str(guests_val) if guests_val is not None else '—')}",
        f"<strong>גודל הרכב:</strong> {html.escape(str(band_size_val) if band_size_val is not None else '—')}",
        f"<strong>סגנון:</strong> {html.escape(str(lead.get('musical_style') or '—'))}",
        f"<strong>הגברה:</strong> {html.escape(event_sound_label)}",
        f"<strong>כלים מבוקשים:</strong> {html.escape(str(lead.get('requested_instruments') or '—'))}",
    ]
    event_details_html = " &nbsp;|&nbsp; ".join(event_details_parts)
    summary_text = (lead.get("conversation_summary") or "").strip()
    summary_block_html = (
        f"<div style=\"margin-top:8px;\"><strong>סיכום השיחה:</strong> {html.escape(summary_text)}</div>"
        if summary_text
        else "<div style=\"margin-top:8px; color:#64748b;\"><strong>סיכום השיחה:</strong> טרם נכתב סיכום.</div>"
    )
    disq_html = ""
    if lead.get("disqualification_reason"):
        disq_html = (
            f"<div class='disq-box' style='margin-top:8px;'>"
            f"<strong>סיבת סינון / ביטול:</strong> {html.escape(str(lead['disqualification_reason']))}"
            f"</div>"
        )

    stage_text = lead.get("conversation_stage") or "—"
    transcript_raw = lead.get("chat_transcript") or "אין תמלול זמין."
    summary_and_transcript_html = f"""
    <div class="detail-card">
        <div><strong>לקוח:</strong> {html.escape(str(lead.get('client_name') or '—'))} &nbsp;|&nbsp;
             <strong>טלפון:</strong> {html.escape(str(lead.get('client_phone') or '—'))} &nbsp;|&nbsp;
             <strong>סטטוס:</strong> {html.escape(str(lead.get('status') or '—'))} &nbsp;|&nbsp;
             <strong>שלב בשיחה:</strong> {html.escape(str(stage_text))}</div>
        <div style="margin-top:8px;">{event_details_html}</div>
        {summary_block_html}
        {disq_html}
        <div style="margin-top:10px; font-weight:600;">תמלול השיחה:</div>
        <div class="transcript-box">{html.escape(str(transcript_raw))}</div>
    </div>
    """

    # Customer-facing quote (range only, never fixed final price)
    if lead.get("status") == STATUS_CANCELLED:
        customer_quote_html = """
        <div class="disq-box">
            <strong>הצעת מחיר ללקוח:</strong><br/>
            לא ניתנה הצעת מחיר — השיחה סוננה בשלב בדיקת הזמינות / תנאי הסף.
        </div>
        """
    elif lead.get("min_price") is not None and lead.get("max_price") is not None:
        customer_quote_html = f"""
        <div class="quote-range-box">
            <strong>הצעת מחיר שניתנה ללקוח (טווח משוער בלבד — ללא מחיר סופי):</strong><br/>
            <span style="font-size:1.3rem; font-weight:700; color:#1d4ed8;">
                ₪{lead['min_price']:,.0f} – ₪{lead['max_price']:,.0f}
            </span>
        </div>
        """
    else:
        customer_quote_html = """
        <div class="quote-range-box">
            <strong>הצעת מחיר שניתנה ללקוח:</strong><br/>
            טרם תועד טווח מחיר עבור שיחה זו.
        </div>
        """

    # Manager exact breakdown
    bd = lead.get("breakdown_dict") or {}
    if bd:
        extra_breakdown_items = []
        if "dj_addon_cost" in bd or bd.get("dj_addon_cost"):
            extra_breakdown_items.append(
                f"<li>תוספת DJ: <strong>{_format_currency(bd.get('dj_addon_cost', 0))}</strong></li>"
            )
        if "soundman_overtime_cost" in bd or bd.get("soundman_overtime_cost"):
            extra_breakdown_items.append(
                f"<li>שעות נוספות סאונדמן: <strong>{_format_currency(bd.get('soundman_overtime_cost', 0))}</strong></li>"
            )
        if "band_overtime_cost" in bd or bd.get("band_overtime_cost"):
            extra_breakdown_items.append(
                f"<li>שעות נוספות להקה: <strong>{_format_currency(bd.get('band_overtime_cost', 0))}</strong></li>"
            )
        extra_breakdown_html = "".join(extra_breakdown_items)
        manual_override_note = (
            "<div style='font-size:0.85rem; color:#b45309; margin-top:4px;'>"
            "*(המחיר הסופי עודכן ידנית ע\"י המנהל — פירוט הסעיפים המקורי מוצג לעיון בלבד)*"
            "</div>"
            if bd.get("manual_override")
            else ""
        )
        manager_exact_html = f"""
        <div class="quote-exact-box">
            <strong>הצעת מחיר מדויקת למנהל (פירוט דטרמיניסטי):</strong>
            <ul>
                <li>עלות נגנים בסיסית: <strong>{_format_currency(bd.get('base_musicians_cost'))}</strong></li>
                <li>דמי ניהול: <strong>{_format_currency(bd.get('management_fee', 0))}</strong></li>
                <li>תוספת נסיעות: <strong>{_format_currency(bd.get('travel_surcharge'))}</strong></li>
                <li>הגברה וסאונדמן: <strong>{_format_currency(bd.get('sound_equipment_cost'))}</strong></li>
                <li>התאמת עונה: <strong>{_format_currency(bd.get('seasonal_adjustment'))}</strong></li>
                {extra_breakdown_html}
            </ul>
            <div style="margin-top:8px; font-size:1.2rem; font-weight:700; color:#047857;">
                סה"כ מחיר מדויק למנהל: {_format_currency(bd.get('total_exact_price'))}
            </div>
            {manual_override_note}
        </div>
        """
    elif lead.get("quoted_price") is not None:
        manager_exact_html = f"""
        <div class="quote-exact-box">
            <strong>הצעת מחיר מדויקת למנהל:</strong><br/>
            <span style="font-size:1.25rem; font-weight:700; color:#047857;">
                {_format_currency(lead.get('quoted_price'))}
            </span>
            <div style="font-size:0.85rem; color:#475569; margin-top:4px;">
                (רשומה זו נשמרה ללא פירוט סעיפים מפורק)
            </div>
        </div>
        """
    else:
        manager_exact_html = """
        <div class="detail-card">
            <strong>הצעת מחיר מדויקת למנהל:</strong> לא חושבה (פנייה מסוננת/חסרה).
        </div>
        """

    return summary_and_transcript_html, customer_quote_html, manager_exact_html, header


def refresh_dashboard(
    status_filter: str,
    selected_lead_id: int | None = None,
) -> tuple[str, list[list[Any]], Any, str, str, str, str]:
    """Reload KPI cards, filtered table, selector dropdown, and detail panel."""
    stats = get_lead_statistics(include_in_progress=True)
    leads = get_leads(status_filter=status_filter, include_in_progress=True)
    kpi_html = _build_kpi_html(stats)
    rows = _leads_to_table_rows(leads)

    choices = [
        (f"#{lead['id_lead']} | {lead.get('client_name') or 'לקוח'} ({lead.get('event_date') or 'ללא תאריך'})", lead["id_lead"])
        for lead in leads
    ]
    valid_ids = {lead["id_lead"] for lead in leads}
    chosen_id = selected_lead_id if selected_lead_id in valid_ids else (leads[0]["id_lead"] if leads else None)

    summary_html, cust_html, mgr_html, detail_title = _render_lead_details(chosen_id)
    dropdown_update = gr.update(choices=choices, value=chosen_id)
    return kpi_html, rows, dropdown_update, detail_title, summary_html, cust_html, mgr_html


def on_table_select(evt: gr.SelectData, table_rows: list[list[Any]]) -> tuple[int | None, str, str, str, str]:
    """Handle clicking any row in the Manager leads table."""
    if not table_rows or evt.index is None:
        return None, "לא נבחרה שיחה", "", "", ""
    row_idx = evt.index[0] if isinstance(evt.index, (list, tuple)) else int(evt.index)
    if row_idx < 0 or row_idx >= len(table_rows):
        return None, "לא נבחרה שיחה", "", "", ""
    lead_id = int(table_rows[row_idx][0])
    summary_html, cust_html, mgr_html, detail_title = _render_lead_details(lead_id)
    return lead_id, detail_title, summary_html, cust_html, mgr_html


def on_dropdown_select(lead_id: int | None) -> tuple[str, str, str, str]:
    """Handle selecting a lead from the dropdown."""
    summary_html, cust_html, mgr_html, detail_title = _render_lead_details(lead_id)
    return detail_title, summary_html, cust_html, mgr_html


def on_change_lead_status(
    lead_id: int | None,
    new_status: str,
    status_filter: str,
):
    """Persist manager decision (closed/cancelled/ready/in_progress) and warn on calendar conflicts."""
    if lead_id:
        lid = int(lead_id)
        if new_status == STATUS_CLOSED:
            lead = get_lead_by_id(lid)
            event_date = (lead.get("event_date") or "").strip() if lead else ""
            if event_date:
                conflict = get_booked_date_conflict(event_date, exclude_lead_id=lid)
                if conflict is not None:
                    desc = (conflict.get("description") or "ללא תיאור").strip()
                    gr.Warning(
                        f"⚠️ שים לב! התאריך {event_date} כבר תפוס ביומן ({desc}). "
                        f"הליד סומן כסגור, אך לא נרשם שוב ביומן למניעת כפילות."
                    )
        update_lead_status(lid, new_status)
    return refresh_dashboard(status_filter, selected_lead_id=lead_id)


def on_delete_lead(
    lead_id: int | None,
    status_filter: str,
):
    """Delete the selected lead from the database and refresh the dashboard."""
    if not lead_id:
        gr.Warning("אנא בחרו ליד למחיקה.")
        return refresh_dashboard(status_filter, selected_lead_id=None)
    ok = delete_lead(int(lead_id))
    if ok:
        gr.Info(f"ליד #{int(lead_id)} נמחק בהצלחה.")
    else:
        gr.Warning("לא נמצא ליד עם מזהה זה.")
    return refresh_dashboard(status_filter, selected_lead_id=None)


def _load_lead_edit_fields(lead_id: int | None):
    """Populate the Manager lead edit form from the selected lead record."""
    if not lead_id:
        return "", "", "", "", "", "", None, None, "", True, "", None, None, None, ""
    lead = get_lead_by_id(int(lead_id))
    if not lead:
        return "", "", "", "", "", "", None, None, "", True, "", None, None, None, ""
    return (
        lead.get("client_name") or "",
        lead.get("client_phone") or "",
        lead.get("event_date") or "",
        lead.get("event_type") or "",
        lead.get("wedding_format") or "",
        lead.get("venue_name") or "",
        lead.get("guests_count"),
        lead.get("band_size"),
        lead.get("musical_style") or "",
        bool(lead.get("sound_required", 1)),
        lead.get("requested_instruments") or "",
        lead.get("min_price"),
        lead.get("max_price"),
        lead.get("quoted_price"),
        lead.get("conversation_summary") or "",
    )


def on_save_lead_details(
    lead_id: int | None,
    status_filter: str,
    client_name: str,
    client_phone: str,
    event_date: str,
    event_type: str,
    wedding_format: str,
    venue_name: str,
    guests_count: float | None,
    band_size: float | None,
    musical_style: str,
    sound_required: bool,
    requested_instruments: str,
    min_price: float | None,
    max_price: float | None,
    quoted_price: float | None,
    conversation_summary: str,
):
    """Persist manager edits to the selected lead and refresh the dashboard."""
    if not lead_id:
        return (*refresh_dashboard(status_filter, selected_lead_id=None), "❌ לא נבחר ליד לעריכה.")
    try:
        ok = update_lead_details(
            int(lead_id),
            client_name=client_name,
            client_phone=client_phone,
            event_date=event_date,
            event_type=event_type,
            wedding_format=wedding_format or "",
            venue_name=venue_name,
            guests_count=int(guests_count) if guests_count is not None else None,
            band_size=int(band_size) if band_size is not None else None,
            musical_style=musical_style,
            sound_required=bool(sound_required),
            requested_instruments=requested_instruments,
            min_price=float(min_price) if min_price is not None else None,
            max_price=float(max_price) if max_price is not None else None,
            quoted_price=float(quoted_price) if quoted_price is not None else None,
            conversation_summary=conversation_summary,
        )
        msg = f"✅ פרטי ליד #{int(lead_id)} נשמרו בהצלחה." if ok else "❌ לא נמצא ליד עם מזהה זה."
        return (*refresh_dashboard(status_filter, selected_lead_id=int(lead_id)), msg)
    except ValueError as exc:
        return (*refresh_dashboard(status_filter, selected_lead_id=int(lead_id)), f"❌ שגיאה בפורמט (תאריך נדרש YYYY-MM-DD): {exc}")
    except Exception as exc:
        logger.exception("on_save_lead_details failed")
        return (*refresh_dashboard(status_filter, selected_lead_id=int(lead_id)), f"❌ שגיאה בשמירת הליד: {exc}")


def on_recalculate_lead_price(
    lead_id: int | None,
    status_filter: str,
    client_name: str,
    client_phone: str,
    event_date: str,
    event_type: str,
    wedding_format: str,
    venue_name: str,
    guests_count: float | None,
    band_size: float | None,
    musical_style: str,
    sound_required: bool,
    requested_instruments: str,
    min_price: float | None,
    max_price: float | None,
    quoted_price: float | None,
    conversation_summary: str,
):
    """Recalculate deterministic quote from current edit fields and persist updated breakdown."""
    if not lead_id:
        return (
            *refresh_dashboard(status_filter, selected_lead_id=None),
            min_price,
            max_price,
            quoted_price,
            "❌ לא נבחר ליד לחישוב מחיר.",
        )
    try:
        from logic.pricing_calc import calculate_quote

        cleaned_date = (event_date or "").strip()
        cleaned_loc = (venue_name or "").strip()
        cleaned_style = (musical_style or "").strip() or "ישראלי-חסידי"
        parsed_guests = int(guests_count) if guests_count is not None else 0
        parsed_band = int(band_size) if band_size is not None else 0
        parsed_format = (wedding_format or "").strip() or "full_wedding"

        quote = calculate_quote(
            date=cleaned_date,
            location=cleaned_loc,
            guests_count=parsed_guests,
            musical_style=cleaned_style,
            band_size=parsed_band,
            sound_required=bool(sound_required),
            wedding_format=parsed_format,
        )
        pr = quote["customer_price_range"]
        bd = quote["manager_exact_breakdown"]
        new_min = float(pr["min_price"])
        new_max = float(pr["max_price"])
        new_exact = float(bd["total_exact_price"])

        update_lead_details(
            int(lead_id),
            client_name=client_name,
            client_phone=client_phone,
            event_date=cleaned_date,
            event_type=event_type,
            wedding_format=parsed_format,
            venue_name=cleaned_loc,
            guests_count=parsed_guests,
            band_size=parsed_band,
            musical_style=cleaned_style,
            sound_required=bool(sound_required),
            requested_instruments=requested_instruments,
            min_price=new_min,
            max_price=new_max,
            quoted_price=new_exact,
            conversation_summary=conversation_summary,
            price_breakdown=bd,
        )
        return (
            *refresh_dashboard(status_filter, selected_lead_id=int(lead_id)),
            new_min,
            new_max,
            new_exact,
            f"✅ המחיר חושב מחדש ונשמר (מדויק למנהל: ₪{new_exact:,.0f}).",
        )
    except Exception as exc:
        logger.exception("on_recalculate_lead_price failed")
        return (
            *refresh_dashboard(status_filter, selected_lead_id=int(lead_id)),
            min_price,
            max_price,
            quoted_price,
            f"❌ שגיאה בחישוב מחיר מחדש: {exc}",
        )


def _musicians_rows() -> list[list[Any]]:
    return [
        [m["id_musician"], m["name"], m["instrument"], m["rate"], m.get("status") or "", m.get("phone") or "", m.get("address") or ""]
        for m in list_musicians()
    ]


def _venues_rows() -> list[list[Any]]:
    return [
        [v["id_venue"], v["venue_name"], v["address"], v["distance_category"], v.get("notes") or ""]
        for v in list_venues()
    ]


def _booked_dates_rows() -> list[list[Any]]:
    return [
        [b["id_booked"], b["event_date"], b.get("description") or ""]
        for b in list_booked_dates()
    ]


def _format_months_csv(months: Any, fallback: list[int]) -> str:
    raw = months if isinstance(months, list) else fallback
    return ", ".join(str(int(m)) for m in raw)


def _parse_months_csv(raw_text: str | None) -> list[int]:
    """Parse a comma-separated list of month numbers (1-12)."""
    text = (raw_text or "").strip()
    if not text:
        return []
    result: list[int] = []
    for part in text.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        val = int(cleaned)
        if val < 1 or val > 12:
            raise ValueError(f"חודש לא תקין: {val}. יש להזין מספרים בין 1 ל-12.")
        result.append(val)
    return sorted(set(result))


def _pricing_values_tuple() -> tuple[Any, ...]:
    cfg = load_pricing_config()
    tiers = cfg.get("travel_tiers") or {}
    seasonal = cfg.get("seasonal_adjustments") or {}
    return (
        float(cfg.get("base_rate_per_musician", 1200.0)),
        float(cfg.get("management_fee", 2100.0)),
        float(cfg.get("sound_total_fee", 3000.0)),
        float(tiers.get("tier_1_local", 0.0)),
        float(tiers.get("tier_2_central", 800.0)),
        float(tiers.get("tier_3_remote", 1600.0)),
        float(cfg.get("customer_range_min_offset", 700.0)),
        float(cfg.get("customer_range_max_offset", 500.0)),
        float(cfg.get("chuppah_only_base_price", 4000.0)),
        float(cfg.get("chuppah_only_musician_deduction", 900.0)),
        float(cfg.get("dj_addon_fee", 2000.0)),
        float(cfg.get("soundman_overtime_per_half_hour", 300.0)),
        float(cfg.get("band_overtime_per_half_hour", 100.0)),
        float(seasonal.get("peak_multiplier", 1.05)),
        float(seasonal.get("winter_discount_multiplier", 0.90)),
        float(seasonal.get("standard_multiplier", 1.00)),
        _format_months_csv(seasonal.get("peak_months"), [3, 4, 8, 9]),
        _format_months_csv(seasonal.get("winter_months"), [11, 12, 1, 2]),
        _format_months_csv(seasonal.get("standard_months"), [5, 6, 7, 10]),
    )


def on_add_musician(name: str, instrument: str, rate: float, status: str, phone: str, address: str):
    try:
        new_id = add_musician(name, instrument, rate, status=status or "קבוע", phone=phone or "", address=address or "")
        return _musicians_rows(), f"✅ נגן נוסף בהצלחה (#{new_id}).", "", "", 1200, "קבוע", "", ""
    except Exception as exc:
        logger.exception("on_add_musician failed")
        return _musicians_rows(), f"❌ שגיאה: {exc}", name, instrument, rate, status, phone, address


def on_update_musician_full(
    musician_id: float | None,
    name: str,
    instrument: str,
    rate: float,
    status: str,
    phone: str,
    address: str,
):
    if not musician_id:
        return _musicians_rows(), "❌ יש להזין מזהה נגן לעדכון."
    try:
        ok = update_musician(
            int(musician_id),
            name=name,
            instrument=instrument,
            rate=float(rate),
            status=status or "קבוע",
            phone=phone or "",
            address=address or "",
        )
        msg = f"✅ פרטי נגן #{int(musician_id)} עודכנו." if ok else "❌ לא נמצא נגן עם מזהה זה."
        return _musicians_rows(), msg
    except Exception as exc:
        logger.exception("on_update_musician_full failed")
        return _musicians_rows(), f"❌ שגיאה: {exc}"


def on_update_musician_rate(musician_id: float | None, new_rate: float):
    if not musician_id:
        return _musicians_rows(), "❌ יש להזין מזהה נגן לעדכון."
    try:
        ok = update_musician_rate(int(musician_id), float(new_rate))
        msg = "✅ התעריף עודכן." if ok else "❌ לא נמצא נגן עם מזהה זה."
        return _musicians_rows(), msg
    except Exception as exc:
        logger.exception("on_update_musician_rate failed")
        return _musicians_rows(), f"❌ שגיאה: {exc}"


def on_delete_musician(musician_id: float | None):
    if not musician_id:
        return _musicians_rows(), "❌ יש להזין מזהה נגן למחיקה."
    ok = delete_musician(int(musician_id))
    return _musicians_rows(), ("✅ הנגן נמחק." if ok else "❌ לא נמצא נגן עם מזהה זה.")


def on_add_venue(venue_name: str, address: str, distance_category: int, notes: str):
    try:
        new_id = add_venue(venue_name, address, int(distance_category), notes=notes or "")
        return _venues_rows(), f"✅ אולם נוסף בהצלחה (#{new_id}).", "", "", 1, ""
    except Exception as exc:
        logger.exception("on_add_venue failed")
        return _venues_rows(), f"❌ שגיאה: {exc}", venue_name, address, distance_category, notes


def on_update_venue(
    venue_id: float | None,
    venue_name: str,
    address: str,
    distance_category: int,
    notes: str,
):
    if not venue_id:
        return _venues_rows(), "❌ יש להזין מזהה אולם לעדכון."
    try:
        ok = update_venue(
            int(venue_id),
            venue_name=venue_name,
            address=address,
            distance_category=int(distance_category),
            notes=notes or "",
        )
        msg = f"✅ פרטי אולם #{int(venue_id)} עודכנו." if ok else "❌ לא נמצא אולם עם מזהה זה."
        return _venues_rows(), msg
    except Exception as exc:
        logger.exception("on_update_venue failed")
        return _venues_rows(), f"❌ שגיאה: {exc}"


def on_delete_venue(venue_id: float | None):
    if not venue_id:
        return _venues_rows(), "❌ יש להזין מזהה אולם למחיקה."
    ok = delete_venue(int(venue_id))
    return _venues_rows(), ("✅ האולם נמחק." if ok else "❌ לא נמצא אולם עם מזהה זה.")


def on_add_booked_date(event_date: str, description: str):
    try:
        new_id = add_booked_date(event_date, description or "")
        return _booked_dates_rows(), f"✅ התאריך נשמר ביומן (#{new_id}).", "", ""
    except Exception as exc:
        logger.exception("on_add_booked_date failed")
        return _booked_dates_rows(), f"❌ שגיאה (פורמט נדרש YYYY-MM-DD): {exc}", event_date, description


def on_update_booked_date(booked_id: float | None, event_date: str, description: str):
    if not booked_id:
        return _booked_dates_rows(), "❌ יש להזין מזהה תאריך לעדכון."
    try:
        ok = update_booked_date(int(booked_id), event_date=event_date, description=description or "")
        msg = f"✅ תאריך #{int(booked_id)} עודכן." if ok else "❌ לא נמצא תאריך עם מזהה זה."
        return _booked_dates_rows(), msg
    except Exception as exc:
        logger.exception("on_update_booked_date failed")
        return _booked_dates_rows(), f"❌ שגיאה (פורמט נדרש YYYY-MM-DD): {exc}"


def on_delete_booked_date(booked_id: float | None):
    if not booked_id:
        return _booked_dates_rows(), "❌ יש להזין מזהה תאריך למחיקה."
    ok = delete_booked_date(int(booked_id))
    return _booked_dates_rows(), ("✅ התאריך הוסר מהיומן." if ok else "❌ לא נמצא תאריך עם מזהה זה.")


def on_save_pricing_config(
    base_rate: float,
    mgmt_fee: float,
    sound_fee: float,
    tier_1: float,
    tier_2: float,
    tier_3: float,
    min_offset: float,
    max_offset: float,
    chuppah_base: float,
    chuppah_deduction: float,
    dj_addon: float,
    soundman_overtime: float,
    band_overtime: float,
    peak_mult: float,
    winter_mult: float,
    standard_mult: float,
    peak_months_str: str,
    winter_months_str: str,
    standard_months_str: str,
):
    try:
        save_pricing_config(
            base_rate_per_musician=base_rate,
            management_fee=mgmt_fee,
            sound_total_fee=sound_fee,
            tier_1_local=tier_1,
            tier_2_central=tier_2,
            tier_3_remote=tier_3,
            customer_range_min_offset=min_offset,
            customer_range_max_offset=max_offset,
            chuppah_only_base_price=chuppah_base,
            chuppah_only_musician_deduction=chuppah_deduction,
            dj_addon_fee=dj_addon,
            soundman_overtime_per_half_hour=soundman_overtime,
            band_overtime_per_half_hour=band_overtime,
            peak_multiplier=peak_mult,
            winter_discount_multiplier=winter_mult,
            standard_multiplier=standard_mult,
            peak_months=_parse_months_csv(peak_months_str),
            winter_months=_parse_months_csv(winter_months_str),
            standard_months=_parse_months_csv(standard_months_str),
        )
        return "✅ הגדרות המחירון נשמרו ב-rules_config.json."
    except Exception as exc:
        logger.exception("on_save_pricing_config failed")
        return f"❌ שגיאה בשמירת המחירון: {exc}"


def _get_manager_password() -> str:
    """Read MANAGER_PASSWORD from environment or project-root .env file."""
    try:
        from agents.orchestrator import _load_dotenv_if_present

        _load_dotenv_if_present()
    except ImportError:
        pass
    return (os.getenv("MANAGER_PASSWORD") or "").strip()


def _verify_manager_password(password: str | None) -> tuple[bool, str]:
    """Constant-time check against MANAGER_PASSWORD; fails closed if not configured."""
    expected = _get_manager_password()
    if not expected:
        return False, "⚠️ סיסמת מנהל לא הוגדרה (`MANAGER_PASSWORD` בקובץ `.env`). הדאשבורד נעול מטעמי אבטחה."
    provided = (password or "").strip()
    if not provided:
        return False, "❌ יש להזין סיסמת מנהל."
    if hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        return True, ""
    return False, "❌ סיסמה שגויה. נסו שוב."


def _empty_dashboard_tuple():
    """Return blank dashboard outputs so locked sessions never receive CRM data."""
    empty_html = ""
    return empty_html, [], gr.update(choices=[], value=None), "", empty_html, empty_html, empty_html


def _thresholds_values_tuple() -> tuple[Any, ...]:
    cfg = load_thresholds_config()
    blocked = cfg.get("blocked_locations")
    blocked_csv = ", ".join(str(x).strip() for x in blocked if str(x).strip()) if isinstance(blocked, list) else ""
    return (
        int(cfg.get("min_guests", 50)),
        int(cfg.get("max_guests", 1500)),
        int(cfg.get("min_band_size", 5)),
        int(cfg.get("chuppah_only_min_band_size", 3)),
        float(cfg.get("min_budget", 4000.0)),
        int(cfg.get("date_confirmation_days", 180)),
        blocked_csv,
    )


def on_save_thresholds_config(
    min_guests: float,
    max_guests: float,
    min_band_size: float,
    chuppah_min_band_size: float,
    min_budget: float,
    date_confirmation_days: float,
    blocked_locations_csv: str,
):
    try:
        blocked = [item.strip() for item in (blocked_locations_csv or "").split(",") if item.strip()]
        save_thresholds_config(
            min_guests=int(min_guests),
            max_guests=int(max_guests),
            min_band_size=int(min_band_size),
            chuppah_only_min_band_size=int(chuppah_min_band_size),
            min_budget=float(min_budget),
            date_confirmation_days=int(date_confirmation_days),
            blocked_locations=blocked,
        )
        return "✅ כללי הסף נשמרו ב-rules_config.json."
    except Exception as exc:
        logger.exception("on_save_thresholds_config failed")
        return f"❌ שגיאה בשמירת כללי הסף: {exc}"


def _empty_edit_fields_tuple():
    return "", "", "", "", "", "", None, None, "", True, "", None, None, None, ""


def _empty_management_tuple():
    # 3 tables + 16 numeric pricing fields + 3 CSV month fields + 6 numeric threshold fields + 1 blocked CSV
    return [], [], [], *(None,) * 16, "", "", "", *(None,) * 6, ""


def on_manager_login(password: str | None, status_filter: str):
    """Authenticate manager session; reveal and populate dashboard only on success."""
    ok, err_msg = _verify_manager_password(password)
    if not ok:
        return (
            False,
            gr.update(visible=True),
            gr.update(visible=False),
            "",
            err_msg,
            *_empty_dashboard_tuple(),
            *_empty_edit_fields_tuple(),
            *_empty_management_tuple(),
        )
    dash = refresh_dashboard(status_filter)
    chosen_id = dash[2].get("value") if isinstance(dash[2], dict) else None
    edit_vals = _load_lead_edit_fields(chosen_id)
    mgmt_vals = refresh_management_panels()
    return (
        True,
        gr.update(visible=False),
        gr.update(visible=True),
        "",
        "",
        *dash,
        *edit_vals,
        *mgmt_vals,
    )


def on_manager_logout():
    """Lock the manager session and wipe all sensitive CRM/DB data from the UI."""
    return (
        False,
        gr.update(visible=True),
        gr.update(visible=False),
        "",
        "🔒 התנתקת מהדאשבורד.",
        *_empty_dashboard_tuple(),
        *_empty_edit_fields_tuple(),
        *_empty_management_tuple(),
    )


def refresh_management_panels():
    """Reload musicians, venues, booked dates tables, pricing inputs, and threshold inputs from DB/config."""
    return (
        _musicians_rows(),
        _venues_rows(),
        _booked_dates_rows(),
        *_pricing_values_tuple(),
        *_thresholds_values_tuple(),
    )


def create_app() -> gr.Blocks:
    """Construct the multi-route Gradio application (/ for customers, /manager for band manager)."""
    init_db()

    # Route 1: Direct Customer Chat Link (`/`)
    with gr.Blocks(title="נציג להקת האירועים שלנו | ייעוץ והצעת מחיר") as demo:
        gr.Navbar(visible=False)
        session_state = gr.State(_new_chat_state)
        calendar_open_state = gr.State(False)
        quick_open_state = gr.State(False)

        with gr.Column(elem_classes=["wa-shell"]):
            gr.HTML(
                """
                <div class="wa-header">
                    <div>
                        <div class="wa-header-title">🎶 נציג להקת האירועים שלנו</div>
                        <div class="wa-header-sub">בדיקת תאריכים, התאמת הרכב וטווח מחיר משוער</div>
                    </div>
                    <div class="wa-online-pill">● זמין עכשיו</div>
                </div>
                """
            )

            chatbot = gr.Chatbot(
                value=[{"role": "assistant", "content": INITIAL_BOT_MESSAGE}],
                rtl=True,
                layout="bubble",
                height="calc(100dvh - 255px)",
                min_height="calc(100dvh - 255px)",
                max_height="calc(100dvh - 255px)",
                show_label=False,
                elem_classes=["wa-chatbot"],
            )

            with gr.Column(elem_classes=["wa-quick-strip"]):
                with gr.Row(elem_classes=["wa-quick-toggle-wrap"]):
                    quick_toggle_btn = gr.Button(
                        "⚡ כפתורים מהירים",
                        size="sm",
                        scale=0,
                        elem_classes=["wa-quick-toggle-btn"],
                    )

                with gr.Row(visible=False, elem_classes=["wa-quick-options-row"]) as quick_options_row:
                    date_toggle_btn = gr.Button(
                        "📅 בדיקת זמינות לתאריך",
                        size="sm",
                        elem_classes=["wa-quick-btn"],
                    )
                    quick_buttons = []
                    for label, prompt_text in QUICK_START_OPTIONS:
                        btn = gr.Button(label, size="sm", elem_classes=["wa-quick-btn"])
                        quick_buttons.append((btn, prompt_text))

                with gr.Row(visible=False, elem_classes=["wa-calendar-row"]) as calendar_row:
                    date_picker = gr.DateTime(
                        value=None,
                        include_time=False,
                        type="string",
                        label="בחרו תאריך ביומן",
                        info="לחצו על אייקון היומן לבחירת תאריך",
                        scale=3,
                    )
                    check_date_btn = gr.Button(
                        "בדוק זמינות לתאריך",
                        variant="primary",
                        size="sm",
                        scale=1,
                        min_width=135,
                    )
                    close_cal_btn = gr.Button(
                        "סגור",
                        variant="secondary",
                        size="sm",
                        scale=0,
                        min_width=70,
                    )

            with gr.Row(elem_classes=["wa-input-bar"]):
                msg_box = gr.Textbox(
                    placeholder="כתבו הודעה כאן... (למשל: היי אנחנו __, אתם פנויים ב-2027-07-15?)",
                    show_label=False,
                    scale=8,
                    container=False,
                )
                send_btn = gr.Button(
                    "שלח",
                    variant="primary",
                    scale=1,
                    min_width=90,
                    elem_classes=["wa-send-btn"],
                )
                reset_btn = gr.Button(
                    "שיחה חדשה",
                    variant="secondary",
                    scale=1,
                    min_width=125,
                    elem_classes=["wa-reset-btn"],
                )

        date_toggle_btn.click(
            fn=on_toggle_calendar,
            inputs=[calendar_open_state],
            outputs=[calendar_open_state, calendar_row, quick_open_state, quick_options_row],
        )
        quick_toggle_btn.click(
            fn=on_toggle_quick_options,
            inputs=[quick_open_state],
            outputs=[quick_open_state, quick_options_row, calendar_open_state, calendar_row],
        )
        close_cal_btn.click(
            fn=lambda: (False, gr.update(visible=False)),
            inputs=[],
            outputs=[calendar_open_state, calendar_row],
        )
        check_date_btn.click(
            fn=on_check_selected_date,
            inputs=[date_picker, chatbot, session_state],
            outputs=[chatbot, session_state, calendar_open_state, calendar_row],
        )
        date_picker.submit(
            fn=on_check_selected_date,
            inputs=[date_picker, chatbot, session_state],
            outputs=[chatbot, session_state, calendar_open_state, calendar_row],
        )
        send_btn.click(
            fn=on_customer_send,
            inputs=[msg_box, chatbot, session_state],
            outputs=[msg_box, chatbot, session_state],
        )
        msg_box.submit(
            fn=on_customer_send,
            inputs=[msg_box, chatbot, session_state],
            outputs=[msg_box, chatbot, session_state],
        )
        reset_btn.click(
            fn=on_customer_reset,
            inputs=[],
            outputs=[msg_box, chatbot, session_state],
        )
        for btn, prompt_text in quick_buttons:
            btn.click(
                fn=lambda history, state, q=prompt_text: (
                    *on_customer_send(q, history, state),
                    False,
                    gr.update(visible=False),
                ),
                inputs=[chatbot, session_state],
                outputs=[msg_box, chatbot, session_state, quick_open_state, quick_options_row],
            )

    # Route 2: Band Manager CRM Dashboard (`/manager`) — hidden from customer navbar
    with demo.route("דאשבורד מנהל", "/manager", show_in_navbar=False):
        gr.Navbar(visible=False)
        manager_auth_state = gr.State(False)

        with gr.Column(visible=True, elem_classes=["mgr-page"]) as mgr_login_box:
            gr.HTML(
                """
                <div class="mgr-header">
                    <div class="mgr-icon-badge" aria-hidden="true">🔐</div>
                    <div class="mgr-title-center">
                        <h2>כניסה ללוח בקרה למנהל הלהקה</h2>
                        <div class="mgr-subtitle">
                            הגישה לאזור הניהול, נתוני הלקוחות והתמחור מוגנת בסיסמה
                        </div>
                    </div>
                    <div class="mgr-link-pill" dir="rtl">
                        קישור ישיר ללקוחות: <a href="/" target="_blank" dir="ltr">/</a> (פתיחת צ'אט לקוח)
                    </div>
                </div>
                """,
                elem_classes=["mgr-header-wrap"],
            )
            with gr.Column(elem_classes=["mgr-login-card"]):
                mgr_password_box = gr.Textbox(
                    label="סיסמת מנהל",
                    type="password",
                    placeholder="הזינו סיסמת מנהל...",
                    rtl=True,
                )
                mgr_login_btn = gr.Button("כניסה לדאשבורד", variant="primary")
                mgr_login_msg = gr.Markdown()

        with gr.Column(visible=False, elem_classes=["mgr-page"]) as mgr_dashboard_box:
            gr.HTML(
                """
                <div class="mgr-header">
                    <div class="mgr-icon-badge" aria-hidden="true">🎛️</div>
                    <div class="mgr-title-center">
                        <h2>לוח בקרה למנהל הלהקה (CRM)</h2>
                        <div class="mgr-subtitle">
                            מעקב אחר שיחות מוכנות לאישור, עסקאות סגורות ושיחות שסוננו — כולל פירוט תמחור מדויק למנהל
                        </div>
                    </div>
                    <div class="mgr-link-pill" dir="rtl">
                        קישור ישיר ללקוחות: <a href="/" target="_blank" dir="ltr">/</a> (פתיחת צ'אט לקוח)
                    </div>
                </div>
                """,
                elem_classes=["mgr-header-wrap"],
            )

            kpi_html_box = gr.HTML()

            with gr.Row(elem_classes=["mgr-controls-row"]):
                status_filter = gr.Radio(
                    choices=FILTER_CHOICES,
                    value="הכל",
                    label="סינון לפי סטטוס שיחה",
                    scale=1,
                    elem_classes=["mgr-filter-radio"],
                )
                refresh_btn = gr.Button(
                    "🔄 רענן נתונים",
                    variant="secondary",
                    scale=0,
                    elem_classes=["mgr-refresh-btn"],
                )
                mgr_logout_btn = gr.Button(
                    "🔒 התנתק",
                    variant="secondary",
                    scale=0,
                    min_width=110,
                )

            leads_table = gr.Dataframe(
                headers=[
                    "מזהה",
                    "שם לקוח",
                    "תאריך אירוע",
                    "סוג אירוע",
                    "מיקום/אולם",
                    "אורחים",
                    "מס' נגנים",
                    "הצעה ללקוח (טווח)",
                    "מחיר מדויק (מנהל)",
                    "סטטוס",
                    "שלב בשיחה",
                ],
                datatype=["number", "str", "str", "str", "str", "str", "str", "str", "str", "str", "str"],
                type="array",
                interactive=False,
                show_search="search",
                elem_classes=["mgr-table"],
                label="רשימת שיחות ולידים (לחצו על שורה לכניסה לפרטי השיחה)",
            )

            gr.Markdown("### 🔍 פרטי שיחה נבחרת")
            with gr.Row(elem_classes=["mgr-detail-row"]):
                lead_selector = gr.Dropdown(label="בחירת שיחה מהירה", choices=[], value=None, scale=2)
                selected_title = gr.Textbox(label="כותרת שיחה", interactive=False, scale=3)

            with gr.Row(elem_classes=["mgr-detail-row"]):
                with gr.Column(scale=3):
                    detail_summary_html = gr.HTML()
                with gr.Column(scale=2):
                    detail_customer_quote_html = gr.HTML()
                    detail_manager_exact_html = gr.HTML()
                    gr.Markdown("**עדכון סטטוס עסקה:**")
                    with gr.Row(elem_classes=["mgr-detail-row"]):
                        btn_close_deal = gr.Button("סמן כסגורה ✅", variant="primary")
                        btn_cancel_deal = gr.Button("סמן כמבוטלת ❌", variant="stop")
                        btn_ready_deal = gr.Button("החזר למוכנה ⏳", variant="secondary")
                        btn_in_progress_deal = gr.Button("העבר לבתהליך 🔄", variant="secondary")
                        btn_delete_deal = gr.Button("מחק ליד 🗑️", variant="stop")

            with gr.Accordion("✏️ עריכת פרטי הליד הנבחר", open=False):
                with gr.Row():
                    e_client_name = gr.Textbox(label="שם לקוח / זוג")
                    e_client_phone = gr.Textbox(label="טלפון")
                    e_event_date = gr.Textbox(label="תאריך אירוע (YYYY-MM-DD)", placeholder="2027-07-15")
                    e_event_type = gr.Textbox(label="סוג אירוע")
                    e_wedding_format = gr.Dropdown(
                        label="פורמט אירוע",
                        choices=WEDDING_FORMAT_CHOICES,
                        value="",
                    )
                with gr.Row():
                    e_venue_name = gr.Textbox(label="מיקום / אולם")
                    e_guests_count = gr.Number(label="כמות אורחים", precision=0)
                    e_band_size = gr.Number(label="מס' נגנים", precision=0)
                    e_musical_style = gr.Textbox(label="סגנון מוזיקלי")
                with gr.Row():
                    e_requested_instruments = gr.Textbox(label="כלים מבוקשים")
                    e_sound_required = gr.Checkbox(label="כולל הגברה וסאונד", value=True)
                    e_min_price = gr.Number(label="טווח מינימום (₪)")
                    e_max_price = gr.Number(label="טווח מקסימום (₪)")
                    e_quoted_price = gr.Number(label="מחיר מדויק למנהל (₪)")
                e_conversation_summary = gr.Textbox(label="סיכום שיחה", lines=2)
                with gr.Row():
                    btn_save_lead_edits = gr.Button("💾 שמור שינויים בליד", variant="primary")
                    btn_recalc_price = gr.Button("🔄 חשב מחיר מחדש", variant="secondary")
                    edit_lead_msg = gr.Markdown()

            with (
                gr.Accordion("⚙️ ניהול מאגר נתונים ומחירון (DB + rules_config.json)", open=False),
                gr.Tabs(),
            ):
                with gr.Tab("🎻 נגנים"):
                    musicians_table = gr.Dataframe(
                        headers=["מזהה", "שם", "כלי", "תעריף (₪)", "סטטוס", "טלפון", "כתובת"],
                        datatype=["number", "str", "str", "number", "str", "str", "str"],
                        interactive=False,
                        value=[],
                    )
                    with gr.Row():
                        m_name = gr.Textbox(label="שם נגן")
                        m_inst = gr.Textbox(label="כלי נגינה")
                        m_rate = gr.Number(label="תעריף (₪)", value=1200)
                        m_status = gr.Dropdown(label="סטטוס", choices=["קבוע", "מחליף", "מיוחד"], value="קבוע")
                        m_phone = gr.Textbox(label="טלפון (אופציונלי)")
                        m_addr = gr.Textbox(label="יישוב/כתובת (אופציונלי)")
                    with gr.Row():
                        btn_add_musician = gr.Button("➕ הוסף נגן", variant="primary")
                        m_target_id = gr.Number(label="מזהה נגן לעדכון/מחיקה", precision=0)
                        m_new_rate = gr.Number(label="תעריף חדש (₪)", value=1200)
                        btn_update_musician = gr.Button("💾 עדכן תעריף בלבד")
                        btn_update_musician_full = gr.Button("✏️ עדכן את כל פרטי הנגן")
                        btn_delete_musician = gr.Button("🗑️ מחק נגן", variant="stop")
                    musician_msg = gr.Markdown()

                with gr.Tab("🏛️ אולמות"):
                    venues_table = gr.Dataframe(
                        headers=["מזהה", "שם אולם", "כתובת/עיר", "קטגוריית מרחק (1-3)", "הערות"],
                        datatype=["number", "str", "str", "number", "str"],
                        interactive=False,
                        value=[],
                    )
                    with gr.Row():
                        v_name = gr.Textbox(label="שם אולם")
                        v_addr = gr.Textbox(label="כתובת / עיר")
                        v_dist = gr.Dropdown(label="קטגוריית מרחק", choices=[1, 2, 3], value=1)
                        v_notes = gr.Textbox(label="הערות (אופציונלי)")
                    with gr.Row():
                        btn_add_venue = gr.Button("➕ הוסף אולם", variant="primary")
                        v_target_id = gr.Number(label="מזהה אולם לעדכון/מחיקה", precision=0)
                        btn_update_venue = gr.Button("✏️ עדכן פרטי אולם")
                        btn_delete_venue = gr.Button("🗑️ מחק אולם", variant="stop")
                    venue_msg = gr.Markdown()

                with gr.Tab("📅 יומן תאריכים תפוסים"):
                    booked_table = gr.Dataframe(
                        headers=["מזהה", "תאריך (YYYY-MM-DD)", "תיאור"],
                        datatype=["number", "str", "str"],
                        interactive=False,
                        value=[],
                    )
                    with gr.Row():
                        b_date = gr.Textbox(label="תאריך תפוס (YYYY-MM-DD)", placeholder="2027-08-12")
                        b_desc = gr.Textbox(label="תיאור / הערה")
                        btn_add_booked = gr.Button("➕ הוסף תאריך תפוס", variant="primary")
                        b_target_id = gr.Number(label="מזהה תאריך לעדכון/מחיקה", precision=0)
                        btn_update_booked = gr.Button("✏️ עדכן תאריך")
                        btn_delete_booked = gr.Button("🗑️ הסר תאריך", variant="stop")
                    booked_msg = gr.Markdown()

                with gr.Tab("💰 הגדרות מחירון"):
                    init_pricing = _pricing_values_tuple()
                    with gr.Row():
                        p_base = gr.Number(label="תעריף בסיס לנגן (₪)", value=init_pricing[0])
                        p_mgmt = gr.Number(label="דמי ניהול (₪)", value=init_pricing[1])
                        p_sound = gr.Number(label="עלות הגברה וסאונד (₪)", value=init_pricing[2])
                    with gr.Row():
                        p_t1 = gr.Number(label="נסיעות אזור 1 (מקומי)", value=init_pricing[3])
                        p_t2 = gr.Number(label="נסיעות אזור 2 (מרכז)", value=init_pricing[4])
                        p_t3 = gr.Number(label="נסיעות אזור 3 (מרוחק)", value=init_pricing[5])
                    with gr.Row():
                        p_min_off = gr.Number(label="מרווח תחתון לטווח לקוח (₪)", value=init_pricing[6])
                        p_max_off = gr.Number(label="מרווח עליון לטווח לקוח (₪)", value=init_pricing[7])
                    with gr.Row():
                        p_chuppah = gr.Number(label="חבילת כיסא כלה וחופה בלבד (₪)", value=init_pricing[8])
                        p_chuppah_ded = gr.Number(label="קיזוז נגן בחבילת חופה (₪)", value=init_pricing[9])
                        p_dj = gr.Number(label="תוספת DJ (₪)", value=init_pricing[10])
                        p_soundman_ot = gr.Number(label="תוספת סאונדמן לחצי שעה (₪)", value=init_pricing[11])
                        p_band_ot = gr.Number(label="תוספת להקה לחצי שעה (₪)", value=init_pricing[12])
                    with gr.Row():
                        p_peak_mult = gr.Number(label="מקדם שיא עונה", value=init_pricing[13], step=0.01)
                        p_winter_mult = gr.Number(label="מקדם הנחת חורף", value=init_pricing[14], step=0.01)
                        p_std_mult = gr.Number(label="מקדם עונה רגילה", value=init_pricing[15], step=0.01)
                    with gr.Row():
                        p_peak_months = gr.Textbox(label="חודשי שיא (מופרד בפסיקים)", value=init_pricing[16], placeholder="3, 4, 8, 9")
                        p_winter_months = gr.Textbox(label="חודשי חורף (מופרד בפסיקים)", value=init_pricing[17], placeholder="11, 12, 1, 2")
                        p_std_months = gr.Textbox(label="חודשי עונה רגילה (מופרד בפסיקים)", value=init_pricing[18], placeholder="5, 6, 7, 10")
                    btn_save_pricing = gr.Button("💾 שמור הגדרות מחירון", variant="primary")
                    pricing_msg = gr.Markdown()

                with gr.Tab("⚖️ כללי סף"):
                    init_thresholds = _thresholds_values_tuple()
                    with gr.Row():
                        t_min_guests = gr.Number(label="מינימום אורחים", value=init_thresholds[0], precision=0)
                        t_max_guests = gr.Number(label="מקסימום אורחים", value=init_thresholds[1], precision=0)
                        t_min_band = gr.Number(label="מינימום נגנים (אירוע רגיל)", value=init_thresholds[2], precision=0)
                        t_chuppah_min_band = gr.Number(label="מינימום נגנים (חופה בלבד)", value=init_thresholds[3], precision=0)
                    with gr.Row():
                        t_min_budget = gr.Number(label="תקציב מינימום (₪)", value=init_thresholds[4])
                        t_date_confirm_days = gr.Number(label="סף ימים לאישור תאריך רחוק", value=init_thresholds[5], precision=0)
                    t_blocked_locations = gr.Textbox(
                        label="אזורים / מיקומים חסומים (מופרדים בפסיקים)",
                        value=init_thresholds[6],
                        lines=2,
                    )
                    btn_save_thresholds = gr.Button("💾 שמור כללי סף", variant="primary")
                    thresholds_msg = gr.Markdown()

        dashboard_outputs = [
            kpi_html_box,
            leads_table,
            lead_selector,
            selected_title,
            detail_summary_html,
            detail_customer_quote_html,
            detail_manager_exact_html,
        ]

        edit_lead_outputs = [
            e_client_name,
            e_client_phone,
            e_event_date,
            e_event_type,
            e_wedding_format,
            e_venue_name,
            e_guests_count,
            e_band_size,
            e_musical_style,
            e_sound_required,
            e_requested_instruments,
            e_min_price,
            e_max_price,
            e_quoted_price,
            e_conversation_summary,
        ]

        management_outputs = [
            musicians_table,
            venues_table,
            booked_table,
            p_base,
            p_mgmt,
            p_sound,
            p_t1,
            p_t2,
            p_t3,
            p_min_off,
            p_max_off,
            p_chuppah,
            p_chuppah_ded,
            p_dj,
            p_soundman_ot,
            p_band_ot,
            p_peak_mult,
            p_winter_mult,
            p_std_mult,
            p_peak_months,
            p_winter_months,
            p_std_months,
            t_min_guests,
            t_max_guests,
            t_min_band,
            t_chuppah_min_band,
            t_min_budget,
            t_date_confirm_days,
            t_blocked_locations,
        ]

        auth_all_outputs = [
            manager_auth_state,
            mgr_login_box,
            mgr_dashboard_box,
            mgr_password_box,
            mgr_login_msg,
            *dashboard_outputs,
            *edit_lead_outputs,
            *management_outputs,
        ]

        mgr_login_btn.click(
            fn=on_manager_login,
            inputs=[mgr_password_box, status_filter],
            outputs=auth_all_outputs,
        )
        mgr_password_box.submit(
            fn=on_manager_login,
            inputs=[mgr_password_box, status_filter],
            outputs=auth_all_outputs,
        )
        mgr_logout_btn.click(
            fn=on_manager_logout,
            inputs=[],
            outputs=auth_all_outputs,
        )

        def _guarded_refresh(is_auth: bool, flt: str, sel_id: int | None):
            if not is_auth:
                return _empty_dashboard_tuple()
            return refresh_dashboard(flt, selected_lead_id=sel_id)

        def _guarded_edit_fields(is_auth: bool, sel_id: int | None):
            if not is_auth:
                return _empty_edit_fields_tuple()
            return _load_lead_edit_fields(sel_id)

        def _guarded_management_panels(is_auth: bool):
            if not is_auth:
                return _empty_management_tuple()
            return refresh_management_panels()

        demo.load(
            fn=lambda is_auth: _guarded_refresh(is_auth, "הכל", None),
            inputs=[manager_auth_state],
            outputs=dashboard_outputs,
        ).then(
            fn=_guarded_edit_fields,
            inputs=[manager_auth_state, lead_selector],
            outputs=edit_lead_outputs,
        ).then(
            fn=_guarded_management_panels,
            inputs=[manager_auth_state],
            outputs=management_outputs,
        )
        refresh_btn.click(
            fn=_guarded_refresh,
            inputs=[manager_auth_state, status_filter, lead_selector],
            outputs=dashboard_outputs,
        ).then(
            fn=_guarded_edit_fields,
            inputs=[manager_auth_state, lead_selector],
            outputs=edit_lead_outputs,
        ).then(
            fn=_guarded_management_panels,
            inputs=[manager_auth_state],
            outputs=management_outputs,
        )
        status_filter.change(
            fn=lambda is_auth, flt: _guarded_refresh(is_auth, flt, None),
            inputs=[manager_auth_state, status_filter],
            outputs=dashboard_outputs,
        ).then(
            fn=_guarded_edit_fields,
            inputs=[manager_auth_state, lead_selector],
            outputs=edit_lead_outputs,
        )
        leads_table.select(
            fn=on_table_select,
            inputs=[leads_table],
            outputs=[
                lead_selector,
                selected_title,
                detail_summary_html,
                detail_customer_quote_html,
                detail_manager_exact_html,
            ],
        ).then(
            fn=_load_lead_edit_fields,
            inputs=[lead_selector],
            outputs=edit_lead_outputs,
        )
        lead_selector.change(
            fn=on_dropdown_select,
            inputs=[lead_selector],
            outputs=[
                selected_title,
                detail_summary_html,
                detail_customer_quote_html,
                detail_manager_exact_html,
            ],
        ).then(
            fn=_load_lead_edit_fields,
            inputs=[lead_selector],
            outputs=edit_lead_outputs,
        )
        btn_save_lead_edits.click(
            fn=on_save_lead_details,
            inputs=[lead_selector, status_filter, *edit_lead_outputs],
            outputs=[*dashboard_outputs, edit_lead_msg],
        ).then(
            fn=_booked_dates_rows,
            inputs=[],
            outputs=[booked_table],
        )
        btn_recalc_price.click(
            fn=on_recalculate_lead_price,
            inputs=[lead_selector, status_filter, *edit_lead_outputs],
            outputs=[*dashboard_outputs, e_min_price, e_max_price, e_quoted_price, edit_lead_msg],
        ).then(
            fn=_booked_dates_rows,
            inputs=[],
            outputs=[booked_table],
        )
        for status_btn, target_status in (
            (btn_close_deal, STATUS_CLOSED),
            (btn_cancel_deal, STATUS_CANCELLED),
            (btn_ready_deal, STATUS_READY),
            (btn_in_progress_deal, STATUS_IN_PROGRESS),
        ):
            status_btn.click(
                fn=lambda lid, flt, st=target_status: on_change_lead_status(lid, st, flt),
                inputs=[lead_selector, status_filter],
                outputs=dashboard_outputs,
            ).then(
                fn=_booked_dates_rows,
                inputs=[],
                outputs=[booked_table],
            )

        btn_delete_deal.click(
            fn=on_delete_lead,
            inputs=[lead_selector, status_filter],
            outputs=dashboard_outputs,
        ).then(
            fn=_booked_dates_rows,
            inputs=[],
            outputs=[booked_table],
        )

        btn_add_musician.click(
            fn=on_add_musician,
            inputs=[m_name, m_inst, m_rate, m_status, m_phone, m_addr],
            outputs=[musicians_table, musician_msg, m_name, m_inst, m_rate, m_status, m_phone, m_addr],
        )
        btn_update_musician.click(
            fn=on_update_musician_rate,
            inputs=[m_target_id, m_new_rate],
            outputs=[musicians_table, musician_msg],
        )
        btn_update_musician_full.click(
            fn=on_update_musician_full,
            inputs=[m_target_id, m_name, m_inst, m_rate, m_status, m_phone, m_addr],
            outputs=[musicians_table, musician_msg],
        )
        btn_delete_musician.click(
            fn=on_delete_musician,
            inputs=[m_target_id],
            outputs=[musicians_table, musician_msg],
        )
        btn_add_venue.click(
            fn=on_add_venue,
            inputs=[v_name, v_addr, v_dist, v_notes],
            outputs=[venues_table, venue_msg, v_name, v_addr, v_dist, v_notes],
        )
        btn_update_venue.click(
            fn=on_update_venue,
            inputs=[v_target_id, v_name, v_addr, v_dist, v_notes],
            outputs=[venues_table, venue_msg],
        )
        btn_delete_venue.click(
            fn=on_delete_venue,
            inputs=[v_target_id],
            outputs=[venues_table, venue_msg],
        )
        btn_add_booked.click(
            fn=on_add_booked_date,
            inputs=[b_date, b_desc],
            outputs=[booked_table, booked_msg, b_date, b_desc],
        )
        btn_update_booked.click(
            fn=on_update_booked_date,
            inputs=[b_target_id, b_date, b_desc],
            outputs=[booked_table, booked_msg],
        )
        btn_delete_booked.click(
            fn=on_delete_booked_date,
            inputs=[b_target_id],
            outputs=[booked_table, booked_msg],
        )
        btn_save_pricing.click(
            fn=on_save_pricing_config,
            inputs=[
                p_base,
                p_mgmt,
                p_sound,
                p_t1,
                p_t2,
                p_t3,
                p_min_off,
                p_max_off,
                p_chuppah,
                p_chuppah_ded,
                p_dj,
                p_soundman_ot,
                p_band_ot,
                p_peak_mult,
                p_winter_mult,
                p_std_mult,
                p_peak_months,
                p_winter_months,
                p_std_months,
            ],
            outputs=[pricing_msg],
        )
        btn_save_thresholds.click(
            fn=on_save_thresholds_config,
            inputs=[
                t_min_guests,
                t_max_guests,
                t_min_band,
                t_chuppah_min_band,
                t_min_budget,
                t_date_confirm_days,
                t_blocked_locations,
            ],
            outputs=[thresholds_msg],
        )

    return demo


if __name__ == "__main__":
    app = create_app()
    app.launch(css=APP_CSS, theme=gr.themes.Soft())
