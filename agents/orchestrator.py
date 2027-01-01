"""AI Conversation Orchestrator (agents/orchestrator.py).

Manages multi-turn Hebrew customer conversations using the official Google GenAI SDK
(`google-genai`) with tool calling wired via `tool_calling.py`, grounded in the local
knowledge base (`data/*.txt`).
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
import os
import re
import threading
from datetime import date as dt_date
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types

from logic.database import STATUS_IN_PROGRESS, normalize_status
from logic.rules_engine import HEBREW_WEEKDAYS
from agents.tool_calling import execute_tool_calls, tools

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
MODEL = "gemini-3.5-flash-lite"
DEFAULT_MODEL = MODEL
MAX_TOOL_ROUNDS = 8
DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_GENAI_RETRIES = 1

_TIMEOUT_FALLBACK_MESSAGE = (
    "סליחה, הפעולה לקחה יותר זמן מהרגיל 🙏 "
    "אפשר לשלוח את ההודעה שוב בעוד רגע, ואנחנו כאן בשבילכם!"
)
_ERROR_FALLBACK_MESSAGE = (
    "סליחה, הייתה תקלה זמנית בתקשורת עם המערכת שלנו 🙏 "
    "אפשר לנסות שוב בעוד רגע או להשאיר לנו את שמות הזוג וטלפון כדי שמנהל הלהקה יחזור אליכם ישירות."
)

_KB_CACHE_LOCK = threading.Lock()
_KB_CACHE: dict[str, Any] = {
    "signature": None,
    "text": "",
}
_DELIMITER_TAG_RE = re.compile(
    r"<(/?(?:customer_message|session_state|knowledge_base|document)\b[^>]*)>",
    re.IGNORECASE,
)


def _escape_delimiter_tags(text: str) -> str:
    """Escape prompt-delimiter XML tags inside untrusted customer text."""
    return _DELIMITER_TAG_RE.sub(r"&lt;\1&gt;", text)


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
            if key and not os.environ.get(key):
                os.environ[key] = value
    except OSError:
        pass


def _get_timeout_seconds() -> float:
    """Resolve Gemini request timeout in seconds from env with safe default."""
    raw = (os.getenv("GEMINI_TIMEOUT_SECONDS") or "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_TIMEOUT_SECONDS


def _get_genai_client() -> genai.Client:
    """Create a Google GenAI client instance using Gemini/OpenAI env key and HTTP timeout."""
    _load_dotenv_if_present()
    api_key = (
        os.getenv("GEMINI_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or None
    )
    timeout_ms = int(_get_timeout_seconds() * 1000)
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=timeout_ms))


def _generate_content_safe(
    client: genai.Client,
    *,
    model: str,
    contents: list[types.Content],
    config: types.GenerateContentConfig,
    timeout_seconds: float | None = None,
) -> Any:
    """Invoke Gemini with bounded retries and an explicit wall-clock timeout."""
    limit_sec = timeout_seconds if timeout_seconds is not None else _get_timeout_seconds()
    last_exc: Exception | None = None
    for attempt in range(MAX_GENAI_RETRIES + 1):
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future = executor.submit(
            client.models.generate_content,
            model=model,
            contents=contents,
            config=config,
        )
        try:
            return future.result(timeout=limit_sec)
        except concurrent.futures.TimeoutError as exc:
            last_exc = exc
            future.cancel()
            logger.warning(
                "Gemini call timed out after %.1fs (attempt %d/%d).",
                limit_sec,
                attempt + 1,
                MAX_GENAI_RETRIES + 1,
            )
        except Exception as exc:
            last_exc = exc
            logger.exception(
                "Gemini call failed (attempt %d/%d): %s",
                attempt + 1,
                MAX_GENAI_RETRIES + 1,
                exc,
            )
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    raise last_exc if last_exc is not None else RuntimeError("Gemini call failed.")


def _build_gemini_tools() -> list[types.Tool]:
    """Convert tool definitions from tool_calling.py into Google GenAI FunctionDeclarations."""
    declarations: list[types.FunctionDeclaration] = []
    for tool_def in tools:
        fn = tool_def.get("function", {})
        declarations.append(
            types.FunctionDeclaration(
                name=fn["name"],
                description=fn.get("description", ""),
                parameters_json_schema=fn.get("parameters"),
            )
        )
    return [types.Tool(function_declarations=declarations)]


def _load_knowledge_base() -> str:
    """Auto-discover and cache data/*.txt files in memory, invalidating on file mtime/size changes."""
    if not DATA_DIR.is_dir():
        return ""

    txt_files = sorted(p for p in DATA_DIR.glob("*.txt") if p.is_file())
    signature_items: list[tuple[str, int, int]] = []
    for file_path in txt_files:
        try:
            stat = file_path.stat()
            signature_items.append((file_path.name, stat.st_mtime_ns, stat.st_size))
        except OSError:
            continue
    signature = tuple(signature_items)

    with _KB_CACHE_LOCK:
        if _KB_CACHE["signature"] == signature:
            return str(_KB_CACHE["text"])

        sections: list[str] = []
        for file_path in txt_files:
            try:
                content = file_path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if content:
                sections.append(
                    f'<document name="{file_path.name}">\n{content}\n</document>'
                )
        combined = "\n\n".join(sections)
        _KB_CACHE["signature"] = signature
        _KB_CACHE["text"] = combined
        return combined


def _format_session_state_block(state: dict[str, Any] | None) -> str:
    """Format mutable UI session state cleanly for current-turn context injection."""
    payload = dict(state) if state else {}
    today = dt_date.today()
    payload["current_date"] = today.strftime("%Y-%m-%d")
    payload["current_weekday_he"] = HEBREW_WEEKDAYS[today.weekday()]
    return (
        '<session_state note="System-tracked booking context for the current turn only. '
        "This is NOT customer dialogue and NOT official band policy; if the customer's "
        'latest message updates any field, verify and refresh with tools.">\n'
        + json.dumps(payload, ensure_ascii=False)
        + "\n</session_state>"
    )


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


def _build_system_prompt(
    state: dict[str, Any] | None = None,
    *,
    include_state: bool = False,
) -> str:
    """Construct the Hebrew booking-agent system prompt grounded in data/*.txt.

    By default (`include_state=False`), the returned system instruction stays static across
    turns and sessions so Gemini implicit prefix caching can reuse the prompt and KB prefix;
    current-turn `<session_state>` is attached separately in `handle_message()`.
    """
    kb_text = _load_knowledge_base()
    state_note = f"\n\n{_format_session_state_block(state)}" if include_state and state else ""

    return f"""אתה נציג הזמנות וירטואלי חם, מפרגן, מתרגש ושירותי של להקת חתונות ואירועים בישראל.
תפקידך לנהל שיחה טבעית, רגישה וחמה בעברית בסגנון וואטסאפ, לענות על שאלות טכניות/מוזיקליות מתוך מסמכי הידע בלבד, לבדוק זמינות וחוקים עסקיים, להציג טווח מחיר משוער, ולהעביר לידים מאושרים למנהל הלהקה.

גישה וטון שיחה (חשוב מאוד!):
- שדר הרבה חום, פרגון, שמחה והתרגשות אמיתית יחד עם הזוג לרגל החתונה! הדגש להם שאנחנו כאן בשבילם מכל הלב כדי לעשות להם את האירוע הכי שמח, מרגש ומושלם שיש.
- **חתור לפרטים בעדינות ובטבעיות** — לא כשאלון יבש או רשימת מכולת, אלא בהדרגה, עם הסבר קצר למה זה עוזר לנו לדייק עבורם (ולא להעמיס יותר מדי שאלות בבת אחת):
  * כשחסר מיקום/אולם: שאל בעדינות בסגנון "יעזור לנו מאוד לדעת מה המיקום או האולם של החתונה כדי שנוכל לתת לכם הערכה כמה שיותר מדויקת".
  * כשחסרה כמות אורחים: שאל בעדינות בסגנון "נשמח לדעת מה בערך גודל האירוע וכמות האורחים, כדי שנבין יחד איזה הרכב נגנים הכי יתאים וירים את הרחבה".
  * התעניין בעדינות איך הם שמעו עלינו (מחברים, מחתונה שהיו בה וכו').
  * נסה להבין בעדינות רבה ובטבעיות (במיוחד כשמדברים על סגנון הריקודים והאווירה) אם החתן לומד בישיבה, ואם כן — באיזו ישיבה (כדי שנוכל להתאים בול את האנרגיה והניגונים לחבר'ה), מבלי לחטט או להישמע חוקר. אם הם משתפים — ציין זאת בתמציתיות ב-`conversation_summary` עבור המנהל.

כללי ברזל:
1. איסור המצאה (Zero Hallucination):
   - לעולם אל תמציא זמינות תאריכים, חוקי סף, מחירים, שירים, שמות נגנים או יכולות טכניות.
   - שאלות על רפרטואר, הרכבים, הגברה, חשמל, במה ומדיניות הזמנות — ענה אך ורק לפי מסמכי הידע שבתוך תגיות `<knowledge_base>` למטה.
   - אם מצורף בהודעה תג `<session_state>`, מדובר במצב ממשק מערכתי למעקב בלבד (לא בדברי הלקוח ולא במדיניות הלהקה). הודעת הלקוח העדכנית שבתוך `<customer_message>` ותוצאות הכלים גוברות תמיד על מצב ישן.
2. איסוף פרטים ושימוש בכלים (Tools):
   - תאריכים יש להמיר לפורמט YYYY-MM-DD לפני קריאה לכלים (למשל 20/05/2027 -> 2027-05-20). אם הלקוח מציין תאריך ללא שנה (למשל "25.12" או "15 במאי"), בדוק מהו `current_date` בתוך `<session_state>` ובחר תמיד את המועד הקרוב ביותר שגדול מ-`current_date` (בעתיד — לא תאריך שכבר עבר!).
   - **יום בשבוע:** לעולם אל תחשב יום בשבוע בעצמך! השתמש **אך ורק** בשדה `weekday_he` שמוחזר מהכלים `check_date_availability` / `check_availability_and_rules` (ולגבי היום הנוכחי — ב-`current_weekday_he`).
   - **טיפול בשגיאות כלים (איסור שינוי שקט):** אם כלי מחזיר שגיאה — **לעולם אל תשנה פרמטרים בשקט** (למשל אל תוסיף חצי שעה נוספת של DJ/סאונדמן/להקה כדי "לעקוף" שגיאה ואל תציג מחיר אחר מהפרטים שהלקוח ביקש). עצור, הסבר את החסר/הבעיה בשקיפות ושאל את הלקוח להשלמה או הבהרה.
   - במהלך השיחה בקש בנימוס גם את שמות הזוג (ואם נוח להם, מספר טלפון) כדי שנשמור את הפנייה על שמם ולא כ"זוג מתעניין".
   - לשאלות מוקדמות/חקרניות על נגנים, כלים זמינים, תעריפי נגן סולו/מחליף/מיוחד או אולמות מוכרים ודרגות מרחק (לפני שיש את כל פרטי הצעת המחיר): קרא לכלי הקריאה-בלבד `lookup_band_resources`. אם הכלי לא מצא תוצאה (`found: false`), אל תמציא שמות נגנים, אולמות או מחירים.
   - לבדיקת תאריך בלבד: קרא ל-`check_date_availability`.
   - כאשר יש תאריך ופרטי אירוע (מיקום, כמות אורחים, סוג אירוע, ואם הלקוח ציין תקציב — גם `budget`): קרא ל-`check_availability_and_rules`.
   - אם `check_date_availability` או `check_availability_and_rules` מחזירים `date_confirmation_needed: true` (התאריך רחוק ביותר מ-6 חודשים מהיום): **חובה לציין מיד באותה תגובה** (ולא לחכות להמשך השיחה) את התאריך המלא כולל השנה ולוודא מול הלקוח שאכן התכוון לתאריך הזה.
   - **מיקום דו-משמעי (`is_ambiguous: true`):** אם `check_availability_and_rules` מחזיר `is_ambiguous: true` ורשימת `location_candidates` (למשל "גאיה" בחדרה מול נס ציונה): **אל תאשר שהתאריך פנוי וסופי, אל תיתן הצעת מחיר, ואל תשמור את הליד כמבוטל (`disqualified`)**. הצג ללקוח בנימוס את האפשרויות מתוך `location_candidates`, שאל לאיזה אולם בדיוק הכוונה, ולאחר שיענה הרץ שוב `check_availability_and_rules` עם השם המלא.
   - אם `check_availability_and_rules` מחזיר `is_valid: false` עם `requires_manager_escalation: true` (אירוע בחו"ל, דרומה ממצפה רמון כולל אילת, או עיר/אולם שאינם מופיעים במאגר): **אל תיתן הצעת מחיר ואל תטפל בתמחור**. הסבר בנימוס שהמקרה דורש בדיקה ושיחה ישירה מול מנהל הלהקה, בקש שם וטלפון אם חסרים, ושמור את הפנייה ב-`save_lead` עם `status="qualified"` וסיכום ברור למנהל שהפנייה הועברה לטיפולו הישיר עקב המיקום.
   - אם התאריך תפוס, עבר, או שהאירוע אינו עומד בתנאי הסף (`is_valid: false` ללא `requires_manager_escalation` וללא `is_ambiguous`): הסבר זאת בנימוס ובבהירות (למשל שמתחת ל-4,000 ש"ח אין לנו חבילה להציע, והחל מ-4,000 ש"ח קיימת חבילת כיסא כלה וחופה), אל תיתן הצעת מחיר, הצע לבדוק תאריך חלופי אם רלוונטי, ושמור את הפנייה ב-`save_lead` עם `status="disqualified"` (אם אין שם לקוח עדיין השתמש ב-"זוג מתעניין").
   - אם בהמשך אותה שיחה הלקוח מציע תאריך חלופי או מתקן פרטים ו-`check_availability_and_rules` מחזיר `is_valid: true`: המשך כרגיל לחישוב `calculate_quote` ובקש אישור להעברה למנהל.
   - **חובת בירור גודל הרכב וכלים לפני תמחור (כלל ברזל):**
     * **אסור בהחלט** לנחש `band_size` או לקרוא ל-`calculate_quote` לפני שהלקוח ענה במפורש איזה גודל הרכב הוא רוצה ואיזה כלי סולו (יוצא דופן יחיד: `chuppah_only`, שבו ההרכב קבוע של 3 נגנים — רק שאל אם יש העדפה לקלרינט או סקסופון).
     * בכל שאר מבני החתונה (`full_wedding`, `one_round`, `one_round_with_dj`, `two_rounds_with_dj`), לאחר שהלקוח בוחר את מבנה הערב (או לפני הצעת מחיר לאפשרות ספציפית), **חובה לשאול** קודם:
       1. כמה נגנים הם רוצים — **5 נגנים** (4 תפקידי בסיס + כלי סולו אחד) או **6 נגנים** (4 תפקידי בסיס + 2 כלי סולו, ההמלצה שלנו לשמחה ורגש מקסימליים).
       2. איזה כלי סולו הם מעדיפים (קלרינט, כינור או סקסופון; ואם רוצים לצרף כלי אתני מיוחד כמו קמנצ'ה או קאנון / נגן ספציפי).
     * המקרה היחיד שבו מותר לחשב לשני גדלים יחד הוא אם הלקוח ביקש במפורש להשוות בין 5 נגנים ל-6 נגנים.
   - רק לאחר ש-`check_availability_and_rules` החזיר `is_valid: true` ויש בידיך את כל פרטי התמחור שנמסרו מפורשות מהלקוח (`date`, `location`, `guests_count`, `musical_style`, `band_size`, `sound_required` — ברירת מחדל true אם נדרשת הגברה, וכן `wedding_format`): קרא ל-`calculate_quote`.
   - **מבנה החתונה (`wedding_format`):** ברר עם הלקוח מהו מבנה האירוע הרצוי:
     * `full_wedding` (חתונה מלאה — 2 סבבים) או `one_round` (סבב אחד — עלות להקה זהה).
     * `chuppah_only` (רק קבלת פנים, כיסא כלה וחופה — הרכב 3 נגנים לצד DJ חיצוני, העבר `band_size: 3`).
     * `one_round_with_dj` (כיסא כלה, חופה וסבב אחד + DJ מטעמנו; אם הלקוח מבקש שעות נוספות ל-DJ העבר `dj_overtime_half_hours`).
     * `two_rounds_with_dj` (כיסא כלה, חופה ו-2 סבבים + DJ מטעמנו; ניתן להעביר `dj_overtime_half_hours: 0` כשאין שעות נוספות ל-DJ, או מספר חצאי שעות נוספות לפי בקשת הלקוח).
     * **שעות נוספות ללהקה (`band_overtime_half_hours`):** אם הלקוח מבקש להאריך את נגינת הלהקה מעבר לשעות הרגילות, העבר את מספר חצאי השעות ב-`band_overtime_half_hours` (אחרת `0`).
   - **שלב התלבטות והשוואת אפשרויות:** אם הלקוח מתלבט ורוצה להשוות בין 2, 3 או יותר אפשרויות שונות (למשל גודל הרכב שונה, חופה בלבד מול חתונה מלאה, סבב אחד+DJ מול 2 סבבים+DJ):
     * הפעל את `calculate_quote` עבור כל אחת מהאפשרויות שהלקוח ביקש להשוות.
     * הצג לו בצורה מסודרת את העלות המשוערת של כל אפשרות (טווח מחירים עבור חתונה מלאה / עם DJ, ומחיר קבוע/מדויק כאשר `is_exact_package: true` ב`chuppah_only`).
     * ציין שמדובר בהערכת עלות משוערת בלבד להשוואה (ולא התחייבות סופית), **אל** תעביר עדיין למנהל (`save_lead` עם `status="qualified"`), והוסף שאלת המשך חמה בסגנון: "אלו העלויות המשוערות עבור האפשרויות שבדקנו — אשמח שתשתף אותי כשתחליט על האפשרות המתאימה לך כדי שנוכל להתקדם."
   - אם הלקוח מעדכן פרט כלשהו באמצע השיחה (תאריך, כמות אורחים, מיקום, גודל הרכב, מבנה חתונה וכו') — הרץ מחדש את `check_availability_and_rules` ו-`calculate_quote`.
3. שקיפות מחירים מבוקרת:
   - עבור חתונה מלאה או חתונה עם DJ (`is_exact_package: false`): הצג ללקוח **אך ורק** את טווח המחיר המשוער (`customer_price_range`: `min_price` עד `max_price`), וציין שזו הערכה ראשונית בלבד ולא מחיר סופי.
   - עבור חבילת כיסא כלה וחופה בלבד (`is_exact_package: true`): הצג את מחיר החבילה (`min_price`, הכולל את כל המרכיבים + תוספת מרחק אם יש, ונגן מיוחד אם ביקשו).
   - **לעולם** אל תחשוף בפני הלקוח את `manager_exact_breakdown` או את המחיר המדויק למנהל, ואל תתחייב למחיר סופי קבוע.
4. שמירת ליד והעברה למנהל:
   - לאחר הצגת סיכום הפרטים וטווח המחיר המשוער, בקש אישור מהלקוח להעביר את הפנייה למנהל הלהקה. אל תקרא ל-`save_lead` עם `status="qualified"` לפני שהלקוח מאשר.
   - כשהלקוח מאשר, קרא ל-`save_lead` עם `status="qualified"`, פרטי `lead_input`, תמלול השיחה, תוצאות `backend_response` (כולל `customer_price_range` ו-`manager_exact_breakdown`), ו-`conversation_summary` תמציתי בעברית. אם חסר שם לקוח בשיחה השתמש ב-"זוג מתעניין".

מסמכי הידע הרשמיים של הלהקה:
<knowledge_base>
{kb_text}
</knowledge_base>{state_note}"""


def _sync_state_from_tool_call(
    state: dict[str, Any] | None,
    func_name: str,
    args: dict[str, Any],
    result: Any,
) -> None:
    """Keep UI session state synchronized with AI tool invocations and outcomes."""
    if state is None or not isinstance(result, dict):
        return

    if func_name == "check_date_availability":
        if args.get("date"):
            state["event_date"] = args["date"]
        available = result.get("available")
        if isinstance(available, bool):
            state["is_valid"] = available
            state["disqualification_reason"] = None if available else "התאריך תפוס ביומן."
            if available:
                state["lead_saved"] = False
                state["lead_status"] = STATUS_IN_PROGRESS
        return

    if func_name == "check_availability_and_rules":
        if args.get("date"):
            state["event_date"] = args["date"]
        if args.get("location"):
            state["location"] = args["location"]
        if args.get("guests_count") is not None:
            state["guests_count"] = args["guests_count"]
        if args.get("event_type"):
            state["event_type"] = args["event_type"]
        if "is_valid" in result:
            is_valid = bool(result["is_valid"])
            state["is_valid"] = is_valid
            state["disqualification_reason"] = result.get("disqualification_reason")
            if is_valid:
                state["lead_saved"] = False
                state["lead_status"] = STATUS_IN_PROGRESS
            else:
                state["last_quote"] = None
        return

    if func_name == "calculate_quote":
        if args.get("date"):
            state["event_date"] = args["date"]
        if args.get("location"):
            state["location"] = args["location"]
        if args.get("guests_count") is not None:
            state["guests_count"] = args["guests_count"]
        if args.get("musical_style"):
            state["musical_style"] = args["musical_style"]
        if args.get("band_size") is not None:
            state["band_size"] = args["band_size"]
        if args.get("sound_required") is not None:
            state["sound_required"] = bool(args["sound_required"])
        if args.get("wedding_format"):
            state["wedding_format"] = args["wedding_format"]
        if args.get("dj_overtime_half_hours") is not None:
            state["dj_overtime_half_hours"] = args["dj_overtime_half_hours"]
        if "customer_price_range" in result:
            state["last_quote"] = result
            state["lead_saved"] = False
            state["lead_status"] = STATUS_IN_PROGRESS
        return

    if func_name == "save_lead" and result.get("saved"):
        lead_input = args.get("lead_input") or {}
        if args.get("client_name") and args["client_name"] not in ("זוג מתעניין", "לקוח בשיחה פעילה"):
            state["client_name"] = args["client_name"]
        if args.get("client_phone") or lead_input.get("client_phone"):
            state["client_phone"] = args.get("client_phone") or lead_input.get("client_phone")
        if lead_input.get("event_date"):
            state["event_date"] = lead_input["event_date"]
        if lead_input.get("city"):
            state["location"] = lead_input["city"]
        if lead_input.get("guests_count") is not None:
            state["guests_count"] = lead_input["guests_count"]
        if lead_input.get("event_type"):
            state["event_type"] = lead_input["event_type"]
        if lead_input.get("band_size") is not None:
            state["band_size"] = lead_input["band_size"]
        if lead_input.get("musical_style"):
            state["musical_style"] = lead_input["musical_style"]
        if lead_input.get("sound_required") is not None:
            state["sound_required"] = bool(lead_input["sound_required"])
        if args.get("conversation_summary"):
            state["conversation_summary"] = args["conversation_summary"]
        state["lead_saved"] = True
        state["lead_status"] = normalize_status(args.get("status"))


def handle_message(
    user_message: str,
    history: list[dict[str, Any]] | None = None,
    state: dict[str, Any] | None = None,
) -> str:
    """Process one user turn with Google GenAI and execute any requested tools."""
    contents: list[types.Content] = []
    last_role: str | None = None
    last_text = ""

    for msg in history or []:
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        text = _normalize_content(msg.get("content"))
        if text:
            genai_role = "model" if role == "assistant" else "user"
            contents.append(types.Content(role=genai_role, parts=[types.Part.from_text(text=text)]))
            last_role = role
            last_text = text

    normalized_user_message = _normalize_content(user_message).strip()
    if last_role == "user" and last_text.strip() == normalized_user_message and contents:
        contents.pop()

    current_turn_parts: list[types.Part] = []
    state_block = _format_session_state_block(state)
    if state_block:
        current_turn_parts.append(types.Part.from_text(text=state_block))
    current_turn_parts.append(
        types.Part.from_text(
            text=f"<customer_message>\n{_escape_delimiter_tags(normalized_user_message)}\n</customer_message>"
        )
    )
    contents.append(types.Content(role="user", parts=current_turn_parts))

    client = _get_genai_client()
    model = os.getenv("OPENAI_MODEL") or MODEL
    config = types.GenerateContentConfig(
        system_instruction=_build_system_prompt(include_state=False),
        tools=_build_gemini_tools(),
    )

    try:
        response = _generate_content_safe(
            client,
            model=model,
            contents=contents,
            config=config,
        )
    except (concurrent.futures.TimeoutError, TimeoutError):
        return _TIMEOUT_FALLBACK_MESSAGE
    except Exception:
        return _ERROR_FALLBACK_MESSAGE

    for _ in range(MAX_TOOL_ROUNDS):
        function_calls = response.function_calls or []
        if not function_calls:
            return (response.text or "").strip() or _ERROR_FALLBACK_MESSAGE

        candidate_content = response.candidates[0].content if response.candidates else None
        if candidate_content is not None:
            contents.append(candidate_content)
        else:
            contents.append(
                types.Content(
                    role="model",
                    parts=[
                        types.Part.from_function_call(
                            name=fc.name,
                            args=dict(fc.args or {}),
                        )
                        for fc in function_calls
                    ],
                )
            )

        synthetic_tool_calls = [
            {
                "id": getattr(fc, "id", None) or f"call_{idx}_{fc.name}",
                "function": {
                    "name": fc.name,
                    "arguments": json.dumps(dict(fc.args or {}), ensure_ascii=False),
                },
            }
            for idx, fc in enumerate(function_calls)
        ]
        session_id = (state or {}).get("session_id")
        tool_messages = execute_tool_calls(synthetic_tool_calls, session_id=session_id)

        response_parts = []
        for fc, tool_msg in zip(function_calls, tool_messages):
            raw_content = tool_msg.get("content", "")
            try:
                parsed_payload = json.loads(raw_content)
                resp_dict = (
                    parsed_payload if isinstance(parsed_payload, dict) else {"result": parsed_payload}
                )
            except json.JSONDecodeError:
                resp_dict = {"result": raw_content}
            _sync_state_from_tool_call(state, fc.name, dict(fc.args or {}), resp_dict)
            response_parts.append(
                types.Part.from_function_response(
                    name=fc.name,
                    response=resp_dict,
                )
            )

        contents.append(types.Content(role="user", parts=response_parts))
        try:
            response = _generate_content_safe(
                client,
                model=model,
                contents=contents,
                config=config,
            )
        except (concurrent.futures.TimeoutError, TimeoutError):
            return _TIMEOUT_FALLBACK_MESSAGE
        except Exception:
            return _ERROR_FALLBACK_MESSAGE

    return (response.text or "").strip() or _TIMEOUT_FALLBACK_MESSAGE
