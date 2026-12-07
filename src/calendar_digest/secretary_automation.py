"""Approved Friday mail+copy+push; morning notices go to the owner first.

Each SMTP envelope has its own durable receipt. Both copies contain the same
To/Cc MIME message; a rejected/ambiguous copy cannot replay an accepted one.
Only Friday dispatch is automatic to secretaries. Other dispatches require the
existing owner-authenticated POST, never opening a link or a scheduler tick.
"""

from .email_encoding import serialize_message

from dataclasses import replace
from datetime import datetime, time, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime
import hashlib

from .optimization import local, MOSCOW, analyze
from .optimization_store import OptimizationError, store
from .optimization_working_copy import render_working
from .push_transport import PushoverSettings, PushError, PushUncertain, send_notification
from .push_style import notification_title
from .smtp_delivery import MailSettings, SMTPDeliveryError, SMTPDeliveryUncertain, submit_message

TO="pabs@gazprombank.ru"
CC="brusser@mail.ru"
SENDER="telegrampb@yandex.ru"


def notice_window(now):
    now=local(now)
    for kind,hour in (("trips",9),("weekly",15)):
        if kind=="weekly" and now.weekday()!=4: continue
        send=datetime.combine(now.date(),time(hour),MOSCOW)
        start, fallback, cutoff=send-timedelta(minutes=20),send+timedelta(minutes=20),send+timedelta(minutes=30)
        if start<=now<cutoff: return kind,start,send,fallback,cutoff
    return None


def delivery_allowed(report,key,now):
    now=local(now)
    kind=report.get("notice_kind","daily")
    if key != kind+"-"+now.date().isoformat(): return False
    if kind=="daily": return time(19)<=now.time()<time(19,30)
    w=notice_window(now)
    return bool(w and w[0]==kind and w[2]<=now<w[4])


def notice_cycle(directory, *, clock, window):
    from . import optimization_automation as app
    from .calendar_operation_lock import CalendarBusy
    kind,start,send,fallback,cutoff=window
    key=kind+"-"+start.date().isoformat()
    with store(directory) as journal:
        saved=journal.get(key)
        if saved and saved["frozen"]:
            return app._deliver(journal,key,clock=clock)
        if saved is None or not app._fresh(saved["report"],local(clock())):
            try:
                if local(clock())>=fallback: raise OptimizationError("Свежий список не подготовлен.")
                report=app._collect(directory,journal,clock=clock,include_today=True) if kind=="weekly" else app._collect(directory,journal,clock=clock)
                if not app._fresh(report,local(clock())): raise OptimizationError("Список утратил свежесть.")
            except CalendarBusy:
                if local(clock())<fallback: raise
                report=analyze([],now=clock(),complete=False)
            except Exception:
                if local(clock())<fallback: return dict(enabled=True,activity="retry_collection",sent=False)
                report=analyze([],now=clock(),complete=False)
            if not start<=local(clock())<cutoff: return dict(activity="outside_window",sent=False)
            report["notice_kind"]=kind
            saved=journal.save(key,report)
        if local(clock())<send: return app._summary(journal,key)
        # A complete empty trip list needs no additional morning message.
        # A failed collection must instead produce a visible limitation notice.
        if kind=="trips" and saved["report"]["statistics"]["sources_complete"] and not saved["report"].get("operations",{}).get("trips"):
            journal.freeze(key)
            for channel in ("email","push"): journal.transition(key,channel,"skipped")
            return app._summary(journal,key)
        return app._deliver(journal,key,clock=clock)


def channels(prefix=None):
    return (prefix,prefix+":cc",prefix+":push") if prefix else ("email","email_cc","push")


def shared_state(journal,key,prefix=None):
    receipts=journal.receipts(key)
    states=[receipts.get(c,{}).get("state","pending") for c in channels(prefix)]
    if all(s=="accepted" for s in states): return "accepted"
    return next((s for s in ("uncertain","failed","retry","pending","sending","submitting") if s in states),"pending")


def deliver_shared(journal,key,*,clock,gate,prefix=None):
    if not gate(): raise OptimizationError("Отправка вне согласованного окна или подтверждения.")
    for channel in channels(prefix): journal.prepare_forward(key,channel)
    journal.recover(key)
    saved=journal.get(key);report=saved["report"]
    body,html=render_working(report)
    for channel in channels(prefix):
        if not gate(): break
        receipt=journal.receipts(key)[channel]
        if receipt["state"] not in {"pending","retry"}: continue
        if receipt["retry_at"] and local(clock())<local(datetime.fromisoformat(receipt["retry_at"])): continue
        journal.transition(key,channel,"sending",attempt=True)
        def checkpoint():
            if not gate(): raise OptimizationError("Подтверждение или окно отправки истекло.")
            journal.transition(key,channel,"submitting")
        try:
            if channel==channels(prefix)[2]:
                if report.get("notice_kind"):
                    from .secretary_reports import render_notice
                    push=render_notice(report)[2]
                else:
                    from .optimization_concise import render_plan
                    if report.get("schema",0)>=6:
                        from .optimization_positive_presentation import render_plan
                    elif report.get("schema",0)<5:
                        from .optimization_presentation_v4 import render_plan
                    push=render_plan(report,external=True)[2]
                send_notification(PushoverSettings.from_environment(),
                    title=notification_title("optimization","Сводка секретарям"),message=push,
                    before_send=checkpoint)
            else:
                account=replace(MailSettings.from_environment(),recipient=TO if channel==channels(prefix)[0] else CC)
                if account.username.casefold()!=SENDER or account.host.casefold() not in {"smtp.yandex.ru","smtp.yandex.com"}:
                    raise SMTPDeliveryError("Для сводки требуется согласованный SMTP Яндекса.",retryable=False)
                message=EmailMessage(policy=SMTP)
                message["From"]=Address(display_name=account.sender_name,addr_spec=account.username)
                message["To"]=Address(addr_spec=TO);message["Cc"]=Address(addr_spec=CC)
                title="Пятничные напоминания" if report.get("notice_kind")=="weekly" else "Выезды — подготовка" if report.get("notice_kind")=="trips" else "Рекомендации по графику"
                message["Subject"]=title+" · с "+report["first_day"]
                message["Date"]=format_datetime(datetime.fromisoformat(report["generated_at"]))
                identity=hashlib.sha256((key+":"+(prefix or "weekly")).encode()).hexdigest()
                message["Message-ID"]=f"<secretary-{identity}@yandex.ru>"
                message["X-Schedule-Report"]=saved["digest"]
                message.set_content(body,charset="utf-8");message.add_alternative(html,subtype="html",charset="utf-8")
                from .optimization_concise import attach_details
                attach_details(message, report, external=True)
                message.set_boundary("secretary-"+identity)
                for n, part in enumerate(list(message.walk())[1:], start=1):
                    if part.is_multipart(): part.set_boundary("secretary-"+identity+"-"+str(n))
                submit_message(account,serialize_message(message),before_data=checkpoint)
        except (SMTPDeliveryUncertain,PushUncertain):
            journal.transition(key,channel,"uncertain")
        except (SMTPDeliveryError,PushError) as error:
            journal.transition(key,channel,"retry" if error.retryable else "failed",
                retry_at=(local(clock())+timedelta(minutes=5)).isoformat() if error.retryable else None)
        except Exception:
            uncertain=journal.receipts(key)[channel]["state"]=="submitting"
            journal.transition(key,channel,"uncertain" if uncertain else "retry",
                retry_at=None if uncertain else (local(clock())+timedelta(minutes=5)).isoformat())
        else:
            if journal.receipts(key)[channel]["state"]!="submitting": raise OptimizationError("Нет подтверждения границы отправки.")
            journal.transition(key,channel,"accepted")
    return dict(report_id=key,prepared=True,frozen=True,digest=saved["digest"],
                deliveries={c:r for c,r in journal.receipts(key).items() if c in channels(prefix)})
