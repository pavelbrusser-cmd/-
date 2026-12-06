"""Owner-only forwarding of the exact report; all SMTP calls are mocked."""

from datetime import datetime, timedelta
from email import policy
from email.parser import BytesParser
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

from calendar_digest.action_web import create_app
from calendar_digest.optimization import analyze, MOSCOW
from calendar_digest.optimization_store import store, Store, OptimizationError
from calendar_digest import optimization_forward as forwarding
from calendar_digest.push_transport import _payload, PushError
from calendar_digest.smtp_delivery import MailSettings, SMTPDeliveryError, SMTPDeliveryUncertain
from test_optimization import meeting
from test_push_transport import SETTINGS, decrypted

SECRET = "secret-for-forward-testing-" * 2
PASSWORD = "owner-test-password-" * 2


class ForwardTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = datetime(2026,12,2,19,tzinfo=MOSCOW)
        self.report = analyze([meeting(priority=1, title="Важная встреча <script>bad</script>",
                                       description="Можно сократить встречу до 30 мин без дополнительной подготовки",
                                       source_id="mailru_1", account_email="infrastructure.gpb@mail.ru")], now=self.now)
        self.enterContext(patch.dict("os.environ", {}, clear=True))
        self.account = MailSettings("owner@yandex.ru", "test-password", "brusser@mail.ru")
        self.enterContext(patch.object(forwarding.MailSettings, "from_environment", return_value=self.account))
        self.sender = self.enterContext(patch.object(forwarding, "submit_message", side_effect=self.accept))
        with store(self.directory) as journal:
            self.saved = journal.save("daily-2026-12-02", self.report)
            self.url = forwarding.issue_url(journal, "daily-2026-12-02", now=self.now,
                                            base_url="https://calendar.example.test", secret=SECRET)
        self.path = self.url.removeprefix("https://calendar.example.test")
        self.token = self.path.rsplit("/", 1)[1]
        self.app = create_app(dict(TESTING=True, STATE_DIR=str(self.directory), SECRET_KEY=SECRET,
                                   WEB_PASSWORD=PASSWORD, OPTIMIZATION_CLOCK=lambda:self.now))
        self.client = self.app.test_client()

    def accept(self, settings, body, *, before_data):
        before_data()

    def owner(self):
        with self.client.session_transaction() as session:
            session["owner"] = True
            session["csrf"] = "csrf-value"

    def post(self, **changes):
        values = dict(csrf="csrf-value", operation="forward", sender=self.account.username,
                      recipient="recipient@example.test")
        values.update(changes)
        return self.client.post(self.path, data=values)

    def test_scanner_get_and_unauthenticated_post_never_send_or_show_report(self):
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("Важная встреча", response.text)
        self.assertIn("Пароль сервиса", response.text)
        self.assertEqual(self.post().status_code, 400)
        self.sender.assert_not_called()

    def test_existing_owner_login_csrf_rotation(self):
        self.client.get(self.path)
        with self.client.session_transaction() as session:
            csrf = session["csrf"]
        response = self.client.post(self.path, data=dict(operation="login", csrf=csrf, password=PASSWORD))
        self.assertEqual(response.status_code, 303)
        with self.client.session_transaction() as session:
            self.assertTrue(session["owner"])
            self.assertNotEqual(session["csrf"], csrf)
        self.sender.assert_not_called()

    def test_owner_get_shows_sender_empty_destination_and_escaped_exact_report(self):
        self.owner()
        response = self.client.get(self.path)
        self.assertIn("owner@yandex.ru", response.text)
        self.assertNotIn("pab@gazprombank.ru", response.text)
        self.assertIn('type="email" name="recipient"', response.text)
        self.assertNotIn('name="recipient" value=', response.text)
        self.assertIn("Потенциал при принятии", response.text)
        self.assertIn("Вложение: подробный расчёт", response.text)
        self.assertIn("Важная встреча", response.text)
        self.assertIn("&lt;script&gt;", response.text)
        self.assertNotIn("<script>", response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.sender.assert_not_called()

    def test_post_uses_entered_destination_and_same_yandex_sender_then_no_duplicate(self):
        self.owner()
        response = self.post(recipient="recipient@example.test")
        self.assertEqual(response.status_code, 303)
        account, body = self.sender.call_args.args
        self.assertEqual(account.recipient, "recipient@example.test")
        self.assertEqual(account.username, "owner@yandex.ru")
        message = BytesParser(policy=policy.default).parsebytes(body)
        self.assertEqual(message["To"], "recipient@example.test")
        self.assertEqual(message["From"].addresses[0].addr_spec, "owner@yandex.ru")
        self.assertEqual(message["X-Schedule-Report"], self.saved["digest"])
        self.assertNotIn("/recommendations/", message.get_body(preferencelist=("plain",)).get_content())
        self.post(); self.client.get(self.path)
        self.assertEqual(self.sender.call_count, 1)

    def test_external_post_and_preview_share_redacted_report_without_private_payload(self):
        private = meeting("private", title="Встреча SECRET_PRIVATE", description="SECRET_DESCRIPTION",
                          attendees=(("secret-person@example.test", "SECRET_PERSON"),))
        from test_optimization_v2 import work
        public = work(day=3, start='15:00', end='16:00',
                      description='Можно сократить встречу до 30 мин без дополнительной подготовки')
        report = analyze([private, public], now=self.now)
        with store(self.directory) as journal:
            saved = journal.save("privacy-test", report)
            url = forwarding.issue_url(journal, "privacy-test", now=self.now,
                                       base_url="https://calendar.example.test", secret=SECRET)
        path = url.removeprefix("https://calendar.example.test")
        self.owner()
        preview = self.client.get(path)
        self.assertNotIn("SECRET", preview.text)
        self.assertIn("учётом другой занятости", preview.text)
        response = self.client.post(path, data=dict(csrf="csrf-value", operation="forward",
                                    sender=self.account.username, recipient="colleague@example.test"))
        self.assertEqual(response.status_code, 303)
        account, raw = self.sender.call_args.args
        message = BytesParser(policy=policy.default).parsebytes(raw)
        for part in ("plain", "html"):
            text = message.get_body(preferencelist=(part,)).get_content()
            self.assertNotIn("SECRET", text)
            self.assertNotIn("secret-person", text)
            self.assertNotIn("SECRET", text)
        self.assertEqual(message["X-Schedule-Report"], saved["digest"])

    def test_csrf_missing_and_wrong_operation_do_not_send(self):
        self.owner()
        self.assertEqual(self.post(csrf="bad").status_code, 400)
        self.assertEqual(self.post(operation="delete").status_code, 400)
        self.sender.assert_not_called()

    def test_sender_change_requires_new_review(self):
        self.owner()
        self.assertEqual(self.post(sender="old@yandex.ru").status_code, 400)
        self.sender.assert_not_called()

    def test_signed_link_expiry_and_tampering(self):
        self.owner()
        modified = self.path[:-1] + ("A" if self.path[-1] != "A" else "B")
        self.assertEqual(self.client.get(modified).status_code, 400)
        self.now += timedelta(days=7)
        self.assertEqual(self.client.get(self.path).status_code, 400)
        self.assertEqual(self.post().status_code, 400)
        self.sender.assert_not_called()

    def test_mutated_report_cannot_be_forwarded_with_old_link(self):
        self.owner()
        with store(self.directory) as journal:
            report = dict(self.report, issues=["changed"])
            journal.save("daily-2026-12-02", report)
        self.assertEqual(self.post().status_code, 400)
        self.sender.assert_not_called()

    def test_non_yandex_transport_rejected(self):
        self.owner()
        with patch.object(forwarding, "settings", side_effect=OptimizationError("Настройте Яндекс")):
            self.assertEqual(self.post().status_code, 400)
        self.sender.assert_not_called()
        with patch.object(forwarding.MailSettings, "from_environment", return_value=MailSettings("x@example.test", "pw", "x@example.test", host="smtp.example.test")):
            with self.assertRaises(OptimizationError):
                forwarding.settings()

    def test_lost_reply_is_not_replayed(self):
        self.owner()
        def uncertain(settings, body, *, before_data):
            before_data()
            raise SMTPDeliveryUncertain("unknown")
        self.sender.side_effect = uncertain
        self.post(); self.post()
        self.assertEqual(self.sender.call_count, 1)
        self.assertIn("повтор заблокирован", self.client.get(self.path).text)

    def test_transient_rejection_only_retried_on_explicit_post_after_five_minutes(self):
        self.owner()
        self.sender.side_effect = SMTPDeliveryError("offline", retryable=True)
        self.post(); self.post()
        self.assertEqual(self.sender.call_count, 1)
        self.now += timedelta(minutes=5)
        self.client.get(self.path)
        self.assertEqual(self.sender.call_count, 1)
        self.sender.side_effect = self.accept
        self.post()
        self.assertEqual(self.sender.call_count, 2)

    def test_submission_intent_commit_then_error_remains_uncertain(self):
        self.owner()
        original = Store.transition
        def fail(journal, key, channel, state, **kwargs):
            original(journal, key, channel, state, **kwargs)
            if state == "submitting":
                raise OSError("after commit")
        with patch.object(Store, "transition", fail):
            self.post()
        self.post()
        self.assertEqual(self.sender.call_count, 1)
        with store(self.directory) as journal:
            channel = forwarding.receipt_channel("recipient@example.test")
            self.assertEqual(journal.receipts("daily-2026-12-02")[channel]["state"], "uncertain")

    def test_separate_recipients_have_independent_receipts_and_message_ids(self):
        self.owner()
        self.post(recipient="first@example.test")
        first = BytesParser(policy=policy.default).parsebytes(self.sender.call_args.args[1])
        self.post(recipient="second@example.test")
        second = BytesParser(policy=policy.default).parsebytes(self.sender.call_args.args[1])
        self.post(recipient=" FIRST@EXAMPLE.TEST ")
        self.assertEqual(self.sender.call_count, 2)
        self.assertNotEqual(first["Message-ID"], second["Message-ID"])
        self.assertEqual(first["X-Schedule-Report"], second["X-Schedule-Report"])
        with store(self.directory) as journal:
            self.assertEqual(len(journal.receipts("daily-2026-12-02")), 2)

    def test_empty_invalid_multiple_or_injected_address_never_sends(self):
        self.owner()
        for value in ("", " ", "x", "x@", "a@example.test,b@example.test", "a@example.test;b@example.test",
                      "Name <a@example.test>", "a@example.test\r\nBcc: other@example.test",
                      "a@example.test\n", "a@example.test\x00", "<script>@example.test", "я@example.test"):
            with self.subTest(value=value):
                response = self.post(recipient=value)
                self.assertEqual(response.status_code, 400)
                self.assertIn('name="recipient"', response.text)
        self.sender.assert_not_called()
        with store(self.directory) as journal:
            self.assertEqual(journal.receipts("daily-2026-12-02"), {})
            self.assertFalse(journal.get("daily-2026-12-02")["frozen"])

    def test_get_query_does_not_prefill_recipient_and_get_after_send_remains_blank(self):
        self.owner()
        response = self.client.get(self.path + "?recipient=other@example.test")
        self.assertNotIn("other@example.test", response.text)
        self.post()
        response = self.client.get(self.path)
        self.assertIn("Получатель: recipient@example.test", response.text)
        self.assertIn('type="email" name="recipient" placeholder=', response.text)
        self.assertNotIn('name="recipient" value=', response.text)
        self.assertEqual(self.sender.call_count, 1)

    def test_legacy_forward_receipt_still_prevents_duplicate_to_original_address(self):
        self.owner()
        with store(self.directory) as journal:
            journal.prepare_forward("daily-2026-12-02")
            journal.transition("daily-2026-12-02", "forward", "submitting", attempt=True)
        self.post(recipient="pab@gazprombank.ru")
        self.sender.assert_not_called()
        self.post(recipient="different@example.test")
        self.assertEqual(self.sender.call_count, 1)

    def test_daily_deliveries_cannot_dispatch_forward_receipt(self):
        from calendar_digest import optimization_automation as automation
        with store(self.directory) as journal:
            journal.freeze("daily-2026-12-02")
            for channel in ("email", "push"):
                journal.transition("daily-2026-12-02", channel, "accepted")
            journal.prepare_forward("daily-2026-12-02")
            channel = forwarding.receipt_channel("recipient@example.test")
            journal.prepare_forward("daily-2026-12-02", channel)
            with patch.object(automation, "send_notification") as push, patch.object(automation, "submit_message") as mail:
                with patch.dict("os.environ", {"DIGEST_PUBLIC_URL":"https://calendar.example.test", "DIGEST_ACTION_SECRET":SECRET}):
                    automation._deliver(journal, "daily-2026-12-02", clock=lambda:self.now)
                push.assert_not_called(); mail.assert_not_called()
            self.assertEqual(journal.receipts("daily-2026-12-02")["forward"]["state"], "pending")
            self.assertEqual(journal.receipts("daily-2026-12-02")[channel]["state"], "pending")

    def test_push_button_link_and_caption_are_encrypted(self):
        payload = _payload(SETTINGS, title="🟣 Рекомендации", message="Подробности в письме",
                           url=self.url, url_title=forwarding.BUTTON)
        values = parse_qs(payload.decode())
        self.assertEqual(decrypted(values["url"][0]), self.url)
        self.assertEqual(decrypted(values["url_title"][0]), forwarding.BUTTON)
        self.assertNotIn(self.url, payload.decode())
        with self.assertRaises(PushError):
            _payload(SETTINGS, title="Тест", message="Тест", url=None, url_title="Кнопка")


if __name__ == "__main__":
    unittest.main()
