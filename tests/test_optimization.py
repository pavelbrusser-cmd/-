"""Synthetic schedule analysis: no credentials, calendar operations or network."""

from dataclasses import replace
from datetime import datetime, timedelta
import unittest

from calendar_digest.optimization import analyze, render, MOSCOW
from calendar_digest.optimization_selection import AnalysisEvent, enrich, metadata
from calendar_digest.selection import select_day
from test_selection import resource, event as ical_event

NOW = datetime(2026, 12, 2, 19, tzinfo=MOSCOW)


def meeting(uid="a", start="2026-12-03T10:00:00+03:00", end="2026-12-03T11:00:00+03:00", **kwargs):
    values = dict(source_id="icloud", calendar_id="work", calendar_name="Работа", uid=uid,
                  recurrence_id=None, title="Встреча " + uid, start=start, end=end,
                  all_day=False, event_status="CONFIRMED", participation="ACCEPTED",
                  recurring=False, multi_day=False)
    values.update(kwargs)
    return AnalysisEvent(**values)


class AnalysisTests(unittest.TestCase):
    def test_exact_seven_days_tomorrow_and_moscow_date(self):
        report = analyze([], now=NOW)
        self.assertEqual(report["first_day"], "2026-12-03")
        self.assertEqual(report["end_exclusive"], "2026-12-10")
        self.assertEqual(len(report["days"]), 7)
        self.assertEqual(analyze([], now=datetime.fromisoformat("2026-12-02T22:00:00+00:00"))["first_day"], "2026-12-04")
        with self.assertRaises(ValueError):
            analyze([], now=datetime(2026, 12, 2))

    def test_windows_only_weekdays_work_hours_and_15_minute_buffers(self):
        report = analyze([meeting()], now=NOW)
        windows = report["days"][0]["windows"]
        self.assertEqual([(w["start"][11:16], w["end"][11:16]) for w in windows], [("09:00", "09:45"),("11:15", "19:00")])
        self.assertEqual(report["days"][0]["work_busy_minutes"], 60)
        for day in report["days"]:
            if day["date"] in {"2026-12-05", "2026-12-06"}:
                self.assertEqual(day["windows"], [])
                self.assertIsNone(day["work_busy_minutes"])

    def test_exact_60_minute_gap_after_buffers_is_valid(self):
        events = [meeting(end="2026-12-03T11:00:00+03:00"),
                  meeting("b", start="2026-12-03T12:30:00+03:00", end="2026-12-03T19:00:00+03:00")]
        windows = analyze(events, now=NOW)["days"][0]["windows"]
        self.assertEqual([w["minutes"] for w in windows], [45,60])

    def test_event_outside_working_hours_reserves_transition_time(self):
        e = meeting(start="2026-12-03T08:00:00+03:00", end="2026-12-03T09:00:00+03:00")
        self.assertEqual(analyze([e], now=NOW)["days"][0]["windows"][0]["start"][11:16], "09:15")

    def test_weekend_night_and_cross_midnight_conflicts_are_found(self):
        a = meeting(start="2026-12-05T23:00:00+03:00", end="2026-12-06T02:00:00+03:00")
        b = meeting("b", start="2026-12-06T01:00:00+03:00", end="2026-12-06T03:00:00+03:00")
        report = analyze([a, b], now=NOW)
        self.assertEqual(report["conflict_count"], 1)
        self.assertEqual(report["recommendations"][0]["date"], "2026-12-06")

    def test_boundary_touch_is_break_not_overlap(self):
        report = analyze([meeting(), meeting("b", start="2026-12-03T11:00:00+03:00", end="2026-12-03T12:00:00+03:00")], now=NOW)
        self.assertEqual(report["conflict_count"], 0)
        self.assertEqual(report["recommendations"][0]["kind"], "break")

    def test_union_occupancy_and_cross_account_duplicates(self):
        a = meeting()
        report = analyze([a, replace(a, source_id="google"),
                          meeting("b", start="2026-12-03T10:30:00+03:00", end="2026-12-03T11:30:00+03:00")], now=NOW)
        self.assertEqual(report["days"][0]["work_busy_minutes"], 90)
        self.assertEqual(report["days"][0]["meetings"], 2)
        self.assertEqual(report["conflict_count"], 1)

    def test_conflicting_versions_suppress_windows(self):
        a = meeting()
        report = analyze([a, replace(a, source_id="google", end="2026-12-03T12:00:00+03:00")], now=NOW)
        self.assertFalse(report["complete"])
        self.assertTrue(all(not d["windows"] for d in report["days"]))

    def test_incomplete_data_never_implies_free_time(self):
        report = analyze([], now=NOW, complete=False, issues=["Источник недоступен"])
        self.assertTrue(all(not d["windows"] for d in report["days"]))
        body, _, push = render(report)
        self.assertIn("Свободное время не подтверждено", body)
        self.assertNotIn("конфликтов не обнаружено", body)
        self.assertIn("неполный", push)

    def test_tentative_and_needs_action_block_time(self):
        for status, response in (("TENTATIVE", "UNKNOWN"), ("CONFIRMED", "NEEDS-ACTION"), ("CONFIRMED", "TENTATIVE")):
            with self.subTest(status=status, response=response):
                report = analyze([meeting(event_status=status, participation=response)], now=NOW)
                self.assertEqual(report["days"][0]["provisional_minutes"], 60)
                self.assertEqual(report["days"][0]["confirmed_minutes"], 0)
                self.assertEqual(report["days"][0]["work_busy_minutes"], 60)
                self.assertEqual(report["recommendations"][0]["kind"], "confirmation")

    def test_cancelled_declined_and_transparent_do_not_block(self):
        for options in (dict(event_status="CANCELLED"), dict(participation="DECLINED"), dict(transparency="TRANSPARENT")):
            report = analyze([meeting(**options)], now=NOW)
            self.assertEqual(report["days"][0]["work_busy_minutes"], 0)
            self.assertEqual(report["days"][0]["windows"][0]["minutes"], 600)

    def test_all_day_trip_blocks_birthday_is_significant_date(self):
        day = meeting(start="2026-12-03", end="2026-12-04", all_day=True, title="Командировка")
        self.assertFalse(analyze([day], now=NOW)["days"][0]["windows"])
        birthday = replace(day, analysis_categories=("BIRTHDAY",), title="День рождения")
        report = analyze([birthday], now=NOW)
        self.assertEqual(report["days"][0]["work_busy_minutes"], 0)
        self.assertEqual(len(report["significant_dates"]), 1)
        # A timed celebration actually occupies time, despite its category.
        self.assertEqual(analyze([meeting(analysis_categories=("BIRTHDAY",))], now=NOW)["days"][0]["work_busy_minutes"], 60)

    def test_missing_duration_and_assumed_zone_suppress_windows(self):
        for event in (meeting(end="2026-12-03T10:00:00+03:00"), meeting(timezone_assumed=True)):
            report = analyze([event], now=NOW)
            self.assertFalse(report["complete"])
            self.assertFalse(report["days"][0]["windows"])
            if event.timezone_assumed:
                self.assertTrue(all(not d["windows"] for d in report["days"]))
            else:
                self.assertTrue(report["days"][1]["windows"])

    def test_moved_away_slot_does_not_consume_old_day(self):
        event = meeting(start="2026-12-04T10:00:00+03:00", end="2026-12-04T11:00:00+03:00",
                        original_start="2026-12-03T10:00:00+03:00")
        report = analyze([event, event], now=NOW)
        self.assertEqual(report["days"][0]["meetings"], 0)
        self.assertEqual(report["days"][1]["meetings"], 1)
        self.assertEqual(len(report["changes"]), 1)

    def test_density_counts_union_and_high_priority_is_explicit(self):
        event = meeting(end="2026-12-03T18:00:00+03:00")
        report = analyze([event, replace(event, source_id="google")], now=NOW)
        self.assertEqual(report["days"][0]["work_busy_minutes"], 480)
        self.assertEqual(report["recommendations"][0]["kind"], "density")
        report = analyze([meeting(priority=1, title="Важное обязательство", analysis_categories=("meeting",))], now=NOW)
        self.assertEqual(report["recommendations"][0]["kind"], "important")

    def test_tomorrow_focus_cap_five_and_control_does_not_imply_priority_or_effort(self):
        controls = [meeting(str(i), source_id="mailru_2", account_email="gpb.control@mail.ru",
                            analysis_categories=("control",), attendees=(("pavel.brusser@gazprombank.ru", ""),),
                            start=f"2026-12-0{3+i}T10:00:00+03:00", end=f"2026-12-0{3+i}T11:00:00+03:00") for i in range(7)]
        report = analyze(controls, now=NOW)
        self.assertEqual(report["recommendations"], [])
        self.assertTrue(report["complete"])
        self.assertEqual(report["statistics"]["before"]["total"]["meeting_minutes"],0)

    def test_fragmented_day(self):
        events = [meeting(str(h), start=f"2026-12-03T{h:02d}:00:00+03:00", end=f"2026-12-03T{h:02d}:20:00+03:00") for h in range(9, 19)]
        report = analyze(events, now=NOW)
        self.assertEqual(report["recommendations"][0]["kind"], "fragmented")

    def test_content_is_escaped_and_push_is_bounded(self):
        from test_optimization_v2 import work
        report = analyze([work(day=3, title='Встреча <script>alert(1)</script>' + "Я" * 5000,
            description="Можно сократить встречу до 30 мин без дополнительной подготовки")], now=NOW)
        body, html, push = render(report)
        self.assertNotIn("<script>", html)
        from calendar_digest.optimization_concise import details
        self.assertIn("&lt;script&gt;", details(report)[1])
        self.assertLessEqual(len(push), 1024)

    def test_empty_complete_report_has_honest_summary(self):
        body, _, push = render(analyze([], now=NOW))
        self.assertEqual((body, push), ("", ""))

    def test_analysis_metadata_does_not_change_digest_contract(self):
        source = resource(ical_event("x", "DTSTART:20261203T070000Z", "DURATION:PT1H",
            "PRIORITY:1", "TRANSP:TRANSPARENT", "CATEGORIES:BIRTHDAY", "RRULE:FREQ=DAILY;COUNT=3"),
            ical_event("x", "RECURRENCE-ID:20261204T070000Z", "DTSTART:20261204T080000Z", "DURATION:PT1H", "PRIORITY:7"))
        index = metadata([source])
        for day, expected in ((3, 1), (4, 7)):
            original, = select_day([source], NOW.date().replace(day=day))
            self.assertFalse(hasattr(original, "priority"))
            enriched = enrich(original, index)
            self.assertEqual(enriched.priority, expected)
            self.assertEqual(enriched.transparency, "TRANSPARENT")
            self.assertEqual(enriched.analysis_categories, ("BIRTHDAY",))


if __name__ == "__main__":
    unittest.main()
