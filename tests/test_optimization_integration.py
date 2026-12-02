from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timedelta
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from calendar_digest import optimization_automation as app
from calendar_digest.calendar_operation_lock import calendar_operation_lock, CalendarBusy
from calendar_digest.calendar_sync import CachedResource, SyncResult
from calendar_digest.contact_birthdays_source import ContactBirthday, BirthdayCollection
from calendar_digest.optimization import MOSCOW
from calendar_digest.optimization_store import store, Store
from calendar_digest.cli import main
from test_selection import resource, event


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = datetime(2026,12,2,18,40,tzinfo=MOSCOW)
        self.enterContext(patch.dict("os.environ", {}, clear=True))
        self.enterContext(patch.object(app.Credentials, "from_environment", return_value=Mock(username="me@example.test")))
        self.enterContext(patch.object(app.MailRuCredentials, "from_environment", return_value=Mock(username="me@example.test")))
        self.enterContext(patch.object(app, "google_enabled", return_value=False))
        self.birthdays_enabled = self.enterContext(patch.object(app, "contact_birthdays_enabled", return_value=False))
        self.sync = self.enterContext(patch.object(app, "sync_calendars"))
        self.birthdays = self.enterContext(patch.object(app, "collect_contact_birthdays"))
        self.send = self.enterContext(patch.object(app, "send_notification"))
        self.email = self.enterContext(patch.object(app, "submit_message"))

    def source(self, start="20261203T070000Z"):
        data = resource(event("x", "DTSTART:" + start, "DURATION:PT1H", "PRIORITY:1",
                              "ATTENDEE;PARTSTAT=TENTATIVE:mailto:me@example.test", "SUMMARY:Встреча"))
        return CachedResource("icloud", "work", "Работа", "https://example.test/work/x", '"etag"', data.data)

    def collect(self, source=None):
        self.sync.return_value = SyncResult([source or self.source()], 1, 1, 1, 0)
        with store(self.directory) as journal:
            return app._collect(self.directory, journal, clock=lambda:self.now)

    def test_collection_selects_real_events_and_uses_verified_participation(self):
        report = self.collect()
        self.assertEqual(len(report["events"]), 1)
        self.assertEqual(report["events"][0]["priority"], 1)
        self.assertEqual(report["days"][0]["provisional_minutes"], 60)
        self.assertEqual(report["collected_at"], self.now.isoformat())
        self.send.assert_not_called(); self.email.assert_not_called()

    def test_private_history_retains_moves_without_touching_digest_or_queues(self):
        protected = ("calendar-state.json", "push-queue.sqlite3", "control-email.sqlite3")
        for name in protected:
            (self.directory / name).write_bytes(b"untouched")
        self.collect()
        moved = self.collect(self.source("20261204T090000Z"))
        again = self.collect(self.source("20261204T090000Z"))
        self.assertEqual(moved["days"][0]["work_busy_minutes"], 0)
        self.assertEqual(moved["days"][1]["work_busy_minutes"], 60)
        self.assertTrue(moved["changes"])
        self.assertEqual(again["changes"], moved["changes"])
        for name in protected:
            self.assertEqual((self.directory / name).read_bytes(), b"untouched")

    def test_source_failure_keeps_previous_cache_and_snapshot(self):
        self.collect()
        snapshot = self.directory / "optimization" / "calendar-state.json"
        original = snapshot.read_bytes()
        with store(self.directory) as journal:
            cache = journal.cache()
            self.sync.side_effect = RuntimeError("private error")
            with self.assertRaises(RuntimeError):
                app._collect(self.directory, journal, clock=lambda:self.now)
            self.assertEqual(journal.cache(), cache)
        self.assertEqual(snapshot.read_bytes(), original)

    def test_enabled_contact_birthdays_included_without_busy_time(self):
        self.birthdays_enabled.return_value = True
        self.birthdays.return_value = BirthdayCollection([ContactBirthday("book", "uid", "Пример", 12, 4)], 1)
        report = self.collect()
        self.assertIn("04.12: день рождения — Пример", report["significant_dates"])
        self.assertEqual(report["days"][1]["work_busy_minutes"], 0)

    def test_birthday_failure_does_not_commit_partial_success(self):
        self.birthdays_enabled.return_value = True
        self.birthdays.side_effect = RuntimeError("private error")
        with self.assertRaises(RuntimeError):
            self.collect()
        self.assertFalse((self.directory / "optimization" / "calendar-state.json").exists())
        with store(self.directory) as journal:
            self.assertIsNone(journal.cache())

    def test_shared_calendar_gate_even_when_preview_output_elsewhere(self):
        with tempfile.TemporaryDirectory() as shared, patch.dict("os.environ", {"DIGEST_STATE_DIR": shared}):
            with calendar_operation_lock(Path(shared)), self.assertRaises(CalendarBusy):
                app.preview(self.directory, clock=lambda:self.now)
        self.sync.assert_not_called()

    def test_slow_collection_timestamp_is_started_time_not_completion(self):
        clock = Mock(side_effect=[self.now, self.now + timedelta(minutes=6)])
        self.sync.return_value = SyncResult([self.source()], 1, 1, 1, 0)
        with store(self.directory) as journal:
            report = app._collect(self.directory, journal, clock=clock)
        self.assertFalse(app._fresh(report, self.now + timedelta(minutes=6)))


class CLITests(unittest.TestCase):
    def test_disabled_cycle_is_noop(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(app, "_collect") as collect, redirect_stdout(StringIO()) as out:
            self.assertEqual(main(["optimization-cycle"]), 0)
        self.assertFalse(json.loads(out.getvalue())["enabled"])
        collect.assert_not_called()

    def test_preview_routes_without_delivery(self):
        with patch.object(app, "preview", return_value={"prepared":True}) as preview, redirect_stdout(StringIO()):
            self.assertEqual(main(["preview-optimization", "--directory", "/tmp/synthetic-preview"]), 0)
        preview.assert_called_once_with(Path("/tmp/synthetic-preview"))

    def test_test_delivery_requires_review_acknowledgement(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main(["send-optimization-test", "--report-id", "preview-" + "a"*64])

    def test_test_delivery_routes_saved_report_only(self):
        with patch.object(app, "send_test", return_value={"deliveries": {
            "email": {"state": "accepted"}, "push": {"state": "accepted"}}}) as send, redirect_stdout(StringIO()):
            self.assertEqual(main(["send-optimization-test", "--report-id", "preview-"+"a"*64,
                                   "--acknowledge-preview", "--directory", "/tmp/synthetic-preview"]), 0)
        self.assertEqual(send.call_args.kwargs["report_id"], "preview-"+"a"*64)
        self.assertTrue(send.call_args.kwargs["acknowledge_preview"])

    def test_partial_delivery_returns_failure_exit_code(self):
        with patch.object(app, "send_test", return_value={"deliveries": {
            "email": {"state": "accepted"}, "push": {"state": "uncertain"}}}), redirect_stdout(StringIO()):
            self.assertEqual(main(["send-optimization-test", "--report-id", "preview-"+"a"*64,
                                   "--acknowledge-preview"]), 1)

    def test_errors_do_not_leak_private_details(self):
        with patch.object(app, "preview", side_effect=RuntimeError("private event secret")), redirect_stderr(StringIO()) as out:
            self.assertEqual(main(["preview-optimization"]), 1)
        self.assertNotIn("private", out.getvalue())
