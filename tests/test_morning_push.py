"""Offline delivery invariants: full content, one sound, durable part receipts."""

from datetime import datetime, timedelta
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

from calendar_digest import morning_push as morning, push_automation as app
from calendar_digest.calendar_operation_lock import CalendarBusy
from calendar_digest.calendar_sync import SyncResult
from calendar_digest.push_queue import schedule_store
from calendar_digest.push_timing import MOSCOW
from calendar_digest.push_transport import PushError, PushUncertain, _payload
from test_push_transport import SETTINGS, ENVIRONMENT, decrypted
from test_push_automation import cached


class MorningTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = datetime(2026, 12, 7, 9, tzinfo=MOSCOW)
        self.day = self.now.date().isoformat()
        self.calls = []

    def entry(self, n, length=70, **extra):
        return dict(id=f"reminder:{n}", title=f"Событие {n}", message=f"<BEGIN {n}>" + "Я" * length + f"<END {n}>", **extra)

    def accept(self, settings, *, before_send, **kwargs):
        before_send()
        self.calls.append(kwargs)
        return dict(state="accepted", encrypted=True)

    def deliver(self, entries=(), **kwargs):
        return morning.deliver(self.root, day=self.day, entries=entries, settings=SETTINGS,
                               clock=lambda: self.now, transport=kwargs.pop("transport", self.accept), **kwargs)

    def test_short_package_is_one_push_with_every_item(self):
        entries = [self.entry(i) for i in range(5)]
        result = self.deliver(entries)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["priority"], 0)
        self.assertEqual(self.calls[0]["message"], "\n\n".join(e["title"] + "\n" + e["message"] for e in entries))
        self.assertEqual(set(result.values()), {"accepted"})

    def test_large_package_preserves_all_events_once_and_only_first_has_sound(self):
        entries = [self.entry(i, 600) for i in range(75)]
        self.deliver(entries)
        self.assertEqual(len(self.calls), 75)
        self.assertEqual([x["priority"] for x in self.calls], [0] + [-1] * 74)
        for entry, call in zip(entries, self.calls):
            self.assertEqual(call["message"], entry["title"] + "\n" + entry["message"])
            self.assertLessEqual(len(call["message"]), 1024)
        self.deliver(entries)
        self.assertEqual(len(self.calls), 75)

    def test_single_oversize_event_splits_without_loss(self):
        entry = self.entry(1, 3500)
        self.deliver([entry])
        self.assertEqual("".join(x["message"] for x in self.calls), entry["title"] + "\n" + entry["message"])
        self.assertEqual(sum(x["priority"] == 0 for x in self.calls), 1)

    def test_buttons_remain_on_corresponding_parts(self):
        entries = [self.entry(i, url=f"https://example.test/forward/{i}", url_title="Отправить по почте") for i in range(3)]
        self.deliver(entries)
        self.assertEqual([c["url"] for c in self.calls], [e["url"] for e in entries])
        self.assertTrue(all(c["url_title"] == "Отправить по почте" for c in self.calls))

    def test_late_independent_producer_and_restart_use_same_sound_reservation(self):
        self.deliver([self.entry(1)])
        self.now += timedelta(minutes=5)
        self.deliver([dict(self.entry(2), id="notice:trips-" + self.day)])
        self.assertEqual([c["priority"] for c in self.calls], [0, -1])
        self.deliver([self.entry(1)])
        self.assertEqual(len(self.calls), 2)

    def test_changed_text_cannot_replay_original_identity(self):
        self.deliver([self.entry(1)])
        self.deliver([dict(self.entry(1), message="Перенесено")])
        self.assertEqual(len(self.calls), 1)

    def test_duplicates_in_input_are_not_duplicated(self):
        entry = self.entry(1)
        self.deliver([entry, entry])
        self.assertEqual(self.calls[0]["message"].count("<BEGIN 1>"), 1)

    def test_definite_rejection_retries_only_unsent_part(self):
        def failing(settings, *, before_send, **kw):
            if len(self.calls) == 1:
                before_send()
                raise PushError("rejected", retryable=True)
            return self.accept(settings, before_send=before_send, **kw)
        entries = [self.entry(i, 700) for i in range(3)]
        result = self.deliver(entries, transport=failing)
        self.assertEqual(result["reminder:0"], "accepted")
        self.now += timedelta(seconds=61)
        result = self.deliver(entries)
        self.assertEqual(set(result.values()), {"accepted"})
        self.assertEqual(len(self.calls), 3)
        self.assertEqual([c["priority"] for c in self.calls], [0, -1, -1])

    def test_rejected_first_part_does_not_consume_only_sound(self):
        def reject(*args, before_send, **kwargs):
            before_send()
            raise PushError("rejected", retryable=True)
        self.deliver([self.entry(1)], transport=reject)
        self.now += timedelta(seconds=61)
        self.deliver()
        self.assertEqual([c["priority"] for c in self.calls], [0])

    def test_ambiguous_first_part_is_not_replayed_and_other_parts_are_silent(self):
        count = 0
        def unknown(settings, *, before_send, **kw):
            nonlocal count
            count += 1
            if count == 1:
                before_send()
                self.calls.append(kw)
                raise PushUncertain("unknown")
            return self.accept(settings, before_send=before_send, **kw)
        entries = [self.entry(i, 700) for i in range(3)]
        result = self.deliver(entries, transport=unknown)
        self.assertEqual(result["reminder:0"], "uncertain")
        self.assertEqual([c["priority"] for c in self.calls], [0, -1, -1])
        self.deliver(entries)
        self.assertEqual(len(self.calls), 3)

    def test_crash_after_checkpoint_retains_remaining_parts(self):
        def crash(*args, before_send, **kwargs):
            before_send()
            raise RuntimeError("crash after HTTP boundary")
        entries = [self.entry(i, 700) for i in range(3)]
        with self.assertRaises(RuntimeError):
            self.deliver(entries, transport=crash)
        result = self.deliver()
        self.assertEqual(result["reminder:0"], "uncertain")
        self.assertEqual([c["priority"] for c in self.calls], [-1, -1])

    def test_crash_before_checkpoint_retains_sound_and_all_parts(self):
        def crash(*args, **kwargs):
            raise RuntimeError("before checkpoint")
        with self.assertRaises(RuntimeError):
            self.deliver([self.entry(1)], transport=crash)
        self.deliver()
        self.assertEqual([c["priority"] for c in self.calls], [0])

    def test_transport_without_checkpoint_is_uncertain_not_accepted(self):
        result = self.deliver([self.entry(1)], transport=lambda *a, **k: dict(state="accepted", encrypted=True))
        self.assertEqual(result["reminder:1"], "uncertain")
        self.deliver([self.entry(2)])
        self.assertEqual([c["priority"] for c in self.calls], [-1])

    def test_window_rechecked_after_validation(self):
        def late(*args, before_send, **kwargs):
            self.now = self.now.replace(minute=30)
            before_send()
            self.fail("must not submit")
        result = self.deliver([self.entry(1)], transport=late)
        self.assertEqual(result["reminder:1"], "pending")
        self.assertEqual(self.calls, [])

    def test_only_exact_nine_moscow_belongs_to_slot(self):
        self.assertEqual(morning.slot("2026-12-07T06:00:00+00:00"), self.day)
        for value in ("08:59:00", "09:01:00", "09:00:01", "19:00:00"):
            self.assertIsNone(morning.slot(f"2026-12-07T{value}+03:00"))
        with self.assertRaises(ValueError):
            morning.slot("2026-12-07T09:00:00")

    def test_no_send_early_after_cutoff_or_next_day(self):
        for minute in (-1, 30, 1440):
            self.now = datetime(2026, 12, 7, 9, tzinfo=MOSCOW) + timedelta(minutes=minute)
            self.deliver([self.entry(1)])
        self.assertEqual(self.calls, [])

    def test_independent_day_gets_one_new_sound(self):
        self.deliver([self.entry(1)])
        self.now += timedelta(days=1)
        self.day = self.now.date().isoformat()
        self.deliver([self.entry(2)])
        self.assertEqual([c["priority"] for c in self.calls], [0, 0])

    def test_empty_package_does_not_notify_or_consume_sound(self):
        self.assertEqual(self.deliver(), {})
        self.assertEqual(self.calls, [])
        self.deliver([self.entry(1)])
        self.assertEqual(self.calls[0]["priority"], 0)

    def test_parallel_sender_cannot_acquire_outbox(self):
        with morning.outbox(self.root):
            with self.assertRaises(CalendarBusy):
                self.deliver([self.entry(1)])
        self.deliver([self.entry(1)])
        self.assertEqual(len(self.calls), 1)

    def test_no_source_receipt_needed_to_finish_durable_parts(self):
        with morning.outbox(self.root) as db:
            morning.enqueue(db, self.day, [self.entry(1), self.entry(2)])
        result = self.deliver()
        self.assertEqual(set(result.values()), {"accepted"})

    def test_silent_payload_is_encrypted_and_has_no_sound_or_vibration_priority(self):
        for priority in (0, -1):
            payload = parse_qs(_payload(SETTINGS, title="Заголовок", message="Личное событие", url=None, priority=priority).decode())
            self.assertEqual(payload["priority"], [str(priority)])
            self.assertEqual(payload["encrypted"], ["1"])
            self.assertEqual(decrypted(payload["message"][0]), "Личное событие")
        for invalid in (1, 2, -2, True, "-1"):
            with self.assertRaises(PushError):
                _payload(SETTINGS, title="x", message="y", url=None, priority=invalid)

    def test_symlink_database_is_rejected(self):
        target = self.root / "target"
        target.write_text("untouched")
        (self.root / "morning-push").mkdir()
        (self.root / "morning-push" / "outbox.sqlite3").symlink_to(target)
        with self.assertRaises(OSError):
            self.deliver([self.entry(1)])
        self.assertEqual(target.read_text(), "untouched")

    def test_status_reports_uncertain_and_pending_without_event_text(self):
        def crash(*args, before_send, **kwargs):
            before_send()
            raise RuntimeError("crash")
        with self.assertRaises(RuntimeError):
            self.deliver([self.entry(1, 700), self.entry(2, 700)], transport=crash)
        result = morning.status(self.root)
        self.assertEqual(result["batches"][0]["parts"]["uncertain"], 1)
        self.assertEqual(result["batches"][0]["parts"]["pending"], 1)
        self.assertNotIn("BEGIN", str(result))
        self.assertNotIn("reminder:", str(result))

    def test_status_on_missing_outbox_creates_nothing(self):
        self.assertEqual(morning.status(self.root), {"batches": []})
        self.assertFalse((self.root / "morning-push").exists())

    def test_trip_does_not_drain_calendar_without_queue_freshness(self):
        with morning.outbox(self.root) as db:
            morning.enqueue(db, self.day, [self.entry(1)])
        morning.send_notice(self.root, identity="notice:trips-" + self.day, day=self.day, settings=SETTINGS,
                            clock=lambda: self.now, before_send=lambda: None, transport=self.accept,
                            title="Выезды", message="Подготовка")
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("BEGIN", self.calls[0]["message"])
        self.deliver()
        self.assertEqual(self.calls[-1]["priority"], -1)

    def test_freshness_gate_stops_submission_then_resumes_without_loss(self):
        self.deliver([self.entry(1)], gate=lambda: False)
        self.assertEqual(self.calls, [])
        self.deliver()
        self.assertEqual(len(self.calls), 1)


class QueueIntegrationTests(unittest.TestCase):
    accept = MorningTests.accept

    def setUp(self):
        MorningTests.setUp(self)
        self.enterContext(patch.dict(os.environ, dict(ENVIRONMENT, DIGEST_STATE_DIR=str(self.root), PUSH_SCHEDULE_ENABLED="true"), clear=True))
        self.resources = [cached(str(i), start="20261207T090000Z") for i in range(65)]  # h3 at 09:00 MSK
        self.enterContext(patch.object(app, "sync_calendars", side_effect=lambda *a: SyncResult(self.resources, 1, 1, len(self.resources), 0)))
        self.enterContext(patch.object(app, "send_notification", side_effect=self.accept))
        self.now -= timedelta(minutes=1)
        app.run_push_cycle(self.root, clock=lambda: self.now)
        self.now += timedelta(minutes=1)

    def test_real_queue_more_than_batch_limit_has_no_loss_or_repeat(self):
        first = app.run_push_cycle(self.root, clock=lambda: self.now)
        self.assertEqual(first["accepted"], 65)
        self.assertEqual(first["queue"]["counts"]["accepted"], 65)
        count = len(self.calls)
        self.assertEqual(sum(c["priority"] == 0 for c in self.calls), 1)
        result = app.run_push_cycle(self.root, clock=lambda: self.now)
        self.assertEqual(result["accepted"], 0)
        self.assertEqual(len(self.calls), count)

    def test_queue_and_trip_use_shared_receipts_and_keep_forward_button(self):
        app.run_push_cycle(self.root, clock=lambda: self.now)
        checkpoints = []
        morning.send_notice(self.root, identity="notice:trips-" + self.day, day=self.day, settings=SETTINGS,
                            clock=lambda: self.now, before_send=lambda: checkpoints.append(True), transport=self.accept,
                            title="Выезды", message="Завтра ресторан", url="https://example.test/forward", url_title="Отправить по почте")
        self.assertEqual(sum(c["priority"] == 0 for c in self.calls), 1)
        self.assertEqual(self.calls[-1]["priority"], -1)
        self.assertEqual(self.calls[-1]["url"], "https://example.test/forward")
        self.assertEqual(checkpoints, [True])

    def test_nearby_times_keep_ordinary_sound_and_do_not_join(self):
        self.resources = [cached("before", start="20261207T085900Z"), cached("after", start="20261207T090100Z")]
        # Use a fresh directory, active before both notifications.
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        os.environ["DIGEST_STATE_DIR"] = str(self.root)
        self.now = self.now.replace(hour=8, minute=58)
        app.run_push_cycle(self.root, clock=lambda: self.now)
        for hour, minute in ((8, 59), (9, 1)):
            self.now = self.now.replace(hour=hour, minute=minute)
            app.run_push_cycle(self.root, clock=lambda: self.now)
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all("priority" not in c for c in self.calls))

    def test_source_receipt_crash_does_not_repeat_accepted_parts(self):
        from calendar_digest.push_queue import QueueStore, QueueError
        with patch.object(QueueStore, "reconcile_morning", side_effect=RuntimeError("receipt crash")):
            with self.assertRaises(QueueError):
                app.run_push_cycle(self.root, clock=lambda: self.now)
        count = len(self.calls)
        result = app.run_push_cycle(self.root, clock=lambda: self.now)
        self.assertEqual(result["queue"]["counts"]["accepted"], 65)
        self.assertEqual(len(self.calls), count)

    def test_late_queue_receipt_reconciliation_uses_common_outbox(self):
        app.run_push_cycle(self.root, clock=lambda: self.now)
        with schedule_store(self.root, now=self.now) as queue:
            queue.connection.execute("UPDATE reminders SET state='pending' WHERE state='accepted'")
            queue.connection.commit()
        self.now += timedelta(minutes=20)
        count = len(self.calls)
        result = app.run_push_cycle(self.root, clock=lambda: self.now)
        self.assertEqual(result["queue"]["counts"]["accepted"], 65)
        self.assertEqual(len(self.calls), count)

    def test_more_than_one_thousand_morning_items_are_not_truncated(self):
        self.resources = [cached(str(i), start="20261207T090000Z") for i in range(1001)]
        result = app.run_push_cycle(self.root, clock=lambda: self.now)
        self.assertEqual(result["accepted"], 1001)
        self.assertEqual(sum(c["priority"] == 0 for c in self.calls), 1)
