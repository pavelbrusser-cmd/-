"""Recipient-specific, owner-approved plain UTF-8/8bit email profile.

Select by actual envelope or To/Cc/Bcc address, so the owner's copy of a bank
message has exactly the same wire bytes. Never select by subject/body text.
"""

from email.headerregistry import Address, HeaderRegistry
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import SMTP, default
from html.parser import HTMLParser
import re
import textwrap

BANK = 'pabs@gazprombank.ru'
_ADDRESSES = {'from', 'sender', 'reply-to', 'to', 'cc', 'bcc'}


def selected(message, recipient=None):
    if recipient and recipient.casefold() == BANK:
        return True
    for name in ('To', 'Cc', 'Bcc'):
        for value in message.get_all(name, []):
            header = HeaderRegistry()(name, str(value))
            if any(a.addr_spec.casefold() == BANK for a in header.addresses):
                return True
    return False


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.links, self.hidden = [], [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1
        if self.hidden:
            return
        if tag in ('p', 'div', 'tr', 'li', 'br', 'h1', 'h2', 'h3', 'h4'):
            self.parts.append('\n')
        if tag in ('td', 'th'):
            self.parts.append(' | ')
        if tag == 'a':
            href = dict(attrs).get('href', '')
            self.links.append(href if href.startswith(('https://', 'http://', 'mailto:')) else '')

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.hidden = max(0, self.hidden - 1)
            return
        if self.hidden:
            return
        if tag == 'a' and self.links:
            href = self.links.pop()
            if href:
                self.parts.append(' (' + href + ')')
        if tag in ('p', 'div', 'tr', 'li', 'h1', 'h2', 'h3', 'h4'):
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _text(part):
    from .email_encoding import EmailEncodingError
    if part.get_content_type() not in ('text/plain', 'text/html'):
        raise EmailEncodingError('Вложение нельзя преобразовать в согласованный обычный текст.')
    text = part.get_payload(decode=True).decode(part.get_content_charset() or 'utf-8')
    if part.get_content_type() == 'text/html':
        parser = _Text()
        parser.feed(text)
        text = '\n'.join(line.strip() for line in ''.join(parser.parts).splitlines() if line.strip())
    return text.replace('\r\n', '\n').replace('\r', '\n')


def serialize(message):
    from .email_encoding import EmailEncodingError
    try:
        source = BytesParser(policy=default).parsebytes(message.as_bytes(policy=SMTP))
        for part in source.walk():
            if part.get_content_type() in ('multipart/signed', 'multipart/encrypted', 'message/rfc822') or part.get('DKIM-Signature'):
                raise EmailEncodingError('Нельзя автоматически изменить защищённое или вложенное письмо.')
        main = source.get_body(preferencelist=('plain', 'html'))
        if main is None:
            raise EmailEncodingError('В письме отсутствует текстовая версия.')
        body = _text(main)
        # Preserve current HTML detail attachments as text, never silently drop
        # a binary attachment or private rendering safeguards upstream.
        for attachment in source.iter_attachments():
            body += '\n\n' + (attachment.get_filename() or 'Подробности') + '\n' + _text(attachment)
        target = EmailMessage(policy=SMTP.clone(cte_type='8bit'))
        subject = str(source.get('Subject', 'Schedule Digest'))
        for name, value in source.items():
            lower = name.lower()
            if lower.startswith('content-') or lower == 'mime-version':
                continue
            if lower in _ADDRESSES:
                addresses = HeaderRegistry()(name, str(value)).addresses
                target[name] = ', '.join(str(Address(addr_spec=a.addr_spec)) for a in addresses)
            elif lower == 'subject' and not subject.isascii():
                titles = (('Пятничные', 'Friday reminders'), ('Выезды', 'Offsite meetings'),
                          ('Рекомендации', 'Schedule recommendations'), ('Ваш календарь', 'Calendar digest'),
                          ('ВНИМАНИЕ', 'Control reminders'))
                title = next((english for russian, english in titles if subject.startswith(russian)), 'Schedule Digest')
                dates = re.findall(r'\d{4}-\d{2}-\d{2}', subject)
                target[name] = title + (' - ' + ' / '.join(dates) if dates else '')
            else:
                if not str(value).isascii():
                    raise EmailEncodingError('Заголовок несовместим с обычным текстовым письмом.')
                target[name] = str(value)
        if not subject.isascii():
            body = 'Тема: ' + subject + '\n\n' + body
        lines = []
        for line in body.split('\n'):
            if len(line.encode('utf-8')) <= 998:
                lines.append(line)
            else:
                lines.extend(textwrap.wrap(line, width=200, break_long_words=False, break_on_hyphens=False))
        target.set_content('\n'.join(lines), charset='utf-8', cte='8bit')
        raw = target.as_bytes()
        headers = raw.split(b'\r\n\r\n', 1)[0]
        if not headers.isascii() or b'\x00' in raw or re.search(rb'=\?[^?]+\?[bBqQ]\?', headers) or max(map(len, raw.split(b'\r\n'))) > 998:
            raise EmailEncodingError('Не подтверждён формат обычного письма для банка.')
        return raw
    except EmailEncodingError:
        raise
    except Exception:
        raise EmailEncodingError('Не удалось подготовить обычное текстовое письмо для банка.') from None


def is_plain_wire(raw):
    parsed = BytesParser(policy=default).parsebytes(raw)
    headers = raw.split(b'\r\n\r\n', 1)[0]
    try:
        raw.decode('utf-8')
    except UnicodeError:
        return False
    return (not parsed.is_multipart() and parsed.get_content_type() == 'text/plain'
            and parsed.get_content_charset() == 'utf-8' and parsed['Content-Transfer-Encoding'] == '8bit'
            and parsed.get_content_disposition() != 'attachment'
            and headers.isascii() and b'\x00' not in raw and not re.search(rb'=\?[^?]+\?[bBqQ]\?', headers)
            and max(map(len, raw.split(b'\r\n'))) <= 998)
