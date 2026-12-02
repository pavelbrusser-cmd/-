"""Owner-initiated forwarding of the exact saved report through existing Yandex SMTP."""

from base64 import urlsafe_b64encode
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
from .smtp_delivery import MailSettings, SMTPDeliveryError, SMTPDeliveryUncertain, submit_message

RECIPIENT = "pab@gazprombank.ru"
BUTTON = "Отправить на pab@gazprombank.ru"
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


def settings():
    value = replace(MailSettings.from_environment(), recipient=RECIPIENT)
    if value.host.casefold() not in {"smtp.yandex.ru", "smtp.yandex.com"}:
        raise OptimizationError("Для отправки рекомендаций требуется существующий SMTP Яндекса.")
    return value


def forward(journal, token, *, clock, secret, expected_sender):
    link, saved = read_link(journal, token, now=clock(), secret=secret)
    key = link["key"]
    account = settings()
    if not hmac.compare_digest(account.username.encode(), expected_sender.encode()):
        raise OptimizationError("Адрес отправителя изменился. Откройте страницу заново.")
    journal.prepare_forward(key)
    journal.recover(key)
    receipt = journal.receipts(key)["forward"]
    if receipt["state"] not in {"pending", "retry"}:
        return receipt["state"]
    if receipt["retry_at"] and local(clock()) < local(datetime.fromisoformat(receipt["retry_at"])):
        return "retry"
    body, html, _ = render(saved["report"])  # Never forward the private action link.
    message = EmailMessage(policy=SMTP)
    message["From"] = Address(display_name=account.sender_name, addr_spec=account.username)
    message["To"] = Address(addr_spec=RECIPIENT)
    message["Subject"] = "Рекомендации по графику на " + saved["report"]["first_day"]
    message["Date"] = format_datetime(local(clock()))
    identity = hashlib.sha256((key + ":" + RECIPIENT).encode()).hexdigest()
    message["Message-ID"] = f"<recommendations-forward-{identity}@{account.username.split('@')[1]}>"
    message["X-Schedule-Report"] = saved["digest"]
    message.set_content(body, charset="utf-8")
    message.add_alternative(html, subtype="html", charset="utf-8")
    journal.transition(key, "forward", "sending", attempt=True)

    def checkpoint():
        # Authentication may take long enough for the seven-day link to expire.
        read_link(journal, token, now=clock(), secret=secret)
        journal.transition(key, "forward", "submitting")

    try:
        submit_message(account, message.as_bytes(), before_data=checkpoint)
    except SMTPDeliveryUncertain:
        journal.transition(key, "forward", "uncertain")
    except SMTPDeliveryError as error:
        journal.transition(key, "forward", "retry" if error.retryable else "failed",
                           retry_at=(local(clock()) + timedelta(minutes=5)).isoformat() if error.retryable else None)
    except Exception:
        uncertain = journal.receipts(key)["forward"]["state"] == "submitting"
        journal.transition(key, "forward", "uncertain" if uncertain else "retry",
                           retry_at=(local(clock()) + timedelta(minutes=5)).isoformat() if not uncertain else None)
    else:
        if journal.receipts(key)["forward"]["state"] != "submitting":
            raise OptimizationError("Транспорт не подтвердил границу отправки.")
        journal.transition(key, "forward", "accepted")
    return journal.receipts(key)["forward"]["state"]
