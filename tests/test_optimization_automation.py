"""Delivery failure boundaries, restart recovery, scheduling and read-only integration."""

from dataclasses import asdict, replace
from datetime import datetime, timedelta
from email import policy
from email.parser import BytesParser
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from calendar_digest import optimization_automation as app
from calendar_digest import optimization_scheduler as scheduler
from calendar_digest.calendar_operation_lock import CalendarBusy
from calendar_digest.calendar_sync import CachedResource, SyncResult
from calendar_digest.optimization import analyze, MOSCOW
from calendar_digest.optimization_store import store, Store, OptimizationError
from calendar_digest.push_transport import PushError, PushUncertain, PushoverSettings
from calendar_digest.runtime import optimization_enabled, service_commands, RuntimeConfigurationError
from calendar_digest.smtp_delivery import MailSettings, SMTPDeliveryError, SMTPDeliveryUncertain
from test_optimization import meeting
from test_selection import resource, event


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = datetime(2026, 12, 2, 19, tzinfo=MOSCOW)
        self.enterContext(patch.dict("os.environ", {"OPTIMIZATION_ENABLED": "true",
            "DIGEST_PUBLIC_URL": "https://calendar.example.test", "DIGEST_ACTION_SECRET": "s" * 32}, clear=True))
        self.collect = self.enterContext(patch.object(app, "_collect", side_effect=self.report))
        self.email_settings = MailSettings("sender@example.test", "password", "old@example.test")
        self.enterContext(patch.object(app.MailSettings, "from_environment", return_value=self.email_settings))
        self.enterContext(patch.object(app.PushoverSettings, "from_environment", return_value=PushoverSettings("a"*30,"b"*30,"iphone","ab"*32)))
        self.email = self.enterContext(patch.object(app, "submit_message", side_effect=self.accept_email))
        self.push = self.enterContext(patch.object(app, "send_notification", side_effect=self.accept_push))

    def clock(self):
        return self.now

    def report(self, *args, **kwargs):
        from test_optimization_v2 import work
        start = (self.now + timedelta(days=1)).replace(hour=10, minute=0).isoformat()
        end = (self.now + timedelta(days=1)).replace(hour=11, minute=0).isoformat()
        report = analyze([replace(work(description="Можно сократить встречу до 30 мин без дополнительной подготовки"),
            start=start, end=end)], now=self.now)
        report["collected_at"] = self.now.isoformat()
        return report

    def accept_email(self, settings, body, *, before_data):
        self.assertEqual(settings.recipient, "brusser@mail.ru")
        before_data()

    def accept_push(self, settings, *, title, message, before_send, url, url_title):
        self.assertTrue(title.startswith("🟣"))
        if url is not None:
            self.assertIn("/recommendations/", url)
            self.assertEqual("Отправить по почте", url_title)
        else:
            self.assertIsNone(url_title)
        before_send()

    def cycle(self):
        return app.cycle(self.directory, clock=self.clock)

    def test_disabled_has_no_state_collection_or_credentials_side_effects(self):
        with patch.dict("os.environ", {"OPTIMIZATION_ENABLED": "false"}):
            self.assertEqual(self.cycle(), {"enabled": False, "sent": False})
        self.assertFalse((self.directory / "optimization").exists())
        self.collect.assert_not_called()
        self.email.assert_not_called()

    def test_exact_boundaries_every_day_moscow(self):
        for hour, minute, prepare, send in ((18,39,False,False), (18,40,True,False), (19,0,True,True), (19,30,False,False)):
            with self.subTest(hour=hour, minute=minute), tempfile.TemporaryDirectory() as root:
                self.now = self.now.replace(hour=hour, minute=minute)
                self.collect.reset_mock(); self.email.reset_mock(); self.push.reset_mock()
                app.cycle(Path(root), clock=self.clock)
                self.assertEqual(self.collect.called, prepare)
                self.assertEqual(self.email.called, send)
        self.now = datetime(2026,12,5,16,tzinfo=__import__('datetime').timezone.utc)
        self.assertEqual(self.cycle()["deliveries"]["push"]["state"], "accepted")

    def test_one_report_two_channels_freeze_and_no_replay_after_restart(self):
        first = self.cycle()
        self.assertTrue(first["frozen"])
        self.assertEqual({r["state"] for r in first["deliveries"].values()}, {"accepted"})
        message = BytesParser(policy=policy.default).parsebytes(self.email.call_args.args[1])
        self.assertEqual(message["To"], "brusser@mail.ru")
        self.assertEqual(message["X-Schedule-Report"], first["digest"])
        self.assertNotIn("Кнопки", message.get_body(preferencelist=("plain",)).get_content())
        self.now += timedelta(minutes=5)
        second = self.cycle()
        self.assertEqual(second["digest"], first["digest"])
        self.assertEqual(self.email.call_count, 1)
        self.assertEqual(self.push.call_count, 1)
        self.assertEqual(self.collect.call_count, 1)

    def test_push_transient_failure_retries_only_push_same_report(self):
        self.push.side_effect = PushError("offline", retryable=True)
        first = self.cycle()
        self.assertEqual(first["deliveries"]["push"]["state"], "retry")
        self.now += timedelta(minutes=4)
        self.cycle()
        self.assertEqual(self.push.call_count, 1)
        self.now += timedelta(minutes=1)
        self.push.side_effect = self.accept_push
        second = self.cycle()
        self.assertEqual(self.email.call_count, 1)
        self.assertEqual(self.push.call_count, 2)
        self.assertEqual(first["digest"], second["digest"])

    def test_email_failure_does_not_prevent_push_and_retries_only_email(self):
        self.email.side_effect = SMTPDeliveryError("offline", retryable=True)
        self.assertEqual(self.cycle()["deliveries"]["push"]["state"], "accepted")
        self.now += timedelta(minutes=5)
        self.email.side_effect = self.accept_email
        self.assertEqual(self.cycle()["deliveries"]["email"]["state"], "accepted")
        self.assertEqual(self.push.call_count, 1)

    def test_uncertain_reply_never_retried_both_channels(self):
        def uncertain_email(settings, body, *, before_data):
            before_data()
            raise SMTPDeliveryUncertain("unknown")
        def uncertain_push(settings, *, before_send, **kwargs):
            before_send()
            raise PushUncertain("unknown")
        self.email.side_effect = uncertain_email
        self.push.side_effect = uncertain_push
        first = self.cycle()
        self.assertEqual({r["state"] for r in first["deliveries"].values()}, {"uncertain"})
        self.now += timedelta(minutes=5)
        self.cycle()
        self.assertEqual(self.email.call_count, 1)
        self.assertEqual(self.push.call_count, 1)

    def test_process_crash_after_checkpoint_recovers_uncertain_other_channel_sends(self):
        def crash(settings, body, *, before_data):
            before_data()
            raise SystemExit()
        self.email.side_effect = crash
        with self.assertRaises(SystemExit):
            self.cycle()
        self.email.side_effect = self.accept_email
        result = self.cycle()
        self.assertEqual(result["deliveries"]["email"]["state"], "uncertain")
        self.assertEqual(result["deliveries"]["push"]["state"], "accepted")
        self.assertEqual(self.email.call_count, 1)

    def test_crash_before_checkpoint_can_retry(self):
        self.email.side_effect = SystemExit()
        with self.assertRaises(SystemExit):
            self.cycle()
        self.email.side_effect = self.accept_email
        self.assertEqual(self.cycle()["deliveries"]["email"]["state"], "accepted")

    def test_unknown_exception_after_checkpoint_is_uncertain(self):
        def failure(settings, body, *, before_data):
            before_data()
            raise RuntimeError("private response")
        self.email.side_effect = failure
        self.assertEqual(self.cycle()["deliveries"]["email"]["state"], "uncertain")

    def test_failed_accepted_receipt_still_prevents_replay(self):
        original = Store.transition
        def fail(journal, key, channel, state, **kwargs):
            if channel == "email" and state == "accepted":
                raise OSError("disk failure")
            return original(journal, key, channel, state, **kwargs)
        with patch.object(Store, "transition", fail), self.assertRaises(OSError):
            self.cycle()
        result = self.cycle()
        self.assertEqual(result["deliveries"]["email"]["state"], "uncertain")
        self.assertEqual(self.email.call_count, 1)

    def test_checkpoint_failure_never_submits(self):
        original = Store.transition
        submitted = []
        def fail(journal, key, channel, state, **kwargs):
            if state == "submitting":
                raise OSError("disk full")
            return original(journal, key, channel, state, **kwargs)
        def sender(settings, body, *, before_data):
            before_data()
            submitted.append(True)
        self.email.side_effect = sender
        with patch.object(Store, "transition", fail):
            self.cycle()
        self.assertEqual(submitted, [])

    def test_committed_checkpoint_error_is_not_treated_as_safe_retry(self):
        original = Store.transition
        def fail(journal, key, channel, state, **kwargs):
            original(journal, key, channel, state, **kwargs)
            if channel == "email" and state == "submitting":
                raise OSError("after commit")
        with patch.object(Store, "transition", fail):
            result = self.cycle()
        self.assertEqual(result["deliveries"]["email"]["state"], "uncertain")
        self.now += timedelta(minutes=5)
        self.cycle()
        self.assertEqual(self.email.call_count, 1)

    def test_prepared_report_is_refreshed_if_stale(self):
        self.now = self.now.replace(hour=18, minute=40)
        result = self.cycle()
        self.assertFalse(result["frozen"])
        self.email.assert_not_called()
        self.now = self.now.replace(hour=19, minute=0)
        result = self.cycle()
        self.assertTrue(result["frozen"])
        self.assertEqual(self.collect.call_count, 2)

    def test_stale_report_is_not_sent_when_refresh_fails_then_incomplete_fallback(self):
        self.now = self.now.replace(hour=18, minute=40)
        self.cycle()
        self.now = self.now.replace(hour=19, minute=0)
        self.collect.side_effect = RuntimeError("private calendar error")
        result = self.cycle()
        self.assertEqual(result["activity"], "retry_collection")
        self.email.assert_not_called()
        self.now = self.now.replace(minute=20)
        result = self.cycle()
        self.assertFalse(result["complete"])
        self.assertIn("неполный", self.push.call_args.kwargs["message"])
        message = BytesParser(policy=policy.default).parsebytes(self.email.call_args.args[1])
        body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertNotIn("Рабочее окно по календарям", body)
        self.assertNotIn("private calendar error", body)
        self.assertEqual(self.collect.call_count, 2)  # no slow collection in fallback window

    def test_busy_retries_then_fallback_without_shared_calendar_lock(self):
        self.collect.side_effect = CalendarBusy("busy")
        with self.assertRaises(CalendarBusy):
            self.cycle()
        self.now = self.now.replace(minute=20)
        self.assertFalse(self.cycle()["complete"])
        self.assertTrue(self.email.called)

    def test_collection_spanning_cutoff_sends_nothing(self):
        def slow(*args, **kwargs):
            result = self.report()
            self.now = self.now.replace(minute=30)
            return result
        self.collect.side_effect = slow
        self.cycle()
        self.email.assert_not_called()
        self.push.assert_not_called()

    def test_authentication_spanning_cutoff_stops_before_data(self):
        submitted = []
        def slow(settings, body, *, before_data):
            self.now = self.now.replace(minute=30)
            before_data()
            submitted.append(True)
        self.email.side_effect = slow
        self.cycle()
        self.assertFalse(submitted)
        self.push.assert_not_called()

    def test_retry_after_cutoff_or_on_next_day_does_not_send_yesterday(self):
        self.push.side_effect = PushError("offline", retryable=True)
        self.cycle()
        self.now = self.now.replace(minute=30)
        self.cycle()
        self.assertEqual(self.push.call_count, 1)
        self.now += timedelta(days=1)
        self.now = self.now.replace(minute=0)
        self.push.side_effect = self.accept_push
        self.cycle()
        self.assertEqual(self.email.call_count, 2)
        self.assertEqual(self.push.call_count, 2)

    def test_preview_private_files_no_send_test_exact_reviewed_report_idempotent(self):
        result = app.preview(self.directory, clock=self.clock)
        self.email.assert_not_called()
        for path in result["files"].values():
            self.assertEqual(Path(path).stat().st_mode & 0o777, 0o600)
        with self.assertRaises(OptimizationError):
            app.send_test(self.directory, report_id=result["report_id"], clock=self.clock)
        self.now = self.now.replace(hour=10)
        first = app.send_test(self.directory, report_id=result["report_id"], acknowledge_preview=True, clock=self.clock)
        second = app.send_test(self.directory, report_id=result["report_id"], acknowledge_preview=True, clock=self.clock)
        self.assertEqual(first["digest"], result["digest"])
        self.assertEqual(second["digest"], first["digest"])
        self.assertEqual(self.email.call_count, 1)
        self.assertEqual(self.push.call_count, 1)
        self.assertEqual(self.collect.call_count, 1)
        self.now = self.now.replace(hour=19)
        self.cycle()
        self.assertEqual(self.email.call_count, 2)  # test never consumes daily delivery

    def test_report_tampering_blocks_delivery(self):
        with store(self.directory) as journal:
            journal.save("daily-2026-12-02", self.report())
            with journal.db:
                journal.db.execute("UPDATE reports SET payload='{}'")
        with self.assertRaises(OptimizationError):
            self.cycle()
        self.email.assert_not_called()

    def test_namespace_lock_and_frozen_report_immutable(self):
        with store(self.directory) as journal:
            journal.save("daily-2026-12-02", self.report())
            journal.freeze("daily-2026-12-02")
            old = journal.get("daily-2026-12-02")
            journal.save("daily-2026-12-02", {})
            self.assertEqual(journal.get("daily-2026-12-02"), old)
            with self.assertRaises(CalendarBusy):
                self.cycle()


class SchedulerTests(unittest.TestCase):
    def test_disabled_default_and_independent_supervised_process(self):
        self.assertFalse(optimization_enabled({}))
        self.assertTrue(optimization_enabled({"OPTIMIZATION_ENABLED": "true"}))
        with self.assertRaises(RuntimeConfigurationError):
            optimization_enabled({"OPTIMIZATION_ENABLED": "TRUE"})
        commands = service_commands(Path("/example"), port=10000, enabled=True, push_enabled=True,
                                    control_email_enabled=True, optimization_enabled=True)
        self.assertEqual(len(commands), 5)
        self.assertEqual(commands[-1][-1], "calendar_digest.optimization_scheduler")

    def test_timeout_reserves_fallback_window_and_no_catchup(self):
        now = datetime(2026,12,2,19,19,tzinfo=MOSCOW)
        self.assertEqual(scheduler.job_timeout(now.replace(hour=18, minute=40)), 1200)
        self.assertEqual(scheduler.job_timeout(now.replace(hour=19, minute=0)), 1200)
        self.assertEqual(scheduler.job_timeout(now.replace(hour=19, minute=10)), 600)
        self.assertEqual(scheduler.job_timeout(now), 60)
        self.assertEqual(scheduler.job_timeout(now.replace(minute=20)), 600)
        self.assertEqual(scheduler.job_timeout(now.replace(minute=30)), 0)
        self.assertEqual(scheduler.job_timeout(now.replace(hour=18,minute=39)), 0)
        self.assertEqual(scheduler.delay(now.replace(hour=18,minute=59)), 60)
        self.assertEqual(scheduler.delay(now.replace(hour=18,minute=59), busy=True), 30)

    def test_disabled_main_does_not_launch(self):
        with patch.dict("os.environ", {}, clear=True), patch.object(scheduler, "serve") as serve:
            self.assertEqual(scheduler.main(), 0)
        serve.assert_not_called()


if __name__ == "__main__":
    unittest.main()
