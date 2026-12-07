from dataclasses import replace
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default
from unittest import TestCase
from unittest.mock import Mock, patch

from calendar_digest.bank_email import BANK, is_plain_wire, selected
from calendar_digest.email_encoding import compatible_bytes, serialize_message, EmailEncodingError
from calendar_digest.smtp_delivery import submit_message, SMTPDeliveryError, SMTPDeliveryUncertain
from test_smtp_delivery import FakeSMTP, SETTINGS, DAY, STAMP, example, make_message


class EightBitSMTP(FakeSMTP):
    def mail(self, sender, options=()):
        self.options = options
        return super().mail(sender)


class BankEmailTests(TestCase):
    def message(self):
        m = EmailMessage()
        m['From'] = 'Ваш календарь <sender@example.test>'
        m['To'] = 'Секретари <pabs@Gazprombank.ru>'
        m['Cc'] = 'brusser@mail.ru'
        m['Subject'] = 'Пятничные напоминания · с 2026-12-11'
        m['Message-ID'] = '<fixed@example.test>'
        m['X-Schedule-Report'] = 'same-report'
        m.set_content('Рабочие встречи\nРусский текст и ссылка https://example.test/check\n')
        m.add_alternative('<p>Рабочие встречи</p>', subtype='html')
        return m

    def test_plain_bytes_ascii_headers_identical_owner_copy_and_idempotence(self):
        raw = serialize_message(self.message())
        self.assertTrue(is_plain_wire(raw))
        p = BytesParser(policy=default).parsebytes(raw)
        self.assertEqual(p['Message-ID'], '<fixed@example.test>')
        self.assertEqual(p['X-Schedule-Report'], 'same-report')
        self.assertEqual(p['Subject'], 'Friday reminders - 2026-12-11')
        self.assertIn('Тема: Пятничные напоминания', p.get_content())
        self.assertIn('Русский текст'.encode(), raw)
        self.assertNotIn(b'base64', raw.lower()); self.assertNotIn(b'quoted-printable', raw.lower())
        for recipient in (BANK, 'brusser@mail.ru'):
            self.assertEqual(compatible_bytes(raw, recipient=recipient), raw)
            # Old queued Base64/HTML is also converted, without changing IDs.
            old = compatible_bytes(self.message().as_bytes(), recipient=recipient)
            self.assertTrue(is_plain_wire(old))
            self.assertEqual(BytesParser(policy=default).parsebytes(old)['Message-ID'], p['Message-ID'])

    def test_scope_exact_address_and_no_change_for_unrelated_owner_mail(self):
        for destination in ('pab@gazprombank.ru', 'other@gazprombank.ru', 'brusser@mail.ru'):
            m = self.message(); m.replace_header('To', destination)
            m.replace_header('Subject', BANK); m.set_payload(m.get_payload())
            self.assertFalse(selected(m))
            self.assertFalse(is_plain_wire(serialize_message(m)))
        m = self.message(); m.replace_header('To', 'owner@example.test')
        self.assertTrue(is_plain_wire(compatible_bytes(m.as_bytes(), recipient=BANK)))
        m.replace_header('Cc', BANK)
        self.assertTrue(is_plain_wire(serialize_message(m)))

    def test_html_details_moved_to_body_with_links_no_attachment_loss(self):
        m = self.message()
        m.add_attachment('<h2>Подробности</h2><p>Проверить бронь <a href="https://example.test/a">здесь</a></p>'.encode(),
                         maintype='text', subtype='html', filename='Детали.html')
        p = BytesParser(policy=default).parsebytes(serialize_message(m))
        self.assertFalse(p.is_multipart())
        self.assertIn('Подробности', p.get_content())
        self.assertIn('Проверить бронь', p.get_content())
        self.assertIn('https://example.test/a', p.get_content())
        self.assertNotIn('<h2>', p.get_content())
        m.add_attachment(b'\x00\xff', maintype='application', subtype='pdf', filename='file.pdf')
        with self.assertRaises(EmailEncodingError):
            serialize_message(m)

    def test_long_cyrillic_text_wraps_without_losing_words(self):
        m = self.message(); text = 'Очень длинное содержание ' * 150
        m.clear_content(); m.set_content(text, charset='utf-8')
        raw = serialize_message(m)
        self.assertTrue(is_plain_wire(raw))
        body = BytesParser(policy=default).parsebytes(raw).get_content().split('\r\n\r\n',1)[1]
        self.assertEqual(body.split(), text.split())

    def test_digest_builder_selects_bank_profile(self):
        raw = make_message(DAY, [example()], '<p>График</p>', replace(SETTINGS, recipient=BANK),
                           message_id='<digest@example.test>', generated_at=STAMP)
        self.assertTrue(is_plain_wire(raw))
        self.assertIn('Встреча'.encode(), raw)

    def test_smtp_negotiates_8bit_and_preserves_same_bytes_for_copy(self):
        raw = serialize_message(self.message())
        client = EightBitSMTP(); checkpoint = Mock()
        with patch('calendar_digest.smtp_delivery._connect', return_value=client):
            submit_message(replace(SETTINGS, recipient='brusser@mail.ru'), raw, before_data=checkpoint)
        self.assertEqual(client.options, ['BODY=8BITMIME'])
        self.assertEqual(client.payload, raw)
        checkpoint.assert_called_once_with()

    def test_control_builder_preserves_importance_and_restricted_content(self):
        from test_control_email_delivery import reminder, NOW
        from calendar_digest.control_email_delivery import make_control_email_message
        item = reminder(recipient=BANK)
        item.update(description='PRIVATE_DESCRIPTION', attendees=['private@example.test'])
        raw = make_control_email_message(item, replace(SETTINGS, recipient=BANK), generated_at=NOW)
        self.assertTrue(is_plain_wire(raw))
        p = BytesParser(policy=default).parsebytes(raw)
        self.assertEqual(p['Importance'], 'high')
        self.assertIn('Обсуждение проекта', p.get_content())
        self.assertNotIn('PRIVATE_DESCRIPTION', p.get_content())
        self.assertNotIn('private@example.test', p.get_content())

    def test_invalid_utf8_cannot_pass_wire_check(self):
        raw = serialize_message(self.message())
        self.assertFalse(is_plain_wire(raw+b'\xff'))

    def test_missing_extension_fails_before_mail_or_checkpoint_no_fallback(self):
        client = EightBitSMTP(has_8bitmime=False); checkpoint = Mock()
        with patch('calendar_digest.smtp_delivery._connect', return_value=client):
            with self.assertRaises(SMTPDeliveryError):
                submit_message(replace(SETTINGS, recipient=BANK), self.message().as_bytes(), before_data=checkpoint)
        checkpoint.assert_not_called()
        self.assertNotIn('mail', client.commands); self.assertNotIn('data', client.commands)

    def test_data_reply_loss_remains_uncertain(self):
        client = EightBitSMTP(data=OSError('lost')); checkpoint = Mock()
        with patch('calendar_digest.smtp_delivery._connect', return_value=client):
            with self.assertRaises(SMTPDeliveryUncertain):
                submit_message(replace(SETTINGS, recipient=BANK), self.message().as_bytes(), before_data=checkpoint)
        checkpoint.assert_called_once_with()
        self.assertEqual(client.commands.count('data'), 1)
