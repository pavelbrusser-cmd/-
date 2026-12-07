"""Wire-level regressions: Cyrillic, attachments and the final SMTP boundary."""

from email.headerregistry import Address
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default, SMTP
import re
import unittest
from unittest.mock import patch

from calendar_digest.email_encoding import (
    EmailEncodingError, compatible_bytes, has_base64, serialize_message,
)
from calendar_digest.smtp_delivery import submit_message
from test_smtp_delivery import FakeSMTP, SETTINGS, DAY, STAMP, example, make_message


class EncodingTests(unittest.TestCase):
    def message(self):
        msg = EmailMessage(policy=SMTP)
        msg['From'] = Address(display_name='Павел Бруссер', addr_spec='sender@example.test')
        msg['To'] = 'secretary@example.test'
        msg['Cc'] = 'owner@example.test'
        msg['Subject'] = 'Пятничные напоминания — проверка кириллицы'
        msg['Message-ID'] = '<unchanged@example.test>'
        msg['X-Schedule-Report'] = 'stable-report-digest'
        msg.set_content('Встреча в 15:00\nСсылка: https://example.test/?a=1&b=2\n')
        msg.add_alternative('<p>Встреча в 15:00</p><a href="https://example.test/?a=1&b=2">Открыть</a>', subtype='html')
        return msg

    def assert_wire(self, raw):
        self.assertTrue(raw.isascii())
        parsed = BytesParser(policy=default).parsebytes(raw)
        self.assertFalse(has_base64(parsed))
        for word in re.findall(rb'=\?[^?]+\?[qQ]\?[^?]*\?=', raw):
            self.assertLessEqual(len(word), 75)
        self.assertLessEqual(max(map(len, raw.split(b'\r\n'))), 998)
        for part in parsed.walk():
            self.assertFalse(part.defects)
            if not part.is_multipart():
                self.assertEqual(part['Content-Transfer-Encoding'], 'quoted-printable')
                if part.get_content_maintype() == 'text':
                    self.assertEqual(part.get_content_charset(), 'utf-8')
        return parsed

    def test_cyrillic_headers_bodies_and_urls_roundtrip(self):
        original = self.message()
        result = self.assert_wire(serialize_message(original))
        for header in ('To', 'Cc', 'Subject', 'Message-ID', 'X-Schedule-Report'):
            self.assertEqual(str(result[header]), str(original[header]))
        self.assertEqual(str(make_header(decode_header(dict(result.raw_items())['From']))),
                         str(original['From']))
        for before, after in zip(original.iter_parts(), result.iter_parts()):
            self.assertEqual(after.get_payload(decode=True), before.get_payload(decode=True))

    def test_long_cyrillic_subject_and_address_fold_without_corruption(self):
        msg = self.message()
        name = ('Очень длинное имя ' * 20).strip()
        msg.replace_header('From', Address(display_name=name, addr_spec='sender@example.test'))
        msg.replace_header('Subject', ('Длинная тема 123 ' * 25).strip())
        result = self.assert_wire(serialize_message(msg))
        # Decode the actual RFC 2047 wire header. HeaderRegistry in Python
        # 3.12 inserts spaces between adjacent encoded-words in address phrases.
        self.assertEqual(str(make_header(decode_header(dict(result.raw_items())['From']))),
                         name + ' <sender@example.test>')
        self.assertEqual(str(result['Subject']), str(msg['Subject']))

    def test_binary_and_utf8_html_attachments_are_lossless(self):
        msg = self.message()
        binary = bytes(range(256)) * 3 + b'\r\n\n\rEND \t\r\n'
        html = '<p>Подробный отчёт</p>\r\n'.encode()
        msg.add_attachment(binary, maintype='application', subtype='pdf', filename='Документ № 1.pdf')
        msg.add_attachment(html, maintype='text', subtype='html', filename='Расчёт.html')
        attachments = list(self.assert_wire(serialize_message(msg)).iter_attachments())
        self.assertEqual([p.get_filename() for p in attachments], ['Документ № 1.pdf', 'Расчёт.html'])
        self.assertEqual(attachments[0].get_payload(decode=True), binary)
        self.assertEqual(attachments[1].get_payload(decode=True), html)

    def test_legacy_base64_message_converts_once_and_keeps_identity(self):
        msg = self.message()
        legacy = msg.as_bytes()
        self.assertTrue(has_base64(BytesParser(policy=default).parsebytes(legacy)))
        converted = compatible_bytes(legacy)
        parsed = self.assert_wire(converted)
        self.assertEqual(parsed['Message-ID'], msg['Message-ID'])
        self.assertEqual(parsed['X-Schedule-Report'], msg['X-Schedule-Report'])
        self.assertEqual(compatible_bytes(converted), converted)
        old = BytesParser(policy=default).parsebytes(legacy)
        for before, after in zip(old.iter_parts(), parsed.iter_parts()):
            self.assertEqual(after.get_payload(decode=True), before.get_payload(decode=True))

    def test_smtp_transmits_converted_legacy_bytes_after_one_checkpoint(self):
        smtp = FakeSMTP()
        checkpoints = []
        with patch('calendar_digest.smtp_delivery._connect', return_value=smtp):
            submit_message(SETTINGS, self.message().as_bytes(), before_data=lambda: checkpoints.append(True))
        self.assert_wire(smtp.payload)
        self.assertEqual(checkpoints, [True])
        self.assertEqual(smtp.commands.count('data'), 1)

    def test_invalid_charset_fails_before_network(self):
        msg = EmailMessage()
        msg.set_content(b'\xff', maintype='text', subtype='plain', cte='base64')
        msg.set_param('charset', 'utf-8')
        with patch('calendar_digest.smtp_delivery._connect') as connect:
            from calendar_digest.smtp_delivery import SMTPDeliveryError
            with self.assertRaises(SMTPDeliveryError):
                submit_message(SETTINGS, msg.as_bytes(), before_data=lambda: self.fail('DATA'))
            connect.assert_not_called()

    def test_signed_message_is_not_silently_invalidated(self):
        msg = self.message()
        msg['DKIM-Signature'] = 'synthetic'
        with self.assertRaises(EmailEncodingError):
            serialize_message(msg)

    def test_digest_builder_uses_same_wire_policy(self):
        raw = make_message(DAY, [example()], '<p>График</p>', SETTINGS,
                           message_id='<digest@example.test>', generated_at=STAMP)
        self.assert_wire(raw)
