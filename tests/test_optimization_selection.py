"""Weekly analysis preserves day-selection semantics without seven full parses."""

from datetime import date
from dataclasses import replace
import unittest
from unittest.mock import patch

from calendar_digest import selection
from calendar_digest.optimization_selection import enrich, metadata, select_week
from test_selection import event, resource


class WeeklySelectionTests(unittest.TestCase):
    def assert_matches_days(self, current, previous=None, history=None, first=date(2026, 12, 3)):
        index = metadata(current)
        week = select_week(current, first, previous_resources=previous,
                           series_previous_resources=history)
        self.assertEqual(len(week), 7)
        for day, actual in week:
            expected = selection.select_day_with_changes(current, day, previous_resources=previous,
                                                         series_previous_resources=history)
            self.assertEqual(actual.events, [enrich(item, index) for item in expected.events])
            self.assertEqual(actual.series_changes, expected.series_changes)
        return week

    def test_recurring_overrides_periods_multiday_and_metadata_match_each_day(self):
        current = [resource(
            event("daily", "DTSTART:20261201T070000Z", "DURATION:PT1H", "RRULE:FREQ=DAILY;COUNT=12",
                  "EXDATE:20261205T070000Z", "PRIORITY:1", "TRANSP:TRANSPARENT",
                  "CATEGORIES:BIRTHDAY", "ATTENDEE;PARTSTAT=TENTATIVE:mailto:me@example.invalid"),
            event("daily", "RECURRENCE-ID:20261204T070000Z", "DTSTART:20261210T080000Z",
                  "DURATION:PT1H", "PRIORITY:7"),
            event("daily", "RECURRENCE-ID:20261205T070000Z", "STATUS:CANCELLED"),
            event("span", "DTSTART;VALUE=DATE:20261202", "DTEND;VALUE=DATE:20261207"),
            event("period", "DTSTART:20261101T090000Z", "DURATION:PT1H",
                  "RDATE;VALUE=PERIOD:20261202T090000Z/20261205T100000Z"),
            event("floating", "DTSTART:20261206T150000", "DURATION:PT1H"),
        )]
        week = self.assert_matches_days(current)
        self.assertTrue(any(item.timezone_assumed for _, result in week for item in result.events))

    def test_standalone_moves_and_coherent_series_history_match_each_day(self):
        before = [resource(event("series", "DTSTART:20261201T070000Z", "DURATION:PT1H",
                                 "RRULE:FREQ=DAILY;COUNT=12"),
                           event("single", "DTSTART:20261204T150000Z", "DURATION:PT1H"))]
        current = [resource(event("series", "DTSTART:20261201T090000Z", "DURATION:PT1H",
                                  "RRULE:FREQ=DAILY;COUNT=12"),
                            event("single", "DTSTART:20261210T150000Z", "DURATION:PT1H"))]
        week = self.assert_matches_days(current, previous=before, history=before)
        self.assertTrue(any(result.series_changes for _, result in week))
        self.assertTrue(any(item.move_basis == "previous_snapshot" for _, result in week for item in result.events))

    def test_parsing_cost_is_per_series_not_per_day_and_metadata_pass(self):
        current = [resource(event(str(n), "DTSTART:20261203T070000Z", "DURATION:PT1H")) for n in range(12)]
        with patch.object(selection, "_read_series", wraps=selection._read_series) as parse:
            select_week(current, date(2026, 12, 3), previous_resources=[], series_previous_resources=[])
        self.assertEqual(parse.call_count, 12)

    def test_invalid_metadata_outside_week_still_fails_closed(self):
        current = [resource(event("past", "DTSTART:20200101T070000Z", "DURATION:PT1H", "PRIORITY:12"))]
        with self.assertRaises(selection.SelectionError):
            select_week(current, date(2026, 12, 3))

    def test_unchanged_history_does_not_repeat_full_parsing(self):
        current = [resource(event(str(n), "DTSTART:20261203T070000Z", "DURATION:PT1H")) for n in range(12)]
        # Snapshot persistence intentionally omits the account email.
        previous = [replace(item, account_email="") for item in current]
        self.assert_matches_days(current, previous=previous)
        with patch.object(selection, "_read_series", wraps=selection._read_series) as parse:
            select_week(current, date(2026, 12, 3), previous_resources=previous)
        self.assertEqual(parse.call_count, 12)


if __name__ == "__main__":
    unittest.main()
