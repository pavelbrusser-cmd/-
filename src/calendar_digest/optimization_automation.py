"""Isolated preview, preparation and delivery of one immutable evening report."""

from .email_encoding import serialize_message

from dataclasses import asdict, replace
from datetime import datetime, time, timedelta, timezone
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime
import hashlib
import json
import os
from pathlib import Path
import re

from .calendar_operation_lock import CalendarBusy, calendar_operation_lock
from .calendar_sync import CachedResource, sync_calendars, to_calendar_resources
from .contact_birthdays import contact_birthdays_enabled
from .contact_birthdays_source import collect_contact_birthdays
from .google_auth import GoogleCredentials, google_enabled
from .icloud import Credentials
from .mailru import MailRuCredentials
from .local_state import read_and_advance_snapshot, write_snapshot, write_private
from .optimization import MOSCOW, analyze, local, render
from .optimization_store import OptimizationError, store
from .optimization_selection import select_week
from .push_transport import PushoverSettings, PushError, PushUncertain, send_notification
from .push_style import notification_title
from .smtp_delivery import MailSettings, SMTPDeliveryError, SMTPDeliveryUncertain, submit_message

PREPARE = time(18, 40)
SEND = time(19)
FALLBACK = time(19, 20)
CUTOFF = time(19, 30)
FRESHNESS = timedelta(minutes=5)
RETRY = timedelta(minutes=5)
RECIPIENT = "brusser@mail.ru"


def now_utc():
    return datetime.now(timezone.utc)


def _collect(directory, journal, *, clock, include_today=False):
    # The outer namespace lock prevents concurrent preview/cycle/test work. The
    # shared parent gate additionally serializes all heavy calendar operations.
    state_directory = Path(os.environ.get("DIGEST_STATE_DIR") or directory)
    with calendar_operation_lock(state_directory):
        started = local(clock())
        cached = journal.cache() or {}
        synchronized = sync_calendars([CachedResource(**r) for r in cached.get("resources", [])])
        accounts = {"icloud": Credentials.from_environment().username}
        accounts.update({f"mailru_{n}": MailRuCredentials.from_environment(n).username for n in (1, 2, 3)})
        if google_enabled():
            accounts["google"] = GoogleCredentials.from_environment().expected_email
        resources = to_calendar_resources(synchronized.resources, account_emails=accounts)
        snapshot_path = Path(directory) / "optimization" / "calendar-state.json"
        old, snapshot = read_and_advance_snapshot(snapshot_path, resources)
        events, changes, dates = [], [], []
        first = started.date() + timedelta(days=0 if include_today else 1)
        for day, selection in select_week(resources, first, previous_resources=snapshot.previous,
                                          series_previous_resources=snapshot.series_previous,
                                          days_count=8 if include_today else 7):
            events.extend(selection.events)
            for change in selection.series_changes:
                before = ", ".join(i.start + " — " + (i.end or "?") for i in change.old_intervals) or "нет"
                after = ", ".join(i.start + " — " + (i.end or "?") for i in change.new_intervals) or "нет"
                changes.append(f"{day}: серия {change.title}: {before} → {after}")
        if contact_birthdays_enabled():
            birthdays = collect_contact_birthdays()
            for offset in range(7):
                day = first + timedelta(days=offset)
                for contact in birthdays.contacts:
                    if (contact.month, contact.day) == (day.month, day.day):
                        dates.append(f"{day:%d.%m}: день рождения — {contact.name}")
        finished = local(clock())
        if finished.date() != started.date():
            raise OptimizationError("Дата изменилась во время сбора; требуется повтор анализа.")
        issues = [] if old.current else ["Первый снимок рекомендаций: прежние переносы до начала наблюдения неизвестны."]
        report = analyze(events, now=finished, issues=issues, changes=changes, significant_dates=dates)
        report["collected_at"] = started.isoformat()
        report["calendar_count"] = synchronized.calendar_count
        # All enabled sources, birthdays and parsing succeeded. This namespace
        # never consumes or writes the digest's move history or push queue.
        write_snapshot(snapshot_path, snapshot)
        journal.save_cache(dict(resources=[asdict(r) for r in synchronized.resources]))
        return report


def _fresh(report, now):
    try:
        age = local(now) - local(datetime.fromisoformat(report["collected_at"]))
        return timedelta(0) <= age <= FRESHNESS
    except (ValueError, KeyError, TypeError):
        return False


def _summary(journal, key):
    saved = journal.get(key)
    from .optimization_positive import disposition
    return dict(report_id=key, prepared=saved is not None,
                disposition=disposition(saved["report"]) if saved else None,
                complete=saved["report"]["complete"] if saved else None,
                frozen=saved["frozen"] if saved else False,
                digest=saved["digest"] if saved else None,
                deliveries=journal.receipts(key))


def preview(directory, *, clock=now_utc, kind="daily"):
    if kind not in {"daily", "trips", "weekly"}:
        raise OptimizationError("Неизвестный вид предпросмотра.")
    with store(directory) as journal:
        report = _collect(directory, journal, clock=clock, include_today=True) if kind=="weekly" else _collect(directory, journal, clock=clock)
        if kind!="daily": report["notice_kind"]=kind
        # Content-addressed preview: test delivery can only use the exact
        # reviewed report, never a silently recollected replacement.
        from .optimization_store import encoded
        digest = hashlib.sha256(encoded(report).encode()).hexdigest()
        key = "preview-" + digest
        journal.save(key, report)
        from .optimization_forward import issue_url
        forward_url = None
        from .optimization_positive import disposition
        if disposition(report) not in {"none", "incomplete"} and kind!="weekly" and os.environ.get("DIGEST_ACTION_SECRET") and (os.environ.get("DIGEST_PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL")):
            forward_url = issue_url(journal, key, now=clock())
        root = Path(directory) / "optimization"
        body, html, push = render(report, forward_url=forward_url)
        if forward_url:
            push += "\n\nКнопка: Отправить по почте\n" + forward_url
        paths = {"text": root / f"{key}.txt", "html": root / f"{key}.html",
                 "push": root / f"{key}-push.txt", "json": root / f"{key}.json"}
        for kind, content in (("text", body), ("html", html), ("push", push), ("json", encoded(report))):
            write_private(paths[kind], content)
        if report.get("schema",0)>=5 and not report.get("notice_kind"):
            from .optimization_concise import details
            detail_html = details(report)[1]
            if detail_html:
                paths["details"] = root / f"{key}-details.html"
                write_private(paths["details"], detail_html)
        return {**_summary(journal, key), "forward_button_ready": bool(forward_url),
                "files": {kind: str(path) for kind, path in paths.items()}}


def _email(report, key, digest, settings, *, test, forward_url):
    body, html, _ = render(report, forward_url=forward_url)
    message = EmailMessage(policy=SMTP)
    message["From"] = Address(display_name=settings.sender_name, addr_spec=settings.username)
    message["To"] = Address(addr_spec=RECIPIENT)
    heading="Выезды — подготовка на " if report.get("notice_kind")=="trips" else "Рекомендации по графику на "
    title = heading + report["first_day"]
    if report.get("schema", 0)>=6 and not report.get("notice_kind"):
        from .optimization_positive_presentation import subject
        title = subject(report)
    message["Subject"] = ("[Проверка] " if test else "") + title
    message["Date"] = format_datetime(datetime.fromisoformat(report["generated_at"]))
    message["Message-ID"] = f"<optimization-{hashlib.sha256(key.encode()).hexdigest()}@{settings.username.split('@')[1]}>"
    message["X-Schedule-Report"] = digest
    message.set_content(body, charset="utf-8")
    message.add_alternative(html, subtype="html", charset="utf-8")
    from .optimization_concise import attach_details
    attach_details(message, report)
    return serialize_message(message)


def _deliver(journal, key, *, clock, test=False):
    from .optimization_forward import issue_url, BUTTON
    from .secretary_automation import delivery_allowed, deliver_shared
    report=journal.get(key)["report"]
    if report.get("notice_kind")=="weekly":
        return deliver_shared(journal,key,clock=clock,gate=lambda: test or delivery_allowed(report,key,clock()))
    from .optimization_positive import disposition
    mode = disposition(report)
    if mode == "none":
        journal.freeze(key)
        journal.recover(key)
        for channel, receipt in journal.receipts(key).items():
            if channel in {"email", "push"} and receipt["state"] in {"pending", "retry"}:
                journal.transition(key, channel, "suppressed_zero")
        if not test:
            journal.reset_analysis_alert()
        return _summary(journal, key)
    forward_url = None if mode == "incomplete" else issue_url(journal, key, now=clock())
    journal.freeze(key)
    journal.recover(key)
    saved = journal.get(key)
    report = saved["report"]
    if mode == "positive" and not test:
        journal.reset_analysis_alert()
    for channel, receipt in journal.receipts(key).items():
        if channel not in {"email", "push"}:
            continue  # Forwarding is exclusively an authenticated manual POST.
        now = local(clock())
        if not test and not delivery_allowed(report,key,now):
            break
        if receipt["state"] not in {"pending", "retry"}:
            continue
        if receipt["retry_at"] and now < local(datetime.fromisoformat(receipt["retry_at"])):
            continue
        if mode == "incomplete" and not test:
            if journal.analysis_alert_seen(channel, key):
                journal.transition(key, channel, "suppressed_duplicate")
                continue
            journal.track_analysis_alert(channel, key)
        journal.transition(key, channel, "sending", attempt=True)
        submitted = False

        def checkpoint():
            nonlocal submitted
            current = local(clock())
            if not test and not delivery_allowed(report,key,current):
                raise OptimizationError("Окно отправки закончилось.")
            journal.transition(key, channel, "submitting")
            submitted = True

        try:
            if channel == "email":
                settings = replace(MailSettings.from_environment(), recipient=RECIPIENT)
                submit_message(settings, _email(report, key, saved["digest"], settings, test=test,
                                                forward_url=forward_url), before_data=checkpoint)
            else:
                settings = PushoverSettings.from_environment()
                _, _, message = render(report)
                title = "Расчёт экономии недоступен" if mode == "incomplete" else "Рекомендации по графику"
                if report.get("notice_kind") == "trips":
                    title = "Выезды — подготовка"
                content = dict(title=notification_title("optimization", title, test=test),
                               message=message, url=forward_url, url_title=BUTTON if forward_url else None)
                if not test and report.get("notice_kind") == "trips":
                    from .morning_push import send_notice
                    send_notice(journal.directory, identity="notice:" + key, day=key.removeprefix("trips-"),
                                settings=settings, clock=clock, before_send=checkpoint,
                                transport=send_notification, **content)
                else:
                    send_notification(settings, **content, before_send=checkpoint)
        except (SMTPDeliveryUncertain, PushUncertain):
            journal.transition(key, channel, "uncertain")
        except (SMTPDeliveryError, PushError) as error:
            journal.transition(key, channel, "retry" if error.retryable else "failed",
                               retry_at=(local(clock()) + RETRY).isoformat() if error.retryable else None)
        except Exception:
            # Unexpected post-checkpoint failures may hide successful delivery.
            # A commit can succeed and then raise before the callback returns.
            # Read the durable intent, not just the in-process boolean.
            uncertain = submitted or journal.receipts(key)[channel]["state"] == "submitting"
            journal.transition(key, channel, "uncertain" if uncertain else "retry",
                               retry_at=(local(clock()) + RETRY).isoformat() if not uncertain else None)
        else:
            if not submitted:
                raise OptimizationError("Транспорт не подтвердил границу отправки.")
            journal.transition(key, channel, "accepted")
    return _summary(journal, key)


def send_test(directory, *, report_id, acknowledge_preview=False, clock=now_utc):
    if not acknowledge_preview or not re.fullmatch(r"preview-[0-9a-f]{64}", report_id):
        raise OptimizationError("Для проверки укажите ID просмотренного отчёта и --acknowledge-preview.")
    with store(directory) as journal:
        saved = journal.get(report_id)
        if saved is None:
            raise OptimizationError("Предпросмотр не найден; сначала подготовьте отчёт.")
        key = "test-" + report_id.removeprefix("preview-")
        journal.save(key, saved["report"])
        return _deliver(journal, key, clock=clock, test=True)


def status(directory, *, clock=now_utc):
    from .runtime import optimization_enabled
    with store(directory) as journal:
        return {"enabled": optimization_enabled(), **_summary(journal, "daily-" + local(clock()).date().isoformat())}


def cycle(directory, *, clock=now_utc):
    from .runtime import optimization_enabled
    if not optimization_enabled():
        return {"enabled": False, "sent": False}
    now = local(clock())
    from .secretary_automation import notice_window, notice_cycle
    window=notice_window(now)
    if window:
        return notice_cycle(directory,clock=clock,window=window)
    if not PREPARE <= now.time() < CUTOFF:
        return {"enabled": True, "activity": "outside_window"}
    key = "daily-" + now.date().isoformat()
    with store(directory) as journal:
        saved = journal.get(key)
        if saved and saved["frozen"]:
            return _deliver(journal, key, clock=clock)
        if saved is None or not _fresh(saved["report"], now):
            try:
                if now.time() >= FALLBACK:
                    raise OptimizationError("Свежий анализ не подготовлен до резервного окна отправки.")
                report = _collect(directory, journal, clock=clock)
            except CalendarBusy:
                if local(clock()).time() < FALLBACK:
                    raise
                report = analyze([], now=clock(), complete=False,
                                 issues=["Обновление календарей занято; полный анализ не получен."])
            except Exception:
                if local(clock()).time() < FALLBACK:
                    return {"enabled": True, "activity": "retry_collection", "sent": False}
                report = analyze([], now=clock(), complete=False,
                                 issues=["Не удалось полностью обновить все источники; прежние данные не считаются актуальными."])
            now = local(clock())
            if now.date().isoformat() != key.removeprefix("daily-") or now.time() >= CUTOFF:
                return {"enabled": True, "activity": "outside_window"}
            if report["complete"] and not _fresh(report, now):
                if now.time() < FALLBACK:
                    return {"enabled": True, "activity": "retry_collection", "sent": False}
                report = analyze([], now=now, complete=False, issues=["Сбор занял слишком много времени; свежесть данных не подтверждена."])
            saved = journal.save(key, report)
        if local(clock()).time() < SEND:
            return _summary(journal, key)
        return _deliver(journal, key, clock=clock)
