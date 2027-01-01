"""Database & Lead Persistence Module (logic/database.py).

Core Responsibility:
--------------------
Relational SQLite schema initialization, safe additive migrations, and
deterministic read/write operations for leads, CRM dashboard views, and
calendar/pricing reference lookups.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)


class DatabaseError(sqlite3.Error):
    """Domain-level SQLite error raised when a database operation fails."""


@contextmanager
def _db_connection(
    db_path: str | Path | None = None,
    *,
    row_factory: Any = None,
) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with timeout, rollback on error, and guaranteed close."""
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(get_db_path(db_path), timeout=10.0)
        if row_factory is not None:
            conn.row_factory = row_factory
        yield conn
    except sqlite3.Error as exc:
        if conn is not None:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
        logger.exception("SQLite operation failed: %s", exc)
        raise
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

# Canonical UI / DB lead statuses
STATUS_READY = "ממתין לאישור"   # שיחות "מוכנות" - הסתיימו בהצעת מחיר ראשונית וממתינות למנהל
STATUS_CLOSED = "סגורה"          # שיחות "סגורות" - עסקה נסגרה סופית ע"י מנהל הלהקה
STATUS_CANCELLED = "מבוטלת"      # שיחות "מבוטלות" - סוננו עקב אילוצים (תאריך תפוס / חריגת סף)

# Live in-progress conversation tracking (enabled)
STATUS_IN_PROGRESS = "בתהליך"   # שיחות פעילות שעדיין בתהליך מול הלקוח
ENABLE_IN_PROGRESS_TRACKING = True

ACTIVE_DASHBOARD_STATUSES: tuple[str, ...] = (
    STATUS_READY,
    STATUS_CLOSED,
    STATUS_CANCELLED,
)

STATUS_ALIASES: dict[str, str] = {
    "qualified": STATUS_READY,
    "ready": STATUS_READY,
    "מוכנה": STATUS_READY,
    "מוכנות": STATUS_READY,
    "ממתין לאישור": STATUS_READY,
    "closed": STATUS_CLOSED,
    "סגורה": STATUS_CLOSED,
    "סגורות": STATUS_CLOSED,
    "disqualified": STATUS_CANCELLED,
    "cancelled": STATUS_CANCELLED,
    "מבוטלת": STATUS_CANCELLED,
    "מבוטלות": STATUS_CANCELLED,
    "in_progress": STATUS_IN_PROGRESS,
    "בתהליך": STATUS_IN_PROGRESS,
}


def get_db_path(custom_path: str | Path | None = None) -> Path:
    """Resolve SQLite database path relative to project root."""
    if custom_path:
        return Path(custom_path)
    data_db = Path(__file__).resolve().parent.parent / "data" / "band_data.db"
    if data_db.exists():
        return data_db
    return data_db


def normalize_status(status: str | None) -> str:
    """Normalize incoming status string (English/Hebrew) to canonical Hebrew status."""
    if not status:
        return STATUS_READY
    cleaned = status.strip()
    return STATUS_ALIASES.get(cleaned.lower(), STATUS_ALIASES.get(cleaned, cleaned))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _ensure_lead_columns(cursor: sqlite3.Cursor) -> None:
    """Safely add CRM detail columns to `leads` without breaking existing rows or seed_data.py."""
    cursor.execute("PRAGMA table_info(leads)")
    existing_cols = {row[1] for row in cursor.fetchall()}

    migrations = {
        "min_price": "REAL",
        "max_price": "REAL",
        "price_breakdown": "TEXT",
        "conversation_summary": "TEXT",
        "disqualification_reason": "TEXT",
        "guests_count": "INTEGER",
        "musical_style": "TEXT",
        "band_size": "INTEGER",
        "sound_required": "INTEGER DEFAULT 1",
        "updated_at": "TEXT",
        "session_id": "TEXT",
        "conversation_stage": "TEXT",
        "wedding_format": "TEXT",
    }
    for col_name, col_type in migrations.items():
        if col_name not in existing_cols:
            cursor.execute(f"ALTER TABLE leads ADD COLUMN {col_name} {col_type}")


def init_db(db_path: str | Path | None = None) -> None:
    """Initialize all 4 core tables and run additive schema migrations."""
    resolved = get_db_path(db_path)
    conn = sqlite3.connect(resolved)
    cursor = conn.cursor()

    # 1. טבלת נגנים
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS musicians (
        id_musician INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        phone TEXT,
        address TEXT,
        instrument TEXT NOT NULL,
        rate REAL NOT NULL,
        status TEXT,
        notes TEXT
    )
    """)

    # 2. טבלת אולמות
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS venues (
        id_venue INTEGER PRIMARY KEY AUTOINCREMENT,
        venue_name TEXT NOT NULL,
        address TEXT NOT NULL,
        distance_category INTEGER CHECK(distance_category IN (1, 2, 3)) NOT NULL,
        notes TEXT
    )
    """)

    # 3. יומן תאריכים תפוסים (לצורך סינון זמינות)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS booked_dates (
        id_booked INTEGER PRIMARY KEY AUTOINCREMENT,
        event_date TEXT NOT NULL UNIQUE,
        description TEXT
    )
    """)

    # 4. טבלת לידים נכנסים (הלב של ה-MVP)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS leads (
        id_lead INTEGER PRIMARY KEY AUTOINCREMENT,
        client_name TEXT,
        client_phone TEXT,
        event_date TEXT,
        event_type TEXT,
        venue_name TEXT,
        requested_instruments TEXT,
        quoted_price REAL,
        chat_transcript TEXT,
        status TEXT DEFAULT 'ממתין לאישור',
        min_price REAL,
        max_price REAL,
        price_breakdown TEXT,
        conversation_summary TEXT,
        disqualification_reason TEXT,
        guests_count INTEGER,
        musical_style TEXT,
        band_size INTEGER,
        sound_required INTEGER DEFAULT 1,
        updated_at TEXT,
        session_id TEXT,
        conversation_stage TEXT
    )
    """)

    _ensure_lead_columns(cursor)
    conn.commit()
    conn.close()


def _format_transcript(transcript: str | list[dict[str, Any]]) -> str:
    """Convert structured chat messages or plain text into readable UTF-8 transcript text."""
    if isinstance(transcript, str):
        return transcript
    lines: list[str] = []
    for msg in transcript:
        role = msg.get("role", "user")
        speaker = "לקוח" if role == "user" else "סוכן הלהקה"
        content = msg.get("content", "")
        if isinstance(content, list):
            parts = [str(item.get("text", item)) if isinstance(item, dict) else str(item) for item in content]
            content = " ".join(parts)
        lines.append(f"{speaker}: {content}")
    return "\n".join(lines)


def save_lead(
    client_name: str,
    lead_input: dict[str, Any],
    status: str,
    transcript: str | list[dict[str, Any]],
    backend_response: dict[str, Any],
    *,
    client_phone: str = "",
    requested_instruments: str = "",
    conversation_summary: str = "",
    session_id: str | None = None,
    conversation_stage: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Persist a qualified or disqualified lead per Section 8.3 of DESIGN.md.

    If `session_id` matches an existing in-progress lead row, upgrades that row
    in-place instead of creating a duplicate record.
    """
    init_db(db_path)
    resolved = get_db_path(db_path)
    canonical_status = normalize_status(status)

    price_range = backend_response.get("customer_price_range") or {}
    breakdown = backend_response.get("manager_exact_breakdown") or {}
    min_price = price_range.get("min_price")
    max_price = price_range.get("max_price")
    exact_total = breakdown.get("total_exact_price")
    disqualification_reason = backend_response.get("disqualification_reason")

    transcript_text = _format_transcript(transcript)
    breakdown_json = json.dumps(breakdown, ensure_ascii=False) if breakdown else None
    now_iso = _utc_now_iso()
    resolved_stage = conversation_stage or (
        "נפסל / סונן (לא עומד בתנאים)"
        if canonical_status == STATUS_CANCELLED
        else "אושר והועבר למנהל"
    )

    values = (
        client_name or lead_input.get("client_name") or "לקוח ללא שם",
        client_phone or lead_input.get("client_phone") or "",
        lead_input.get("event_date") or "",
        lead_input.get("event_type") or "",
        lead_input.get("city") or lead_input.get("venue_name") or "",
        requested_instruments or lead_input.get("requested_instruments") or "",
        exact_total,
        transcript_text,
        canonical_status,
        min_price,
        max_price,
        breakdown_json,
        conversation_summary or "",
        disqualification_reason,
        lead_input.get("guests_count"),
        lead_input.get("musical_style") or "",
        lead_input.get("band_size"),
        1 if lead_input.get("sound_required", True) else 0,
        now_iso,
        session_id or "",
        resolved_stage,
        lead_input.get("wedding_format") or backend_response.get("wedding_format") or "",
    )

    conn = sqlite3.connect(resolved)
    cursor = conn.cursor()

    existing_id = None
    deduplicated = False
    if session_id:
        cursor.execute(
            "SELECT id_lead FROM leads WHERE session_id = ? ORDER BY id_lead DESC LIMIT 1",
            (session_id,),
        )
        row = cursor.fetchone()
        if row:
            existing_id = int(row[0])

    if existing_id is None:
        raw_phone = str(client_phone or lead_input.get("client_phone") or "")
        phone_digits = "".join(ch for ch in raw_phone if ch.isdigit())
        event_date_val = str(lead_input.get("event_date") or "").strip()
        if len(phone_digits) >= 7 and event_date_val:
            cursor.execute(
                """
                SELECT id_lead FROM leads
                WHERE event_date = ?
                  AND REPLACE(REPLACE(REPLACE(COALESCE(client_phone, ''), '-', ''), ' ', ''), '+', '') = ?
                ORDER BY id_lead DESC LIMIT 1
                """,
                (event_date_val, phone_digits),
            )
            dup_row = cursor.fetchone()
            if dup_row:
                existing_id = int(dup_row[0])
                deduplicated = True

    if existing_id is not None:
        cursor.execute(
            """
            UPDATE leads SET
                client_name = ?, client_phone = ?, event_date = ?, event_type = ?, venue_name = ?,
                requested_instruments = ?, quoted_price = ?, chat_transcript = ?, status = ?,
                min_price = ?, max_price = ?, price_breakdown = ?, conversation_summary = ?,
                disqualification_reason = ?, guests_count = ?, musical_style = ?, band_size = ?,
                sound_required = ?, updated_at = ?, session_id = ?, conversation_stage = ?,
                wedding_format = ?
            WHERE id_lead = ?
            """,
            (*values, existing_id),
        )
        lead_id = existing_id
    else:
        cursor.execute(
            """
            INSERT INTO leads (
                client_name, client_phone, event_date, event_type, venue_name,
                requested_instruments, quoted_price, chat_transcript, status,
                min_price, max_price, price_breakdown, conversation_summary,
                disqualification_reason, guests_count, musical_style, band_size,
                sound_required, updated_at, session_id, conversation_stage, wedding_format
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )
        lead_id = cursor.lastrowid

    conn.commit()
    conn.close()
    result: dict[str, Any] = {"saved": True, "lead_id": lead_id}
    if deduplicated:
        result["deduplicated"] = True
    return result


def _row_to_lead_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a SQLite Row from `leads` into a rich UI-ready dictionary."""
    data = dict(row)
    data["status"] = normalize_status(data.get("status"))

    raw_breakdown = data.get("price_breakdown")
    breakdown: dict[str, Any] = {}
    if raw_breakdown:
        try:
            breakdown = json.loads(raw_breakdown)
        except json.JSONDecodeError:
            breakdown = {}
    data["breakdown_dict"] = breakdown

    # Backwards-compatible fallback for rows inserted by seed_data.py without min/max/breakdown
    quoted = data.get("quoted_price")
    if data.get("min_price") is None and quoted is not None and data["status"] != STATUS_CANCELLED:
        data["min_price"] = float(quoted)
        data["max_price"] = round(float(quoted) * 1.15, 0)

    return data


def get_leads(
    status_filter: str | None = None,
    *,
    include_in_progress: bool = False,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Fetch leads for the Manager CRM Dashboard ordered newest first."""
    init_db(db_path)
    resolved = get_db_path(db_path)
    conn = sqlite3.connect(resolved)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    allowed_statuses = list(ACTIVE_DASHBOARD_STATUSES)
    if include_in_progress and ENABLE_IN_PROGRESS_TRACKING:
        allowed_statuses.append(STATUS_IN_PROGRESS)

    if status_filter and status_filter not in ("הכל", "all", "ALL"):
        canonical = normalize_status(status_filter)
        if canonical == STATUS_IN_PROGRESS and not (include_in_progress and ENABLE_IN_PROGRESS_TRACKING):
            conn.close()
            return []
        cursor.execute(
            "SELECT * FROM leads WHERE status = ? ORDER BY id_lead DESC",
            (canonical,),
        )
    else:
        placeholders = ",".join("?" for _ in allowed_statuses)
        cursor.execute(
            f"SELECT * FROM leads WHERE status IN ({placeholders}) ORDER BY id_lead DESC",
            tuple(allowed_statuses),
        )

    rows = cursor.fetchall()
    conn.close()
    return [_row_to_lead_dict(r) for r in rows]


def get_lead_by_id(lead_id: int, db_path: str | Path | None = None) -> dict[str, Any] | None:
    """Fetch a single lead record with parsed pricing breakdown."""
    init_db(db_path)
    resolved = get_db_path(db_path)
    conn = sqlite3.connect(resolved)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM leads WHERE id_lead = ?", (int(lead_id),))
    row = cursor.fetchone()
    conn.close()
    return _row_to_lead_dict(row) if row else None


def _build_closed_booking_description(lead_id: int, row: sqlite3.Row) -> str:
    """Build a detailed booked_dates description for a closed lead, tagged with [lead:#id]."""
    parts = [f"אירוע סגור [lead:#{int(lead_id)}]"]
    if row["client_name"]:
        parts.append(str(row["client_name"]).strip())
    if row["event_type"]:
        parts.append(str(row["event_type"]).strip())
    if row["venue_name"]:
        parts.append(f"אולם: {str(row['venue_name']).strip()}")
    if row["guests_count"]:
        parts.append(f"{int(row['guests_count'])} אורחים")
    if row["band_size"]:
        parts.append(f"{int(row['band_size'])} נגנים")
    if row["client_phone"]:
        parts.append(f"טל: {str(row['client_phone']).strip()}")
    return " | ".join(parts)


def get_booked_date_conflict(
    event_date: str,
    *,
    exclude_lead_id: int | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Return an existing booked_dates row for event_date if held by another booking/lead."""
    cleaned = (event_date or "").strip()
    if not cleaned:
        return None
    init_db(db_path)
    conn = sqlite3.connect(get_db_path(db_path))
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    if exclude_lead_id is not None:
        cursor.execute(
            """
            SELECT id_booked, event_date, description
            FROM booked_dates
            WHERE event_date = ? AND COALESCE(description, '') NOT LIKE ?
            LIMIT 1
            """,
            (cleaned, f"%[lead:#{int(exclude_lead_id)}]%"),
        )
    else:
        cursor.execute(
            "SELECT id_booked, event_date, description FROM booked_dates WHERE event_date = ? LIMIT 1",
            (cleaned,),
        )
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def update_lead_status(
    lead_id: int,
    new_status: str,
    db_path: str | Path | None = None,
) -> bool:
    """Update lead status from the Manager Dashboard and sync booked_dates on close/reopen."""
    init_db(db_path)
    resolved = get_db_path(db_path)
    canonical = normalize_status(new_status)
    conn = sqlite3.connect(resolved)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT status, client_name, client_phone, event_date, event_type, venue_name, guests_count, band_size
        FROM leads
        WHERE id_lead = ?
        """,
        (int(lead_id),),
    )
    lead_row = cursor.fetchone()
    if lead_row is None:
        conn.close()
        return False

    prev_status = normalize_status(lead_row["status"])
    cursor.execute(
        "UPDATE leads SET status = ?, updated_at = ? WHERE id_lead = ?",
        (canonical, _utc_now_iso(), int(lead_id)),
    )
    changed = cursor.rowcount > 0

    event_date = (lead_row["event_date"] or "").strip()
    lead_tag = f"%[lead:#{int(lead_id)}]%"

    if canonical == STATUS_CLOSED and event_date:
        desc = _build_closed_booking_description(int(lead_id), lead_row)
        cursor.execute(
            "SELECT id_booked, event_date FROM booked_dates WHERE description LIKE ? LIMIT 1",
            (lead_tag,),
        )
        own_booking = cursor.fetchone()
        if own_booking is not None:
            cursor.execute(
                "UPDATE booked_dates SET event_date = ?, description = ? WHERE id_booked = ?",
                (event_date, desc, int(own_booking["id_booked"])),
            )
        else:
            cursor.execute(
                "INSERT OR IGNORE INTO booked_dates (event_date, description) VALUES (?, ?)",
                (event_date, desc),
            )
    elif prev_status == STATUS_CLOSED and canonical != STATUS_CLOSED:
        cursor.execute(
            "DELETE FROM booked_dates WHERE description LIKE ?",
            (lead_tag,),
        )

    conn.commit()
    conn.close()
    return changed


def get_lead_statistics(
    *,
    include_in_progress: bool = False,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return simple status counts and conversion rate for Dashboard KPI cards."""
    leads = get_leads(include_in_progress=include_in_progress, db_path=db_path)
    counts = {
        "total": len(leads),
        "ready": sum(1 for lead in leads if lead["status"] == STATUS_READY),
        "closed": sum(1 for lead in leads if lead["status"] == STATUS_CLOSED),
        "cancelled": sum(1 for lead in leads if lead["status"] == STATUS_CANCELLED),
        "in_progress": sum(1 for lead in leads if lead["status"] == STATUS_IN_PROGRESS),
    }
    decided = counts["closed"] + counts["cancelled"] + counts["ready"]
    counts["close_rate_pct"] = round((counts["closed"] / decided) * 100, 1) if decided else 0.0
    return counts


def upsert_in_progress_lead(
    session_id: str,
    lead_input: dict[str, Any],
    transcript: str | list[dict[str, Any]],
    conversation_summary: str,
    conversation_stage: str,
    *,
    backend_response: dict[str, Any] | None = None,
    reopen_if_cancelled: bool = False,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create or update a live 'בתהליך' conversation record for a chat session."""
    if not ENABLE_IN_PROGRESS_TRACKING or not session_id:
        return {"saved": False, "lead_id": None}

    init_db(db_path)
    resolved = get_db_path(db_path)
    now_iso = _utc_now_iso()
    transcript_text = _format_transcript(transcript)

    resp = backend_response or {}
    price_range = resp.get("customer_price_range") or {}
    breakdown = resp.get("manager_exact_breakdown") or {}
    min_price = price_range.get("min_price")
    max_price = price_range.get("max_price")
    exact_total = breakdown.get("total_exact_price")
    breakdown_json = json.dumps(breakdown, ensure_ascii=False) if breakdown else None

    conn = sqlite3.connect(resolved)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id_lead, status FROM leads WHERE session_id = ? ORDER BY id_lead DESC LIMIT 1",
        (session_id,),
    )
    row = cursor.fetchone()

    client_name = lead_input.get("client_name") or "לקוח בשיחה פעילה"
    client_phone = lead_input.get("client_phone") or ""
    event_date = lead_input.get("event_date") or ""
    event_type = lead_input.get("event_type") or ""
    city = lead_input.get("city") or lead_input.get("venue_name") or ""
    guests_count = lead_input.get("guests_count")
    musical_style = lead_input.get("musical_style") or ""
    band_size = lead_input.get("band_size")
    sound_required = 1 if lead_input.get("sound_required", True) else 0

    if row is not None:
        lead_id = int(row[0])
        current_status = normalize_status(row[1])
        if current_status == STATUS_IN_PROGRESS or (
            reopen_if_cancelled and current_status == STATUS_CANCELLED
        ):
            next_status = STATUS_IN_PROGRESS
        else:
            next_status = current_status
        clear_disq = reopen_if_cancelled and current_status == STATUS_CANCELLED
        cursor.execute(
            """
            UPDATE leads SET
                client_name = ?, client_phone = ?, event_date = ?, event_type = ?, venue_name = ?,
                quoted_price = COALESCE(?, quoted_price),
                chat_transcript = ?, status = ?,
                min_price = COALESCE(?, min_price),
                max_price = COALESCE(?, max_price),
                price_breakdown = COALESCE(?, price_breakdown),
                conversation_summary = ?,
                disqualification_reason = CASE WHEN ? THEN NULL ELSE disqualification_reason END,
                guests_count = ?, musical_style = ?, band_size = ?,
                sound_required = ?, updated_at = ?, conversation_stage = ?
            WHERE id_lead = ?
            """,
            (
                client_name,
                client_phone,
                event_date,
                event_type,
                city,
                exact_total,
                transcript_text,
                next_status,
                min_price,
                max_price,
                breakdown_json,
                conversation_summary,
                1 if clear_disq else 0,
                guests_count,
                musical_style,
                band_size,
                sound_required,
                now_iso,
                conversation_stage,
                lead_id,
            ),
        )
    else:
        cursor.execute(
            """
            INSERT INTO leads (
                client_name, client_phone, event_date, event_type, venue_name,
                requested_instruments, quoted_price, chat_transcript, status,
                min_price, max_price, price_breakdown, conversation_summary,
                disqualification_reason, guests_count, musical_style, band_size,
                sound_required, updated_at, session_id, conversation_stage
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                client_name,
                client_phone,
                event_date,
                event_type,
                city,
                "",
                exact_total,
                transcript_text,
                STATUS_IN_PROGRESS,
                min_price,
                max_price,
                breakdown_json,
                conversation_summary,
                None,
                guests_count,
                musical_style,
                band_size,
                sound_required,
                now_iso,
                session_id,
                conversation_stage,
            ),
        )
        lead_id = cursor.lastrowid

    conn.commit()
    conn.close()
    return {"saved": True, "lead_id": lead_id}


def update_lead_transcript(
    session_id: str,
    transcript: str | list[dict[str, Any]],
    db_path: str | Path | None = None,
) -> bool:
    """Update chat_transcript for an existing session lead without changing its status."""
    if not session_id:
        return False
    init_db(db_path)
    resolved = get_db_path(db_path)
    transcript_text = _format_transcript(transcript)
    conn = sqlite3.connect(resolved)
    cursor = conn.cursor()
    cursor.execute(
        """
        UPDATE leads
        SET chat_transcript = ?, updated_at = ?
        WHERE id_lead = (
            SELECT id_lead FROM leads WHERE session_id = ? ORDER BY id_lead DESC LIMIT 1
        )
        """,
        (transcript_text, _utc_now_iso(), session_id),
    )
    changed = cursor.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def upsert_active_conversation_stub(session_id: str, state: dict[str, Any]) -> None:
    """Backwards-compatible wrapper that persists live 'בתהליך' sessions."""
    if not ENABLE_IN_PROGRESS_TRACKING:
        return
    upsert_in_progress_lead(
        session_id=session_id,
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
        transcript=state.get("transcript", []),
        conversation_summary=state.get("conversation_summary", ""),
        conversation_stage=state.get("conversation_stage", "שיחה בתהליך"),
        backend_response=state.get("last_quote"),
    )


def _connect_readonly(resolved: Path) -> sqlite3.Connection:
    """Open an existing SQLite database in strict read-only URI mode."""
    return sqlite3.connect(f"{resolved.resolve().as_uri()}?mode=ro", uri=True)


def _escape_like(term: str) -> str:
    """Escape SQLite LIKE wildcard characters so user terms match literally."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _build_musicians_where(
    *,
    instrument: str | None = None,
    name: str | None = None,
    status: str | None = None,
    query: str | None = None,
    include_sound_crew: bool = False,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []

    if not include_sound_crew:
        clauses.append("instrument != ?")
        params.append("סאונדמן")
    if instrument and instrument.strip():
        clauses.append("instrument LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(instrument.strip())}%")
    if name and name.strip():
        clauses.append("name LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(name.strip())}%")
    if status and status.strip():
        clauses.append("status LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(status.strip())}%")
    if query and query.strip():
        q = f"%{_escape_like(query.strip())}%"
        clauses.append("(name LIKE ? ESCAPE '\\' OR instrument LIKE ? ESCAPE '\\' OR notes LIKE ? ESCAPE '\\')")
        params.extend([q, q, q])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, params


def count_musicians(
    *,
    instrument: str | None = None,
    name: str | None = None,
    status: str | None = None,
    query: str | None = None,
    include_sound_crew: bool = False,
    db_path: str | Path | None = None,
) -> int:
    """Return total count of musicians matching the given filters (read-only)."""
    resolved = get_db_path(db_path)
    if not resolved.exists():
        return 0
    where_sql, params = _build_musicians_where(
        instrument=instrument,
        name=name,
        status=status,
        query=query,
        include_sound_crew=include_sound_crew,
    )
    conn = _connect_readonly(resolved)
    try:
        row = conn.execute(f"SELECT COUNT(*) FROM musicians {where_sql}", tuple(params)).fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def get_musicians(
    *,
    instrument: str | None = None,
    name: str | None = None,
    status: str | None = None,
    query: str | None = None,
    include_sound_crew: bool = False,
    limit: int = 50,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Read-only lookup of band musicians and rates (excludes private PII and sound-crew pay)."""
    resolved = get_db_path(db_path)
    if not resolved.exists():
        return []

    safe_limit = max(1, min(int(limit), 100))
    where_sql, params = _build_musicians_where(
        instrument=instrument,
        name=name,
        status=status,
        query=query,
        include_sound_crew=include_sound_crew,
    )
    sql = (
        f"SELECT name, instrument, rate, status, notes "
        f"FROM musicians {where_sql} ORDER BY id_musician ASC LIMIT ?"
    )
    params.append(safe_limit)

    conn = _connect_readonly(resolved)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [
            {
                "name": r["name"],
                "instrument": r["instrument"],
                "rate": float(r["rate"]),
                "status": r["status"] or "",
                "notes": r["notes"] or "",
            }
            for r in rows
        ]
    finally:
        conn.close()


def _build_venues_where(
    *,
    query: str | None = None,
    distance_category: int | None = None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []

    if query and query.strip():
        q = f"%{_escape_like(query.strip())}%"
        clauses.append("(venue_name LIKE ? ESCAPE '\\' OR address LIKE ? ESCAPE '\\' OR notes LIKE ? ESCAPE '\\')")
        params.extend([q, q, q])
    if distance_category is not None:
        clauses.append("distance_category = ?")
        params.append(int(distance_category))

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, params


def count_venues(
    *,
    query: str | None = None,
    distance_category: int | None = None,
    db_path: str | Path | None = None,
) -> int:
    """Return total count of venues matching the given filters (read-only)."""
    resolved = get_db_path(db_path)
    if not resolved.exists():
        return 0
    where_sql, params = _build_venues_where(query=query, distance_category=distance_category)
    conn = _connect_readonly(resolved)
    try:
        row = conn.execute(f"SELECT COUNT(*) FROM venues {where_sql}", tuple(params)).fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def get_venues(
    *,
    query: str | None = None,
    distance_category: int | None = None,
    limit: int = 50,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Read-only lookup of recognized venues, addresses, and travel distance categories."""
    resolved = get_db_path(db_path)
    if not resolved.exists():
        return []

    safe_limit = max(1, min(int(limit), 100))
    where_sql, params = _build_venues_where(query=query, distance_category=distance_category)
    sql = (
        f"SELECT venue_name, address, distance_category, notes "
        f"FROM venues {where_sql} ORDER BY id_venue ASC LIMIT ?"
    )
    params.append(safe_limit)

    conn = _connect_readonly(resolved)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [
            {
                "venue_name": r["venue_name"],
                "address": r["address"],
                "distance_category": int(r["distance_category"]),
                "notes": r["notes"] or "",
            }
            for r in rows
        ]
    finally:
        conn.close()


def update_lead_details(
    lead_id: int,
    *,
    client_name: str = "",
    client_phone: str = "",
    event_date: str = "",
    event_type: str = "",
    venue_name: str = "",
    guests_count: int | None = None,
    band_size: int | None = None,
    musical_style: str = "",
    sound_required: bool = True,
    requested_instruments: str = "",
    min_price: float | None = None,
    max_price: float | None = None,
    quoted_price: float | None = None,
    conversation_summary: str = "",
    wedding_format: str = "",
    price_breakdown: dict[str, Any] | str | None = None,
    db_path: str | Path | None = None,
) -> bool:
    """Update editable lead fields from the Manager Dashboard without changing status or transcript."""
    cleaned_date = (event_date or "").strip()
    if cleaned_date:
        datetime.strptime(cleaned_date, "%Y-%m-%d")

    init_db(db_path)
    conn = sqlite3.connect(get_db_path(db_path))
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        "SELECT status, event_date, quoted_price, price_breakdown FROM leads WHERE id_lead = ?",
        (int(lead_id),),
    )
    existing_row = cursor.fetchone()
    if existing_row is None:
        conn.close()
        return False

    lead_status = normalize_status(existing_row["status"])
    old_quoted_price = existing_row["quoted_price"]
    old_breakdown_raw = existing_row["price_breakdown"]
    new_quoted_val = float(quoted_price) if quoted_price is not None else None
    new_breakdown_raw = old_breakdown_raw

    if lead_status == STATUS_CLOSED and cleaned_date:
        cursor.execute(
            """
            SELECT description FROM booked_dates
            WHERE event_date = ? AND COALESCE(description, '') NOT LIKE ?
            LIMIT 1
            """,
            (cleaned_date, f"%[lead:#{int(lead_id)}]%"),
        )
        conflict = cursor.fetchone()
        if conflict is not None:
            conflict_desc = (conflict["description"] or "ללא תיאור").strip()
            conn.close()
            raise ValueError(
                f"התאריך {cleaned_date} כבר תפוס ביומן ({conflict_desc}). שחררו את התאריך או בחרו תאריך אחר."
            )

    if price_breakdown is not None:
        if isinstance(price_breakdown, dict):
            new_breakdown_raw = json.dumps(price_breakdown, ensure_ascii=False)
        else:
            new_breakdown_raw = str(price_breakdown)
    else:
        price_changed = (
            (old_quoted_price is None) != (new_quoted_val is None)
            or (
                old_quoted_price is not None
                and new_quoted_val is not None
                and round(float(old_quoted_price), 2) != round(new_quoted_val, 2)
            )
        )
        if price_changed:
            if new_quoted_val is None:
                new_breakdown_raw = None
            elif old_breakdown_raw:
                try:
                    parsed_bd = json.loads(old_breakdown_raw)
                    if isinstance(parsed_bd, dict):
                        parsed_bd["total_exact_price"] = round(new_quoted_val, 2)
                        parsed_bd["manual_override"] = True
                        new_breakdown_raw = json.dumps(parsed_bd, ensure_ascii=False)
                    else:
                        new_breakdown_raw = None
                except json.JSONDecodeError:
                    new_breakdown_raw = None

    cursor.execute(
        """
        UPDATE leads SET
            client_name = ?,
            client_phone = ?,
            event_date = ?,
            event_type = ?,
            venue_name = ?,
            guests_count = ?,
            band_size = ?,
            musical_style = ?,
            sound_required = ?,
            requested_instruments = ?,
            min_price = ?,
            max_price = ?,
            quoted_price = ?,
            price_breakdown = ?,
            conversation_summary = ?,
            wedding_format = ?,
            updated_at = ?
        WHERE id_lead = ?
        """,
        (
            (client_name or "").strip(),
            (client_phone or "").strip(),
            cleaned_date,
            (event_type or "").strip(),
            (venue_name or "").strip(),
            int(guests_count) if guests_count is not None else None,
            int(band_size) if band_size is not None else None,
            (musical_style or "").strip(),
            1 if sound_required else 0,
            (requested_instruments or "").strip(),
            float(min_price) if min_price is not None else None,
            float(max_price) if max_price is not None else None,
            new_quoted_val,
            new_breakdown_raw,
            (conversation_summary or "").strip(),
            (wedding_format or "").strip(),
            _utc_now_iso(),
            int(lead_id),
        ),
    )
    changed = cursor.rowcount > 0

    if changed and lead_status == STATUS_CLOSED:
        lead_tag = f"%[lead:#{int(lead_id)}]%"
        cursor.execute("DELETE FROM booked_dates WHERE description LIKE ?", (lead_tag,))
        if cleaned_date:
            cursor.execute(
                """
                SELECT client_name, client_phone, event_date, event_type, venue_name, guests_count, band_size
                FROM leads WHERE id_lead = ?
                """,
                (int(lead_id),),
            )
            updated_row = cursor.fetchone()
            if updated_row is not None:
                desc = _build_closed_booking_description(int(lead_id), updated_row)
                cursor.execute(
                    "INSERT OR IGNORE INTO booked_dates (event_date, description) VALUES (?, ?)",
                    (cleaned_date, desc),
                )

    conn.commit()
    conn.close()
    return changed


def delete_lead(lead_id: int, db_path: str | Path | None = None) -> bool:
    """Delete a lead record by id_lead and release any booked_dates entry tagged with it."""
    init_db(db_path)
    with _db_connection(db_path) as conn:
        cursor = conn.cursor()
        lead_tag = f"%[lead:#{int(lead_id)}]%"
        cursor.execute("DELETE FROM leads WHERE id_lead = ?", (int(lead_id),))
        changed = cursor.rowcount > 0
        if changed:
            cursor.execute("DELETE FROM booked_dates WHERE description LIKE ?", (lead_tag,))
        conn.commit()
        return changed


def _rules_config_path() -> Path:
    """Resolve logic/rules_config.json path."""
    return Path(__file__).resolve().parent / "rules_config.json"


def list_musicians(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return all musicians ordered by id_musician DESC."""
    init_db(db_path)
    with _db_connection(db_path, row_factory=sqlite3.Row) as conn:
        rows = conn.execute(
            "SELECT id_musician, name, instrument, rate, status, phone, address, notes FROM musicians ORDER BY id_musician DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def add_musician(
    name: str,
    instrument: str,
    rate: float,
    *,
    status: str = "קבוע",
    phone: str = "",
    address: str = "",
    notes: str = "",
    db_path: str | Path | None = None,
) -> int:
    """Insert a new musician into `musicians` and return its id."""
    cleaned_name = (name or "").strip()
    cleaned_inst = (instrument or "").strip()
    if not cleaned_name or not cleaned_inst:
        raise ValueError("חובה להזין שם נגן וכלי נגינה.")
    if float(rate) < 0:
        raise ValueError("תעריף נגן חייב להיות מספר חיובי.")
    init_db(db_path)
    with _db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO musicians (name, phone, address, instrument, rate, status, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (cleaned_name, phone.strip(), address.strip(), cleaned_inst, float(rate), status.strip() or "קבוע", notes.strip()),
        )
        new_id = int(cursor.lastrowid)
        conn.commit()
        return new_id


def update_musician(
    musician_id: int,
    *,
    name: str,
    instrument: str,
    rate: float,
    status: str = "קבוע",
    phone: str = "",
    address: str = "",
    notes: str | None = None,
    db_path: str | Path | None = None,
) -> bool:
    """Update all editable fields of a musician by id_musician."""
    cleaned_name = (name or "").strip()
    cleaned_inst = (instrument or "").strip()
    if not cleaned_name or not cleaned_inst:
        raise ValueError("חובה להזין שם נגן וכלי נגינה.")
    if float(rate) < 0:
        raise ValueError("תעריף נגן חייב להיות מספר חיובי.")
    init_db(db_path)
    with _db_connection(db_path) as conn:
        cursor = conn.cursor()
        if notes is None:
            cursor.execute(
                """
                UPDATE musicians
                SET name = ?, instrument = ?, rate = ?, status = ?, phone = ?, address = ?
                WHERE id_musician = ?
                """,
                (cleaned_name, cleaned_inst, float(rate), (status or "קבוע").strip(), (phone or "").strip(), (address or "").strip(), int(musician_id)),
            )
        else:
            cursor.execute(
                """
                UPDATE musicians
                SET name = ?, instrument = ?, rate = ?, status = ?, phone = ?, address = ?, notes = ?
                WHERE id_musician = ?
                """,
                (cleaned_name, cleaned_inst, float(rate), (status or "קבוע").strip(), (phone or "").strip(), (address or "").strip(), notes.strip(), int(musician_id)),
            )
        changed = cursor.rowcount > 0
        conn.commit()
        return changed


def update_musician_rate(musician_id: int, new_rate: float, db_path: str | Path | None = None) -> bool:
    """Update a musician's rate by id_musician."""
    if float(new_rate) < 0:
        raise ValueError("תעריף נגן חייב להיות מספר חיובי.")
    init_db(db_path)
    with _db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE musicians SET rate = ? WHERE id_musician = ?", (float(new_rate), int(musician_id)))
        changed = cursor.rowcount > 0
        conn.commit()
        return changed


def delete_musician(musician_id: int, db_path: str | Path | None = None) -> bool:
    """Delete a musician by id_musician."""
    init_db(db_path)
    with _db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM musicians WHERE id_musician = ?", (int(musician_id),))
        changed = cursor.rowcount > 0
        conn.commit()
        return changed


def list_venues(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return all venues ordered by id_venue DESC."""
    init_db(db_path)
    with _db_connection(db_path, row_factory=sqlite3.Row) as conn:
        rows = conn.execute(
            "SELECT id_venue, venue_name, address, distance_category, notes FROM venues ORDER BY id_venue DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def add_venue(
    venue_name: str,
    address: str,
    distance_category: int = 1,
    *,
    notes: str = "",
    db_path: str | Path | None = None,
) -> int:
    """Insert a new venue into `venues` and return its id."""
    cleaned_name = (venue_name or "").strip()
    cleaned_addr = (address or "").strip()
    if not cleaned_name or not cleaned_addr:
        raise ValueError("חובה להזין שם אולם וכתובת/עיר.")
    cat = int(distance_category)
    if cat not in (1, 2, 3):
        raise ValueError("קטגוריית מרחק חייבת להיות 1, 2 או 3.")
    init_db(db_path)
    with _db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO venues (venue_name, address, distance_category, notes) VALUES (?, ?, ?, ?)",
            (cleaned_name, cleaned_addr, cat, notes.strip()),
        )
        new_id = int(cursor.lastrowid)
        conn.commit()
        return new_id


def update_venue(
    venue_id: int,
    *,
    venue_name: str,
    address: str,
    distance_category: int = 1,
    notes: str = "",
    db_path: str | Path | None = None,
) -> bool:
    """Update an existing venue by id_venue."""
    cleaned_name = (venue_name or "").strip()
    cleaned_addr = (address or "").strip()
    if not cleaned_name or not cleaned_addr:
        raise ValueError("חובה להזין שם אולם וכתובת/עיר.")
    cat = int(distance_category)
    if cat not in (1, 2, 3):
        raise ValueError("קטגוריית מרחק חייבת להיות 1, 2 או 3.")
    init_db(db_path)
    with _db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            UPDATE venues
            SET venue_name = ?, address = ?, distance_category = ?, notes = ?
            WHERE id_venue = ?
            """,
            (cleaned_name, cleaned_addr, cat, (notes or "").strip(), int(venue_id)),
        )
        changed = cursor.rowcount > 0
        conn.commit()
        return changed


def delete_venue(venue_id: int, db_path: str | Path | None = None) -> bool:
    """Delete a venue by id_venue."""
    init_db(db_path)
    with _db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM venues WHERE id_venue = ?", (int(venue_id),))
        changed = cursor.rowcount > 0
        conn.commit()
        return changed


def list_booked_dates(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Return all booked dates ordered chronologically."""
    init_db(db_path)
    with _db_connection(db_path, row_factory=sqlite3.Row) as conn:
        rows = conn.execute(
            "SELECT id_booked, event_date, description FROM booked_dates ORDER BY event_date ASC"
        ).fetchall()
        return [dict(r) for r in rows]


def add_booked_date(
    event_date: str,
    description: str = "",
    db_path: str | Path | None = None,
) -> int:
    """Insert a booked date (YYYY-MM-DD) into `booked_dates`."""
    cleaned_date = (event_date or "").strip()
    if not cleaned_date:
        raise ValueError("חובה להזין תאריך בפורמט YYYY-MM-DD.")
    datetime.strptime(cleaned_date, "%Y-%m-%d")
    init_db(db_path)
    try:
        with _db_connection(db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO booked_dates (event_date, description) VALUES (?, ?)",
                (cleaned_date, description.strip()),
            )
            new_id = int(cursor.lastrowid)
            conn.commit()
            return new_id
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"התאריך {cleaned_date} כבר תפוס ביומן.") from exc


def update_booked_date(
    booked_id: int,
    *,
    event_date: str,
    description: str = "",
    db_path: str | Path | None = None,
) -> bool:
    """Update an existing booked_dates entry by id_booked."""
    cleaned_date = (event_date or "").strip()
    if not cleaned_date:
        raise ValueError("חובה להזין תאריך בפורמט YYYY-MM-DD.")
    datetime.strptime(cleaned_date, "%Y-%m-%d")
    init_db(db_path)
    try:
        with _db_connection(db_path) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE booked_dates SET event_date = ?, description = ? WHERE id_booked = ?",
                (cleaned_date, (description or "").strip(), int(booked_id)),
            )
            changed = cursor.rowcount > 0
            conn.commit()
            return changed
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"התאריך {cleaned_date} כבר תפוס ביומן.") from exc


def delete_booked_date(booked_id: int, db_path: str | Path | None = None) -> bool:
    """Delete a booked date by id_booked."""
    init_db(db_path)
    with _db_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM booked_dates WHERE id_booked = ?", (int(booked_id),))
        changed = cursor.rowcount > 0
        conn.commit()
        return changed


def load_pricing_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Read the pricing section from rules_config.json."""
    path = Path(config_path) if config_path else _rules_config_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    return dict(data.get("pricing") or {})


def save_pricing_config(
    *,
    base_rate_per_musician: float,
    management_fee: float,
    sound_total_fee: float,
    tier_1_local: float,
    tier_2_central: float,
    tier_3_remote: float,
    customer_range_min_offset: float,
    customer_range_max_offset: float,
    chuppah_only_base_price: float | None = None,
    chuppah_only_musician_deduction: float | None = None,
    dj_addon_fee: float | None = None,
    soundman_overtime_per_half_hour: float | None = None,
    band_overtime_per_half_hour: float | None = None,
    peak_multiplier: float | None = None,
    winter_discount_multiplier: float | None = None,
    standard_multiplier: float | None = None,
    peak_months: list[int] | None = None,
    winter_months: list[int] | None = None,
    standard_months: list[int] | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Update pricing parameters in rules_config.json while preserving thresholds."""
    path = Path(config_path) if config_path else _rules_config_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    pricing = dict(data.get("pricing") or {})
    pricing["base_rate_per_musician"] = float(base_rate_per_musician)
    pricing["management_fee"] = float(management_fee)
    pricing["sound_total_fee"] = float(sound_total_fee)
    pricing["travel_tiers"] = {
        "tier_1_local": float(tier_1_local),
        "tier_2_central": float(tier_2_central),
        "tier_3_remote": float(tier_3_remote),
    }
    pricing["customer_range_min_offset"] = float(customer_range_min_offset)
    pricing["customer_range_max_offset"] = float(customer_range_max_offset)
    if chuppah_only_base_price is not None:
        pricing["chuppah_only_base_price"] = float(chuppah_only_base_price)
    if chuppah_only_musician_deduction is not None:
        pricing["chuppah_only_musician_deduction"] = float(chuppah_only_musician_deduction)
    if dj_addon_fee is not None:
        pricing["dj_addon_fee"] = float(dj_addon_fee)
    if soundman_overtime_per_half_hour is not None:
        pricing["soundman_overtime_per_half_hour"] = float(soundman_overtime_per_half_hour)
    if band_overtime_per_half_hour is not None:
        pricing["band_overtime_per_half_hour"] = float(band_overtime_per_half_hour)

    seasonal = dict(pricing.get("seasonal_adjustments") or {})
    if peak_multiplier is not None:
        seasonal["peak_multiplier"] = float(peak_multiplier)
    if winter_discount_multiplier is not None:
        seasonal["winter_discount_multiplier"] = float(winter_discount_multiplier)
    if standard_multiplier is not None:
        seasonal["standard_multiplier"] = float(standard_multiplier)
    for key, months_val in (
        ("peak_months", peak_months),
        ("winter_months", winter_months),
        ("standard_months", standard_months),
    ):
        if months_val is not None:
            cleaned_months = sorted({int(m) for m in months_val})
            if any(m < 1 or m > 12 for m in cleaned_months):
                raise ValueError(f"חודשים לא תקינים עבור {key}: יש להזין מספרים בין 1 ל-12.")
            seasonal[key] = cleaned_months
    if seasonal:
        pricing["seasonal_adjustments"] = seasonal

    data["pricing"] = pricing
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return pricing


def load_thresholds_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Read the thresholds section from rules_config.json."""
    path = Path(config_path) if config_path else _rules_config_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    return dict(data.get("thresholds") or {})


def save_thresholds_config(
    *,
    min_guests: int,
    max_guests: int,
    min_band_size: int,
    chuppah_only_min_band_size: int,
    min_budget: float,
    date_confirmation_days: int,
    blocked_locations: list[str] | None = None,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Update business threshold parameters in rules_config.json while preserving other keys."""
    if int(min_guests) <= 0 or int(max_guests) < int(min_guests):
        raise ValueError("טווח האורחים לא תקין (מינימום חייב להיות חיובי וקטן ממקסימום).")
    if int(min_band_size) <= 0 or int(chuppah_only_min_band_size) <= 0:
        raise ValueError("גודל הרכב מינימלי חייב להיות מספר חיובי.")
    if float(min_budget) < 0:
        raise ValueError("תקציב מינימום חייב להיות לא-שלילי.")
    if int(date_confirmation_days) < 0:
        raise ValueError("מספר הימים לאישור תאריך רחוק חייב להיות לא-שלילי.")

    path = Path(config_path) if config_path else _rules_config_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    thresholds = dict(data.get("thresholds") or {})
    thresholds["min_guests"] = int(min_guests)
    thresholds["max_guests"] = int(max_guests)
    thresholds["min_band_size"] = int(min_band_size)
    thresholds["chuppah_only_min_band_size"] = int(chuppah_only_min_band_size)
    thresholds["min_budget"] = float(min_budget)
    thresholds["date_confirmation_days"] = int(date_confirmation_days)
    if blocked_locations is not None:
        thresholds["blocked_locations"] = [loc.strip() for loc in blocked_locations if str(loc).strip()]
    data["thresholds"] = thresholds
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return thresholds


if __name__ == "__main__":
    init_db()
    print("כל 4 הטבלאות (נגנים, אולמות, יומן תפוס ולידים) אותחלו בהצלחה!")
