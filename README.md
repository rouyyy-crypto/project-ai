# Wedding Band Hybrid AI Booking Agent

סוכן הזמנות היברידי (AI + לוגיקה דטרמיניסטית) ללהקת חתונות ואירועים בישראל.
המערכת מחליפה טפסי "צור קשר" סטטיים בשיחה טבעית בעברית בסגנון וואטסאפ (`/`), ומספקת לוח בקרה מוגן בסיסמה למנהל הלהקה (`/manager`).

## סטטוס הפרויקט

הפרויקט נמצא במצב **MVP פעיל ומיוצב** — כלל **26 תקלות ה-QA** שתועדו ב-UI, בלוגיקה העסקית, בבסיס הנתונים ובמנוע ה-AI תוקנו ואומתו:

- **ממשק ודאשבורד מנהל (`/` ו-`/manager`):**
  - צ'אט לקוחות RTL ב-`/` עם כפתורים מהירים, יומן בחירת תאריך וטווח מחיר משוער בלבד (ללא חשיפת מחיר סופי).
  - לוח בקרה מוגן בסיסמה ב-`/manager` (באמצעות `MANAGER_PASSWORD` ב-`.env`).
  - הצגה קבועה של פרטי האירוע המובנים (כולל `wedding_format`) בנפרד מסיכום השיחה.
  - פירוט מחיר מדויק למנהל כולל נגנים, דמי ניהול, נסיעות, הגברה, עונתיות, תוספת DJ ושעות נוספות (סאונדמן ולהקה).
  - עריכת לידים, סימון עריכת מחיר ידנית, כפתור **חישוב מחיר מחדש**, ומניעת כפילות לידים (לפי `session_id` וטלפון+תאריך).
  - סנכרון מלא של `booked_dates` במחיקה, בשינוי תאריך ובסגירת עסקה (כולל אזהרת התנגשות).
  - ניהול מלא (הוספה, עריכה ומחיקה) של נגנים, אולמות ותאריכים תפוסים, + טאבים לעריכת **הגדרות מחירון** (כולל עונתיות ושעות נוספות) ו**כללי סף (`thresholds`)**.
- **לוגיקה עסקית ומסד נתונים (`logic/`):**
  - מקור אמת יחיד לתמחור (`logic/pricing_calc.py` + `logic/rules_config.json`) ולולידציית תאריכים/ימי שבוע (`logic/rules_engine.py`).
  - פורמטי חתונה: `full_wedding`, `one_round`, `chuppah_only`, `one_round_with_dj`, `two_rounds_with_dj`.
  - שעות נוספות ל-DJ/סאונדמן (בשני פורמטי ה-DJ, כולל `0` שעות נוספות) ושעות נוספות ללהקה (`band_overtime_per_half_hour` לכל נגן לחצי שעה).
  - זיהוי מיקומים משופר (`logic/locations.py`): נרמול קיצורים (כגון פ״ת), הבדלה בין ערים דומות (מודיעין מול מודיעין עילית), ללא חסימת שווא של חולון, וזיהוי דו-משמעות (`is_ambiguous` + `location_candidates`).
  - איסור נגנים כפולים, סינון סאונדמנים ממאגר הנגנים, אכיפת מינימום נגנים, וטיפול שגיאות SQLite בטוח.
- **מנוע AI (`agents/`):**
  - אורקסטרטור מבוסס Google GenAI (`gemini-3.5-flash-lite`) עם Full-Context Grounding של `data/*.txt`.
  - Timeout מפורש (`GEMINI_TIMEOUT_SECONDS`, ברירת מחדל 30 שנ'), retry מוגבל והודעות שגיאה ידידותיות בעברית.
  - יום בשבוע דטרמיניסטי (`weekday_he`, `current_weekday_he`) ואימות תאריכים אחיד.
  - סכמות כלים מעודכנות עם `band_overtime_half_hours`, `band_overtime_cost` ו-`wedding_format`.
  - כללי ברזל בפרומפט: לא לשנות פרמטרים "בשקט" כשכלי מחזיר שגיאה, ולא לאשר זמינות לפני פתרון מיקום דו-משמעי.

## מבנה הפרויקט

```text
ProjectAI/
├── app.py                    # נקודת כניסה: Gradio (/ צ'אט לקוחות, /manager דאשבורד מנהל)
├── pyproject.toml            # תלויות והגדרות uv
├── uv.lock                   # נעילת גרסאות
├── README.md                 # מדריך הפרויקט וסטטוס
├── agents/
│   ├── orchestrator.py       # ניהול שיחה, System Prompt, Timeout/Retry ו-Tool Calling
│   └── tool_calling.py       # הגדרות סכמות וכלים עבור ה-LLM
├── logic/
│   ├── database.py           # SQLite: לידים, נגנים, אולמות, יומן תפוס וקונפיג
│   ├── locations.py          # נרמול וזיהוי מיקומים, קיצורים ודו-משמעות
│   ├── pricing_calc.py       # מנוע תמחור דטרמיניסטי
│   ├── rules_engine.py       # זמינות, כללי סף, ולידציית תאריך ויום בשבוע
│   ├── rules_config.json     # פרמטרי מחירון וכללי סף
│   └── seed_data.py          # הזרקת נתוני בסיס לבדיקות (מאפס טבלאות)
├── data/
│   ├── band_data.db          # מסד נתונים מקומי (לא ב-Git)
│   ├── faq.txt               # מדיניות ושאלות נפוצות
│   ├── repertoire.txt        # רפרטואר והרכבים
│   └── tech_specs.txt        # מפרט הגברה וטכני
├── design/
│   ├── DESIGN.md             # אפיון גבולות MVP וארכיטקטורה
│   ├── GRAND_VISION.md       # חזון מוצרי ארוך טווח (מחוץ ל-MVP)
│   └── scenarios.md          # תרחישי קצה-לקצה לבדיקה
└── tests/
    └── test_noam_qa_fixes.py # בדיקות יחידה לתיקוני לוגיקה, מיקומים ו-DB
```

## התקנה והרצה

1. **התקנת תלויות:**
   ```powershell
   uv sync
   ```
2. **הגדרת משתני סביבה בקובץ `.env` בשורש הפרויקט:**
   ```env
   GEMINI_API_KEY=your_gemini_api_key
   MANAGER_PASSWORD=your_manager_password
   # אופציונלי:
   # GEMINI_TIMEOUT_SECONDS=30
   ```
   *(בלי `MANAGER_PASSWORD`, הנתיב `/manager` נשאר נעול מטעמי אבטחה. צ'אט הלקוחות ב-`/` נשאר פתוח.)*
3. **הרצת האפליקציה:**
   ```powershell
   uv run python app.py
   ```
4. **הרצת בדיקות:**
   ```powershell
   uv run python -m unittest tests/test_noam_qa_fixes.py
   ```

## מסמכים נוספים
- [design/DESIGN.md](design/DESIGN.md) — ארכיטקטורה, חוזי נתונים וגבולות MVP
- [design/scenarios.md](design/scenarios.md) — תרחישי קצה-לקצה
- [design/GRAND_VISION.md](design/GRAND_VISION.md) — חזון עתידי (לא ב-MVP)
