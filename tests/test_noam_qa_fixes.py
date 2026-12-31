"""Unit tests for Noam's QA fixes (#1, #3, #4, #5, #6, #7, #8, #14, #15, #16, #17, #26)."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from agents import tool_calling
from logic import database, pricing_calc, rules_engine


def _create_test_db(db_path: Path) -> None:
    """Create a minimal seeded SQLite DB for isolated deterministic tests."""
    database.init_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.executemany(
            "INSERT INTO musicians (name, phone, address, instrument, rate, status, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("דוד כהן", "050-1111111", "ירושלים", "קלידים", 1500.0, "קבוע", ""),
                ("יוסי לוי", "050-2222222", "ירושלים", "גיטרה", 1200.0, "קבוע", ""),
                ("אבי מזרחי", "050-3333333", "ירושלים", "סאונדמן", 3000.0, "קבוע", ""),
            ],
        )
        conn.executemany(
            "INSERT INTO venues (venue_name, address, distance_category, notes) VALUES (?, ?, ?, ?)",
            [
                ("האחוזה", "מודיעין", 1, ""),
                ("גאיה (חדרה)", "חדרה", 2, ""),
                ("גאיה (נס ציונה)", "נס ציונה", 1, ""),
                ("אגדת דשא", "פרדס חנה", 2, ""),
            ],
        )
        conn.commit()
    finally:
        conn.close()


class TestNoamQAFixes(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "test_band.db"
        _create_test_db(self.db_path)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_01_two_rounds_with_dj_zero_overtime_allowed(self) -> None:
        quote = pricing_calc.calculate_quote(
            date="2027-06-15",
            location="ירושלים",
            guests_count=300,
            musical_style="חסידי",
            band_size=5,
            sound_required=True,
            wedding_format="two_rounds_with_dj",
            dj_overtime_half_hours=0,
            db_path=self.db_path,
        )
        self.assertEqual(quote["wedding_format"], "two_rounds_with_dj")
        self.assertEqual(quote["manager_exact_breakdown"]["dj_addon_cost"], 2000.0)
        self.assertEqual(quote["manager_exact_breakdown"]["soundman_overtime_cost"], 0.0)

    def test_03_one_round_with_dj_applies_soundman_overtime(self) -> None:
        quote = pricing_calc.calculate_quote(
            date="2027-06-15",
            location="ירושלים",
            guests_count=300,
            musical_style="חסידי",
            band_size=5,
            sound_required=True,
            wedding_format="one_round_with_dj",
            dj_overtime_half_hours=2,
            db_path=self.db_path,
        )
        self.assertEqual(quote["manager_exact_breakdown"]["soundman_overtime_cost"], 600.0)

    def test_04_band_overtime_per_musician_after_seasonal(self) -> None:
        # August is peak month (1.05x). Band overtime must NOT be multiplied by 1.05.
        base_quote = pricing_calc.calculate_quote(
            date="2027-08-15",
            location="ירושלים",
            guests_count=300,
            musical_style="חסידי",
            band_size=6,
            sound_required=True,
            wedding_format="full_wedding",
            band_overtime_half_hours=0,
            db_path=self.db_path,
        )
        overtime_quote = pricing_calc.calculate_quote(
            date="2027-08-15",
            location="ירושלים",
            guests_count=300,
            musical_style="חסידי",
            band_size=6,
            sound_required=True,
            wedding_format="full_wedding",
            band_overtime_half_hours=2,
            db_path=self.db_path,
        )
        expected_band_overtime = 2 * 6 * 100.0  # 1,200 NIS
        self.assertEqual(overtime_quote["manager_exact_breakdown"]["band_overtime_cost"], expected_band_overtime)
        self.assertEqual(
            overtime_quote["manager_exact_breakdown"]["seasonal_adjustment"],
            base_quote["manager_exact_breakdown"]["seasonal_adjustment"],
        )
        self.assertEqual(
            overtime_quote["manager_exact_breakdown"]["total_exact_price"],
            base_quote["manager_exact_breakdown"]["total_exact_price"] + expected_band_overtime,
        )

        # chuppah_only does not charge band overtime
        chuppah_quote = pricing_calc.calculate_quote(
            date="2027-08-15",
            location="ירושלים",
            guests_count=300,
            musical_style="חסידי",
            band_size=3,
            sound_required=False,
            wedding_format="chuppah_only",
            band_overtime_half_hours=2,
            db_path=self.db_path,
        )
        self.assertEqual(chuppah_quote["manager_exact_breakdown"]["band_overtime_cost"], 0.0)

    def test_05_duplicate_musician_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            pricing_calc.calculate_quote(
                date="2027-06-15",
                location="ירושלים",
                guests_count=300,
                musical_style="חסידי",
                band_size=5,
                sound_required=True,
                requested_musicians=["דוד כהן", "דוד כהן"],
                db_path=self.db_path,
            )

        # Different spellings resolving to same musician ID
        with self.assertRaises(ValueError):
            pricing_calc.calculate_quote(
                date="2027-06-15",
                location="ירושלים",
                guests_count=300,
                musical_style="חסידי",
                band_size=5,
                sound_required=True,
                requested_musicians=["דוד כהן", "דוד"],
                db_path=self.db_path,
            )

    def test_06_soundman_cannot_be_selected_as_band_musician(self) -> None:
        with self.assertRaises(ValueError):
            pricing_calc.calculate_quote(
                date="2027-06-15",
                location="ירושלים",
                guests_count=300,
                musical_style="חסידי",
                band_size=5,
                sound_required=True,
                requested_musicians=["אבי מזרחי"],
                db_path=self.db_path,
            )

    def test_07_minimum_band_size_enforced(self) -> None:
        with self.assertRaises(ValueError):
            pricing_calc.calculate_quote(
                date="2027-06-15",
                location="ירושלים",
                guests_count=300,
                musical_style="חסידי",
                band_size=4,
                sound_required=True,
                wedding_format="full_wedding",
                db_path=self.db_path,
            )

        with self.assertRaises(ValueError):
            pricing_calc.calculate_quote(
                date="2027-06-15",
                location="ירושלים",
                guests_count=300,
                musical_style="חסידי",
                band_size=2,
                sound_required=False,
                wedding_format="chuppah_only",
                db_path=self.db_path,
            )

        # chuppah_only with 4 musicians adds 1 extra musician at base rate (1200)
        q4 = pricing_calc.calculate_quote(
            date="2027-06-15",
            location="ירושלים",
            guests_count=300,
            musical_style="חסידי",
            band_size=4,
            sound_required=False,
            wedding_format="chuppah_only",
            db_path=self.db_path,
        )
        self.assertEqual(q4["manager_exact_breakdown"]["base_musicians_cost"], 5200.0)

    def test_14_holon_not_blocked_by_hul(self) -> None:
        res_holon = rules_engine.check_availability_and_rules(
            date="2027-06-15",
            location="חולון",
            guests_count=250,
            event_type="חתונה",
            db_path=str(self.db_path),
        )
        self.assertTrue(res_holon["is_valid"])

        for abroad_loc in ('חו"ל', "חו״ל", 'בחו"ל', "אילת"):
            res_abroad = rules_engine.check_availability_and_rules(
                date="2027-06-15",
                location=abroad_loc,
                guests_count=250,
                event_type="חתונה",
                db_path=str(self.db_path),
            )
            self.assertFalse(res_abroad["is_valid"])
            self.assertTrue(res_abroad.get("requires_manager_escalation"))

    def test_15_modiin_illit_vs_modiin(self) -> None:
        from logic.locations import resolve_location

        res_illit = resolve_location("מודיעין עילית", self.db_path)
        self.assertEqual(res_illit.status, "resolved")
        self.assertEqual(res_illit.matched_name, "מודיעין עילית")

        res_modiin = resolve_location("מודיעין", self.db_path)
        self.assertEqual(res_modiin.status, "resolved")
        self.assertEqual(res_modiin.matched_name, "מודיעין")

    def test_16_ambiguous_venue_gaya_detected(self) -> None:
        res = rules_engine.check_availability_and_rules(
            date="2027-06-15",
            location="גאיה",
            guests_count=250,
            event_type="חתונה",
            db_path=str(self.db_path),
        )
        self.assertFalse(res["is_valid"])
        self.assertTrue(res.get("is_ambiguous"))
        self.assertIn("גאיה (חדרה)", res.get("location_candidates", []))
        self.assertIn("גאיה (נס ציונה)", res.get("location_candidates", []))

        with self.assertRaises(ValueError):
            pricing_calc.calculate_quote(
                date="2027-06-15",
                location="גאיה",
                guests_count=250,
                musical_style="חסידי",
                band_size=5,
                sound_required=True,
                db_path=self.db_path,
            )

        # Disambiguated with city resolves cleanly
        q_hadera = pricing_calc.calculate_quote(
            date="2027-06-15",
            location="גאיה חדרה",
            guests_count=250,
            musical_style="חסידי",
            band_size=5,
            sound_required=True,
            db_path=self.db_path,
        )
        self.assertEqual(q_hadera["manager_exact_breakdown"]["travel_surcharge"], 800.0)

    def test_17_abbreviations_and_cities_resolved(self) -> None:
        for abbr in ("פ״ת", 'פ"ת', "בפ״ת"):
            res = rules_engine.check_availability_and_rules(
                date="2027-06-15",
                location=abbr,
                guests_count=250,
                event_type="חתונה",
                db_path=str(self.db_path),
            )
            self.assertTrue(res["is_valid"], f"Failed for {abbr}: {res}")

        q_haifa = pricing_calc.calculate_quote(
            date="2027-06-15",
            location="חיפה",
            guests_count=250,
            musical_style="חסידי",
            band_size=5,
            sound_required=True,
            db_path=self.db_path,
        )
        self.assertTrue(q_haifa["location_recognized"])
        self.assertEqual(q_haifa["manager_exact_breakdown"]["travel_surcharge"], 800.0)

    def test_26_database_duplicate_booked_date_raises_clean_value_error(self) -> None:
        database.add_booked_date("2027-09-01", "אירוע ראשון", db_path=self.db_path)
        with self.assertRaises(ValueError):
            database.add_booked_date("2027-09-01", "אירוע שני", db_path=self.db_path)

    def test_08_fallback_quote_removed(self) -> None:
        self.assertFalse(hasattr(tool_calling, "_fallback_calculate_quote"))


if __name__ == "__main__":
    unittest.main()
