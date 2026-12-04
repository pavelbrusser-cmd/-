"""Calendar diagnostics, previews and explicit email delivery commands."""

import argparse
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
import json
import logging
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from .icloud import Credentials, discover_calendars, probe_calendars
from .mailru import (
    MailRuCredentials,
    discover_calendars as discover_mailru,
    probe_calendars as probe_mailru,
)
from .readonly_caldav import CalendarConnectionError
from .local_state import StateError
from .preview import PreviewError, PreviewStage, create_preview, render_saved_preview
from .selection import SelectionError
from .action_links import issue_email
from .action_store import StoreError
from .calendar_operation_lock import CalendarBusy, CalendarLockError
from .contact_birthdays_source import collect_contact_birthdays
from .delivery import DeliveryError, delivery_status, prepare_delivery, submit_delivery
from .smtp_delivery import MailSettings, SMTPDeliveryError, probe_smtp
from .runtime import RuntimeConfigurationError, schedule_enabled
from .reminder_preview import ReminderPreviewError, ReminderPreviewStage, create_reminder_preview
from .push_transport import PushError, PushoverSettings, probe_pushover
from .push_delivery import PushDeliveryError, push_status, send_push_test
from .push_automation import PushCycleError, automatic_push_status, prepare_push, run_push_cycle
from .push_queue import QueueError
from .control_email_preview import (
    ControlEmailPreviewError, ControlEmailPreviewStage, create_control_email_preview,
)
from .control_email_rules import ControlEmailError
from .control_email_queue import ControlEmailQueueError
from .control_email_automation import ControlEmailCycleError
from .optimization_store import OptimizationError


def _preview_progress(stage: PreviewStage) -> None:
    if isinstance(stage, PreviewStage):
        print(stage.value, file=sys.stderr, flush=True)


def _reminder_progress(stage: ReminderPreviewStage) -> None:
    if isinstance(stage, ReminderPreviewStage):
        print(stage.value, file=sys.stderr, flush=True)


def _control_email_progress(stage: ControlEmailPreviewStage) -> None:
    if isinstance(stage, ControlEmailPreviewStage):
        print(stage.value, file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Подключение календарей для дайджеста")
    commands = parser.add_subparsers(dest="command", required=True)
    optimization_commands = []
    for name, help_text in (
        ("preview-optimization", "Подготовить вечерние рекомендации без отправки"),
        ("send-optimization-test", "Отправить просмотренный отчёт по двум каналам один раз"),
        ("optimization-status", "Показать состояние вечерних рекомендаций"),
        ("optimization-cycle", "Внутренняя команда включённого вечернего расписания"),
    ):
        command = commands.add_parser(name, help=help_text)
        optimization_commands.append(command)
        if name == "preview-optimization":
            command.add_argument("--kind", choices=("daily","trips","weekly"), default="daily")
        if name == "send-optimization-test":
            command.add_argument("--report-id", required=True)
            command.add_argument("--acknowledge-preview", action="store_true", required=True)
    commands.add_parser("probe-smtp", help="Проверить вход на почтовый сервер без отправки письма")
    commands.add_parser("probe-push", help="Проверить настройки Pushover без отправки уведомления")
    commands.add_parser("probe-birthdays", help="Проверить чтение дней рождения iCloud Contacts без вывода имён")
    commands.add_parser("probe-google", help="Проверить чтение Google Календаря без вывода событий и отправки")
    reminder_preview = commands.add_parser("preview-reminders", help="Показать расписание уведомлений без отправки")
    reminder_preview.add_argument("--date", type=date.fromisoformat, metavar="YYYY-MM-DD",
                                  help="Первый день уведомлений по Москве (по умолчанию сегодня)")
    reminder_preview.add_argument("--days", type=int, default=7, help="Длина периода уведомлений: 1–31 день")
    reminder_preview.add_argument("--control-source", choices=("mailru_1", "mailru_2", "mailru_3"),
                                  default="mailru_2", help="Аккаунт контрольных событий (по умолчанию mailru_2)")
    push_test = commands.add_parser("send-push-test", help="Отправить одно проверочное уведомление на настроенный iPhone")
    push_receipts = commands.add_parser("push-status", help="Показать проверочную доставку и состояние автоматических уведомлений")
    push_prepare = commands.add_parser("prepare-push", help="Обновить календари и очередь уведомлений без отправки")
    push_cycle = commands.add_parser("push-cycle", help="Выполнить один цикл включённого расписания push")
    control_preview = commands.add_parser("preview-control-email", help="Показать будущие письма исполнителям без отправки")
    control_preview.add_argument("--date", "--start-date", dest="date", type=date.fromisoformat,
                                 metavar="YYYY-MM-DD", help="Первый день по Москве (по умолчанию сегодня)")
    control_preview.add_argument("--days", type=int, default=7, help="Период предпросмотра: 1–31 день")
    control_prepare = commands.add_parser("prepare-control-email", help="Подготовить очередь писем исполнителям без отправки и включения")
    control_status = commands.add_parser("control-email-status", help="Показать счётчики очереди и состояние расписания писем исполнителям")
    control_cycle = commands.add_parser("control-email-cycle", help="Внутренняя команда: выполнить цикл включённого расписания писем исполнителям")
    commands.add_parser("discover-icloud", help="Показать доступные календари iCloud")
    mailru = commands.add_parser("discover-mailru", help="Показать доступные календари Mail.ru")
    mailru.add_argument("--account", type=int, choices=(1, 2, 3), default=1,
                        help="Номер учётной записи Mail.ru (по умолчанию 1)")
    probe = commands.add_parser("probe-icloud", help="Проверить чтение событий без вывода их содержимого")
    probe.add_argument("--days", type=int, default=30, help="Число дней начиная с завтра (1–31)")
    probe_mail = commands.add_parser("probe-mailru", help="Проверить чтение событий Mail.ru")
    probe_mail.add_argument("--account", type=int, choices=(1, 2, 3), default=1,
                           help="Номер учётной записи Mail.ru (по умолчанию 1)")
    probe_mail.add_argument("--days", type=int, default=30, help="Число дней начиная с завтра (1–31)")
    preview = commands.add_parser("preview", help="Собрать локальный образец дайджеста без отправки письма")
    preview.add_argument("--date", type=date.fromisoformat, metavar="YYYY-MM-DD",
                         help="Дата по Москве (по умолчанию завтра)")
    render = commands.add_parser("render-preview", help="Оформить сохранённый образец без чтения календарей")
    render.add_argument("--date", type=date.fromisoformat, metavar="YYYY-MM-DD", required=True)
    actions = commands.add_parser("issue-actions", help="Создать письмо со ссылками на размещённый сервис действий")
    actions.add_argument("--date", type=date.fromisoformat, metavar="YYYY-MM-DD", required=True)
    prepare = commands.add_parser("prepare-delivery", help="Подготовить полное письмо для доставки без отправки")
    submit = commands.add_parser("send-ready", help="Отправить ранее подготовленное письмо один раз")
    test = commands.add_parser("send-test", help="Собрать и отправить проверочное письмо получателю из настроек")
    status = commands.add_parser("delivery-status", help="Показать результаты доставки без содержимого писем")
    for command in (prepare, submit, test, status):
        command.add_argument("--date", type=date.fromisoformat, metavar="YYYY-MM-DD",
                             required=command in (prepare, submit))
    for command in (prepare, submit):
        command.add_argument("--kind", choices=("daily", "test"), default="daily")
    for command in (preview, render, actions, prepare, submit, test, status,
                    reminder_preview, push_test, push_receipts, push_prepare, push_cycle,
                    control_preview, control_prepare, control_status, control_cycle, *optimization_commands):
        command.add_argument("--directory", type=Path,
                             default=Path(os.environ.get("DIGEST_STATE_DIR", ".local")),
                             help="Приватная папка данных (по умолчанию DIGEST_STATE_DIR или .local)")
    args = parser.parse_args(argv)
    if args.command in {"probe-icloud", "probe-mailru", "preview-reminders", "preview-control-email"} and not 1 <= args.days <= 31:
        parser.error("--days должно быть в диапазоне от 1 до 31")

    # Library diagnostics can contain private DAV URLs or server response bodies.
    for name in ("caldav", "niquests", "urllib3", "urllib3_future"):
        logging.getLogger(name).addHandler(logging.NullHandler())
        logging.getLogger(name).propagate = False

    try:
        if args.command in {"preview-optimization", "send-optimization-test", "optimization-status", "optimization-cycle"}:
            from . import optimization_automation as optimization
            if args.command == "preview-optimization":
                result = optimization.preview(args.directory) if args.kind=="daily" else optimization.preview(args.directory,kind=args.kind)
            elif args.command == "send-optimization-test":
                result = optimization.send_test(args.directory, report_id=args.report_id,
                                                acknowledge_preview=args.acknowledge_preview)
            elif args.command == "optimization-status":
                result = optimization.status(args.directory)
            else:
                result = optimization.cycle(args.directory)
        elif args.command == "probe-smtp":
            result = probe_smtp(MailSettings.from_environment())
        elif args.command == "probe-push":
            result = probe_pushover(PushoverSettings.from_environment())
        elif args.command == "probe-birthdays":
            birthdays = collect_contact_birthdays()
            result = {"icloud_contacts": "ok", "addressbooks": birthdays.addressbooks,
                      "birthdays": len(birthdays.contacts), "sent": False}
        elif args.command == "probe-google":
            from .google_auth import google_enabled
            from .google_calendar import collect_google

            google = collect_google()
            result = {"google": "ok", "account_verified": True,
                      "enabled": google_enabled(), "calendars": google.calendar_count,
                      "resources": len(google.resources), "sent": False}
        elif args.command == "preview-reminders":
            start = args.date or datetime.now(ZoneInfo("Europe/Moscow")).date()
            result = create_reminder_preview(start, args.directory, days=args.days,
                                             control_source=args.control_source, progress=_reminder_progress)
        elif args.command == "preview-control-email":
            start = args.date or datetime.now(ZoneInfo("Europe/Moscow")).date()
            result = create_control_email_preview(start, args.directory, days=args.days,
                                                  progress=_control_email_progress)
        elif args.command in {"prepare-control-email", "control-email-status", "control-email-cycle"}:
            from .control_email_automation import (
                automatic_control_email_status, prepare_control_email, run_control_email_cycle,
            )

            if args.command == "prepare-control-email":
                print("Готовим очередь писем исполнителям. Отправка и включение расписания не выполняются.",
                      file=sys.stderr, flush=True)
                result = prepare_control_email(args.directory)
            elif args.command == "control-email-status":
                result = automatic_control_email_status(args.directory)
            else:
                result = run_control_email_cycle(args.directory)
        elif args.command == "send-push-test":
            result = send_push_test(args.directory)
        elif args.command == "push-status":
            result = push_status(args.directory)
            result["automatic"] = automatic_push_status(args.directory)
        elif args.command == "prepare-push":
            print("Обновляем календари и готовим очередь. Уведомления не отправляются.", file=sys.stderr, flush=True)
            result = prepare_push(args.directory)
        elif args.command == "push-cycle":
            result = run_push_cycle(args.directory)
        elif args.command == "delivery-status":
            from .scheduler import scheduler_status

            try:
                result = delivery_status(args.directory, day=args.date)
            except DeliveryError as error:
                if not error.retryable:
                    raise
                result = {"deliveries": [], "busy": True}
            result["schedule"] = {
                "enabled": schedule_enabled(), **scheduler_status(args.directory),
            }
        elif args.command == "prepare-delivery":
            result = prepare_delivery(args.date, args.directory, kind=args.kind)
        elif args.command == "send-ready":
            result = submit_delivery(args.date, args.directory, kind=args.kind)
        elif args.command == "send-test":
            day = args.date or (datetime.now(ZoneInfo("Europe/Moscow")).date() + timedelta(days=1))
            print("Готовим проверочное письмо из актуальных календарей.", file=sys.stderr, flush=True)
            result = prepare_delivery(day, args.directory, kind="test")
            if result["state"] == "ready":
                print("Передаём проверочное письмо почтовому серверу.", file=sys.stderr, flush=True)
                result = submit_delivery(day, args.directory, kind="test")
        elif args.command == "issue-actions":
            result = issue_email(args.date, args.directory)
        elif args.command == "render-preview":
            result = render_saved_preview(args.date, args.directory)
        elif args.command == "preview":
            day = args.date or (datetime.now(ZoneInfo("Europe/Moscow")).date() + timedelta(days=1))
            result = create_preview(day, args.directory, progress=_preview_progress)
        elif args.command == "discover-mailru":
            credentials = MailRuCredentials.from_environment(args.account)
            calendars = discover_mailru(credentials)
            result = {"source": f"mailru_{args.account}", "calendars": [asdict(c) for c in calendars]}
        elif args.command == "discover-icloud":
            calendars = discover_calendars(Credentials.from_environment())
            result = {"source": "icloud", "calendars": [asdict(c) for c in calendars]}
        else:
            zone = ZoneInfo("Europe/Moscow")
            tomorrow = datetime.now(zone).date() + timedelta(days=1)
            start = datetime.combine(tomorrow, time.min, tzinfo=zone)
            end = start + timedelta(days=args.days)
            if args.command == "probe-mailru":
                credentials = MailRuCredentials.from_environment(args.account)
                calendars = probe_mailru(credentials, start=start, end=end)
                source = f"mailru_{args.account}"
            else:
                calendars = probe_calendars(Credentials.from_environment(), start=start, end=end)
                source = "icloud"
            result = {
                "source": source, "window_start": start.isoformat(),
                "window_end_exclusive": end.isoformat(),
                "calendars": [asdict(c) for c in calendars],
            }
    except CalendarBusy as exc:
        print(str(exc), file=sys.stderr)
        return 75
    except (CalendarConnectionError, SelectionError, StateError, PreviewError, StoreError,
            CalendarLockError, DeliveryError, SMTPDeliveryError, RuntimeConfigurationError,
            ReminderPreviewError, PushError, PushDeliveryError, PushCycleError, QueueError,
            ControlEmailPreviewError, ControlEmailError, ControlEmailQueueError, ControlEmailCycleError,
            OptimizationError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        # Do not expose raw exceptions containing request/response details.
        print("Не удалось выполнить команду; требуется диагностика адаптера.", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command in {"prepare-delivery", "send-ready", "send-test"}:
        return 0 if result.get("state") in {"ready", "accepted"} else 1
    if args.command == "send-push-test":
        return 0 if result.get("state") == "accepted" else 1
    if args.command == "send-optimization-test":
        receipts = result.get("deliveries", {})
        return 0 if all(receipts.get(channel, {}).get("state") == "accepted"
                        for channel in ("email", "push")) else 1
    if args.command in {"push-cycle", "control-email-cycle"}:
        return 1 if result.get("failed") or result.get("uncertain") else 0
    return 0
