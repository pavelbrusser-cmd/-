"""Owner-initiated forwarding of the exact saved report through existing Yandex SMTP."""

from base64 import urlsafe_b64encode
from .email_encoding import serialize_message

from dataclasses import replace
from datetime import datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime
import hashlib
import hmac
import os
import re

from .action_links import public_url
from .optimization import local, render
from .optimization_store import OptimizationError
from .optimization_working_copy import render_working
from .smtp_delivery import MailSettings, SMTPDeliveryError, SMTPDeliveryUncertain, submit_message, _address

BUTTON = "Отправить по почте"
_TOKEN = re.compile(r"([A-Za-z0-9_-]{43})\.([A-Za-z0-9_-]{43})\Z")


def _sign(identifier, secret):
    if not isinstance(secret, str) or len(secret) < 32:
        raise OptimizationError("Для кнопки отправки требуется действующий DIGEST_ACTION_SECRET.")
    return urlsafe_b64encode(hmac.new(secret.encode(), ("optimization-forward:" + identifier).encode(), hashlib.sha256).digest()).decode().rstrip("=")


def issue_url(journal, key, *, now, base_url=None, secret=None):
    base = public_url(base_url or os.environ.get("DIGEST_PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL", ""))
    secret = secret if secret is not None else os.environ.get("DIGEST_ACTION_SECRET", "")
    saved = journal.get(key)
    if saved is None:
        raise OptimizationError("Сначала сохраните отчёт рекомендаций.")
    identifier, expires = journal.forward_link(key, saved["digest"], (local(now) + timedelta(days=7)).isoformat())
    return base + "/recommendations/" + identifier + "." + _sign(identifier, secret)


def read_link(journal, token, *, now, secret):
    match = _TOKEN.fullmatch(token)
    if not match or not hmac.compare_digest(_sign(match[1], secret), match[2]):
        raise OptimizationError("Ссылка рекомендаций недоступна.")
    link = journal.read_forward_link(match[1])
    if local(now) >= local(datetime.fromisoformat(link["expires_at"])):
        raise OptimizationError("Срок ссылки истёк. Подготовьте новый отчёт.")
    saved = journal.get(link["key"])
    if saved is None or saved["digest"] != link["digest"]:
        raise OptimizationError("Отчёт изменился; используйте ссылку из актуального сообщения.")
    return link, saved


def normalize_recipient(value):
    if not isinstance(value, str):
        raise OptimizationError("Введите один полный email в поле «Кому».")
    value = value.strip(" \t")
    if not _address(value):
        raise OptimizationError("Введите один полный email без имени, пробелов и разделителей в поле «Кому».")
    local_part, domain = value.rsplit("@", 1)
    return local_part + "@" + domain.lower()


def receipt_channel(recipient):
    recipient = normalize_recipient(recipient).casefold()
    # Keep receipts created by the former fixed-recipient implementation.
    # This is only a legacy receipt lookup, never a default destination.
    if recipient == "pab@gazprombank.ru":
        return "forward"
    return "forward:" + hashlib.sha256(recipient.encode()).hexdigest()


def settings(recipient=None):
    value = MailSettings.from_environment()
    if recipient is not None:
        value = replace(value, recipient=normalize_recipient(recipient))
    if value.host.casefold() not in {"smtp.yandex.ru", "smtp.yandex.com"}:
        raise OptimizationError("Для отправки рекомендаций требуется существующий SMTP Яндекса.")
    return value


def forward(journal, token, *, clock, secret, expected_sender, recipient):
    link, saved = read_link(journal, token, now=clock(), secret=secret)
    from .optimization_positive import disposition
    if disposition(saved["report"]) in {"none", "incomplete"}:
        raise OptimizationError("Нет обоснованных рекомендаций с положительной экономией для пересылки.")
    key = link["key"]
    recipient = normalize_recipient(recipient)
    account = settings(recipient)
    if not hmac.compare_digest(account.username.encode(), expected_sender.encode()):
        raise OptimizationError("Адрес отправителя изменился. Откройте страницу заново.")
    channel = receipt_channel(recipient)
    if saved["report"].get("schema",0)>=4 and recipient.casefold()=="pabs@gazprombank.ru":
        from .secretary_automation import deliver_shared,shared_state
        def approved():
            read_link(journal,token,now=clock(),secret=secret)
            return True
        deliver_shared(journal,key,clock=clock,gate=approved,prefix=channel)
        return shared_state(journal,key,channel)
    journal.prepare_forward(key, channel)
    journal.recover(key)
    receipt = journal.receipts(key)[channel]
    if receipt["state"] not in {"pending", "retry"}:
        return receipt["state"]
    if receipt["retry_at"] and local(clock()) < local(datetime.fromisoformat(receipt["retry_at"])):
        return "retry"
    body, html = render_working(saved["report"])  # Never forward private details or action links.
    message = EmailMessage(policy=SMTP)
    message["From"] = Address(display_name=account.sender_name, addr_spec=account.username)
    message["To"] = Address(addr_spec=recipient)
    title = "Рекомендации по графику на " + saved["report"]["first_day"]
    if saved["report"].get("schema",0)>=6 and not saved["report"].get("notice_kind"):
        from .optimization_positive_presentation import subject
        title = subject(saved["report"])
    message["Subject"] = title
    message["Date"] = format_datetime(local(clock()))
    identity = hashlib.sha256((key + ":" + recipient.casefold()).encode()).hexdigest()
    message["Message-ID"] = f"<recommendations-forward-{identity}@{account.username.split('@')[1]}>"
    message["X-Schedule-Report"] = saved["digest"]
    message.set_content(body, charset="utf-8")
    message.add_alternative(html, subtype="html", charset="utf-8")
    from .optimization_concise import attach_details
    attach_details(message, saved["report"], external=True)
    journal.transition(key, channel, "sending", attempt=True)

    def checkpoint():
        # Authentication may take long enough for the seven-day link to expire.
        read_link(journal, token, now=clock(), secret=secret)
        journal.transition(key, channel, "submitting")

    try:
        submit_message(account, serialize_message(message), before_data=checkpoint)
    except SMTPDeliveryUncertain:
        journal.transition(key, channel, "uncertain")
    except SMTPDeliveryError as error:
        journal.transition(key, channel, "retry" if error.retryable else "failed",
                           retry_at=(local(clock()) + timedelta(minutes=5)).isoformat() if error.retryable else None)
    except Exception:
        uncertain = journal.receipts(key)[channel]["state"] == "submitting"
        journal.transition(key, channel, "uncertain" if uncertain else "retry",
                           retry_at=(local(clock()) + timedelta(minutes=5)).isoformat() if not uncertain else None)
    else:
        if journal.receipts(key)[channel]["state"] != "submitting":
            raise OptimizationError("Транспорт не подтвердил границу отправки.")
        journal.transition(key, channel, "accepted")
    return journal.receipts(key)[channel]["state"]
