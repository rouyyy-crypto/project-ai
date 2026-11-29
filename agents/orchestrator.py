"""AI Conversation Orchestrator (agents/orchestrator.py).

Manages multi-turn Hebrew customer conversations using OpenAI Chat Completions
with tool calling wired via `tool_calling.py`, grounded in the local knowledge
base (`data/*.txt`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from openai import OpenAI

from tool_calling import execute_tool_calls, tools

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_MODEL = "gpt-4o-mini"
MAX_TOOL_ROUNDS = 8


def _load_dotenv_if_present() -> None:
    """Populate missing environment variables from project-root .env if it exists."""
    env_path = PROJECT_ROOT / ".env"
    if not env_path.is_file():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


def _get_openai_client() -> OpenAI:
    """Create an OpenAI client instance using environment configuration."""
    _load_dotenv_if_present()
    return OpenAI()


def _load_knowledge_base() -> str:
    """Load local band knowledge base documents from data/ for grounded answers."""
    sections: list[str] = []
    for filename in ("repertoire.txt", "tech_specs.txt", "faq.txt"):
        file_path = DATA_DIR / filename
        if file_path.is_file():
            content = file_path.read_text(encoding="utf-8").strip()
            sections.append(f"=== {filename} ===\n{content}")
    return "\n\n".join(sections)


def _normalize_content(content: Any) -> str:
    """Normalize Gradio/OpenAI message content (string or block list) to plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text", item)))
            else:
                parts.append(str(item))
        return " ".join(parts).strip()
    return "" if content is None else str(content)


def _build_system_prompt(state: dict[str, Any] | None = None) -> str:
    """Construct the Hebrew booking-agent system prompt grounded in data/ docs."""
    kb_text = _load_knowledge_base()
    state_note = ""
    if state:
        state_note = (
            "\n\nSession context tracked by UI (verify/refresh with tools if updated):\n"
            + json.dumps(state, ensure_ascii=False)
        )

    return f"""אתה נציג הזמנות וירטואלי חם, מקצועי ושירותי של להקת חתונות ואירועים בישראל.
תפקידך לנהל שיחה טבעית בעברית בסגנון וואטסאפ, לענות על שאלות טכניות/מוזיקליות מתוך מסמכי הידע בלבד, לבדוק זמינות וחוקים עסקיים, להציג טווח מחיר משוער, ולהעביר לידים מאושרים למנהל הלהקה.

כללי ברזל:
1. איסור המצאה (Zero Hallucination):
   - לעולם אל תמציא זמינות תאריכים, חוקי סף, מחירים, שירים או יכולות טכניות.
   - שאלות על רפרטואר, הרכבים, הגברה, חשמל, במה ומדיניות הזמנות — ענה אך ורק לפי מסמכי הידע של הלהקה המצורפים למטה.
2. איסוף פרטים ושימוש בכלים (Tools):
   - תאריכים יש להמיר לפורמט YYYY-MM-DD לפני קריאה לכלים (למשל 20/05/2027 -> 2027-05-20).
   - לבדיקת תאריך בלבד: קרא ל-`check_date_availability`.
   - כאשר יש תאריך ופרטי אירוע (מיקום, כמות אורחים, סוג אירוע), או כשהלקוח משנה פרט כלשהו במהלך השיחה: קרא ל-`check_availability_and_rules`.
   - אם התאריך תפוס או שהאירוע אינו עומד בתנאי הסף (`is_valid: false`): הסבר זאת בנימוס ובבהירות, אל תיתן הצעת מחיר, הצע לבדוק תאריך חלופי אם יש גמישות, ושמור את הפנייה ב-`save_lead` עם `status="disqualified"` (אם אין שם לקוח עדיין השתמש ב-"זוג מתעניין").
   - רק לאחר ש-`check_availability_and_rules` החזיר `is_valid: true` ויש בידיך את כל פרטי התמחור (`date`, `location`, `guests_count`, `musical_style`, `band_size`, `sound_required` — ברירת מחדל true אם נדרשת הגברה): קרא ל-`calculate_quote`.
   - אם הלקוח מעדכן פרט כלשהו באמצע השיחה (תאריך, כמות אורחים, מיקום, גודל הרכב וכו') — הרץ מחדש את `check_availability_and_rules` ו-`calculate_quote`.
3. שקיפות מחירים מבוקרת:
   - הצג ללקוח **אך ורק** את טווח המחיר המשוער (`customer_price_range`: `min_price` עד `max_price`), וציין שזו הערכה ראשונית בלבד ולא מחיר סופי.
   - **לעולם** אל תחשוף בפני הלקוח את `manager_exact_breakdown` או את המחיר המדויק למנהל, ואל תתחייב למחיר סופי קבוע.
4. שמירת ליד והעברה למנהל:
   - לאחר הצגת סיכום הפרטים וטווח המחיר המשוער, בקש אישור מהלקוח להעביר את הפנייה למנהל הלהקה.
   - כשהלקוח מאשר, קרא ל-`save_lead` עם `status="qualified"`, פרטי `lead_input`, תמלול השיחה, תוצאות `backend_response` (כולל `customer_price_range` ו-`manager_exact_breakdown`), ו-`conversation_summary` תמציתי בעברית. אם חסר שם לקוח בשיחה השתמש ב-"זוג מתעניין".

מסמכי הידע הרשמיים של הלהקה:
{kb_text}{state_note}"""


def handle_message(
    user_message: str,
    history: list[dict[str, Any]] | None = None,
    state: dict[str, Any] | None = None,
) -> str:
    """Process one user turn with OpenAI Chat Completions and execute any requested tools."""
    messages: list[Any] = [{"role": "system", "content": _build_system_prompt(state)}]

    for msg in history or []:
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        text = _normalize_content(msg.get("content"))
        if text:
            messages.append({"role": role, "content": text})

    normalized_user_message = _normalize_content(user_message).strip()
    if not (
        messages
        and messages[-1].get("role") == "user"
        and messages[-1].get("content", "").strip() == normalized_user_message
    ):
        messages.append({"role": "user", "content": user_message})

    client = _get_openai_client()
    model = os.getenv("OPENAI_MODEL", DEFAULT_MODEL)

    response = client.chat.completions.create(
        model=model,
        messages=messages,
        tools=tools,
    )

    for _ in range(MAX_TOOL_ROUNDS):
        assistant_message = response.choices[0].message
        if not assistant_message.tool_calls:
            return (assistant_message.content or "").strip()

        messages.append(assistant_message)
        tool_messages = execute_tool_calls(assistant_message.tool_calls)
        messages.extend(tool_messages)

        response = client.chat.completions.create(
            model=model,
            messages=messages,
            tools=tools,
        )

    final_message = response.choices[0].message
    return (final_message.content or "").strip()
