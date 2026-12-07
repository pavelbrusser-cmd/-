"""UTF-8/QP by default; approved bank messages use plain UTF-8/8bit.

No global charset registry mutation: parallel push encryption and other mail
builders retain their own policies. Binary attachment bytes are never decoded
as text. Existing frozen messages can be converted before SMTP, without
changing their identity, recipients, decoded content or delivery receipts.
"""

import binascii
from email.charset import Charset, QP
from email.header import Header
from email.headerregistry import HeaderRegistry
from email.message import Message
from email.parser import BytesParser
from email.policy import SMTP, compat32, default
from email.utils import formataddr
import re


POLICY = compat32.clone(linesep="\r\n", max_line_length=76)
_B_WORD = re.compile(r"=\?[^?\s]+\?[bB]\?[^?]*\?=")
_ADDRESS_HEADERS = {"from", "to", "cc", "bcc", "reply-to", "sender", "resent-from", "resent-to", "resent-cc", "resent-bcc", "resent-sender"}


class EmailEncodingError(ValueError):
    """Safe diagnostic without message contents."""


def _charset():
    charset = Charset("utf-8")
    charset.header_encoding = QP
    charset.body_encoding = QP
    return charset


def _header(name, value):
    text = str(value)
    if name.lower() in _ADDRESS_HEADERS:
        parsed = HeaderRegistry()(name, text)
        groups = []
        for group in parsed.groups:
            formatted = []
            for address in group.addresses:
                if address.display_name.isascii():
                    formatted.append(formataddr((address.display_name, address.addr_spec)))
                else:
                    # formataddr's charset encoder emits a single encoded-word,
                    # which can exceed RFC 2047's 75-character limit.
                    label = Header(address.display_name, _charset(), header_name=name,
                                   maxlinelen=76).encode(linesep="\r\n")
                    formatted.append(label + " <" + formataddr(("", address.addr_spec)) + ">")
            addresses = ", ".join(formatted)
            if group.display_name is not None:
                label = Header(group.display_name, _charset(), header_name=name,
                               maxlinelen=76).encode(linesep="\r\n")
                groups.append(label + ": " + addresses + ";")
            else:
                groups.append(addresses)
        return ", ".join(groups)
    if name.lower() in {"content-type", "content-disposition"}:
        # Parameter values (not encoded-words) use the standard RFC 2231 form.
        parsed = HeaderRegistry()(name, text)
        folded = parsed.fold(policy=SMTP)
        return folded.split(":", 1)[1].lstrip(" ").rstrip("\r\n")
    return Header(text, _charset() if not text.isascii() else "us-ascii", header_name=name)


def _convert(source):
    if source.get_content_type() in {"multipart/signed", "multipart/encrypted"} or source.get("DKIM-Signature"):
        raise EmailEncodingError("Нельзя перекодировать уже подписанное или зашифрованное MIME-письмо.")
    target = Message(policy=POLICY)
    for name, value in source.items():
        if name.lower() != "content-transfer-encoding":
            target[name] = _header(name, value)
    if source.is_multipart():
        for child in source.get_payload():
            target.attach(_convert(child))
        return target
    payload = source.get_payload(decode=True)
    if payload is None:
        raise EmailEncodingError("Не удалось прочитать содержимое MIME-части.")
    if source.get_content_maintype() == "text":
        try:
            # Project HTML attachments are UTF-8 byte payloads without a
            # charset parameter. Strict UTF-8 also covers plain ASCII.
            payload = payload.decode(source.get_content_charset() or "utf-8").encode("utf-8")
        except (UnicodeError, LookupError):
            raise EmailEncodingError("Не удалось подтвердить кодировку текста письма.") from None
        target.set_param("charset", "utf-8", header="Content-Type")
    # istext=False also escapes CR and LF. This preserves exact attachment
    # bytes on all platforms, including PDFs/Office files containing CRLF.
    encoded = binascii.b2a_qp(payload, quotetabs=True, istext=False).decode("ascii")
    target.set_payload(encoded.replace("\r\n", "\n").replace("\n", "\r\n"))
    target["Content-Transfer-Encoding"] = "quoted-printable"
    return target


def has_base64(message):
    for part in message.walk():
        if str(part.get("Content-Transfer-Encoding", "")).strip().lower() == "base64":
            return True
        if any(_B_WORD.search(str(value)) for _, value in part.raw_items()):
            return True
    return False


def serialize_message(message):
    from .bank_email import selected, serialize
    if selected(message):
        return serialize(message)
    try:
        raw = _convert(message).as_bytes(policy=POLICY)
        parsed = BytesParser(policy=default).parsebytes(raw)
        if not raw.isascii() or has_base64(parsed):
            raise EmailEncodingError("Не подтверждён единый формат письма без Base64.")
        return raw
    except EmailEncodingError:
        raise
    except Exception:
        raise EmailEncodingError("Не удалось сформировать письмо без Base64.") from None


def compatible_bytes(raw, *, recipient=None):
    """Final SMTP boundary, including queued legacy email and envelope routing."""
    parsed = BytesParser(policy=default).parsebytes(raw)
    from .bank_email import selected, serialize, is_plain_wire
    if selected(parsed, recipient):
        return raw if is_plain_wire(raw) else serialize(parsed)
    if has_base64(parsed) or not raw.isascii():
        return serialize_message(parsed)
    return raw
