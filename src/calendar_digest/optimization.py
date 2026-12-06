"""Read-only, deterministic seven-day analysis; no delivery or calendar writes."""

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta
from html import escape
import re
from zoneinfo import ZoneInfo

from .selection import DigestEvent
from .optimization_classification import classify, working_meeting
from .optimization_statistics import event_id, calculate, summary_lines

MOSCOW = ZoneInfo("Europe/Moscow")


@dataclass(frozen=True)
class Policy:
    work_start: time = time(9)
    work_end: time = time(19)
    minimum_minutes: int = 30
    break_minutes: int = 15

    def __post_init__(self):
        if (self.work_start.tzinfo or self.work_end.tzinfo or self.work_start >= self.work_end
                or type(self.minimum_minutes) is not int or self.minimum_minutes < 30
                or type(self.break_minutes) is not int or self.break_minutes < 15):
            raise ValueError("Некорректные параметры рабочих окон.")


def local(now):
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Требуется время с часовым поясом.")
    return now.astimezone(MOSCOW)


def plain(value, limit=180):
    return " ".join("".join(c if ord(c) >= 32 and ord(c) != 127 else " " for c in value).split())[:limit]


def instant(value):
    if "T" not in value:
        return datetime.combine(date.fromisoformat(value), time.min, MOSCOW)
    return local(datetime.fromisoformat(value))


def union(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def minutes(intervals):
    return int(sum((b - a).total_seconds() / 60 for a, b in union(intervals)))


def significant_date(event):
    # Only explicit birthday/holiday categories or dedicated calendars prove
    # non-occupancy. A title alone could describe an actual birthday meeting.
    labels = {str(c).casefold().strip() for c in event.analysis_categories}
    labels.add(event.calendar_name.casefold().strip())
    return event.all_day and bool(labels & {
        "birthday", "birthdays", "день рождения", "дни рождения",
        "holiday", "holidays", "праздники",
    })


def analyze(events, *, now, complete=True, issues=(), changes=(), significant_dates=(), policy=Policy(), scenario_actions=None):
    now = local(now)
    first = now.date() + timedelta(days=1)
    start = datetime.combine(first, time.min, MOSCOW)
    finish = start + timedelta(days=7)
    warnings = list(issues)
    sources_complete = complete
    uncertain_events = []
    active = []
    observed = {}
    dates = list(significant_dates)
    moves = list(changes)
    classified = []
    # Selectors may return moved-away rows and the same multi-day event on
    # several days. Only its actual interval contributes to occupancy.
    for event in events:
        if len(observed) >= 5000:
            raise ValueError("Слишком много событий для безопасного анализа.")
        identity = (event.source_id, event.calendar_id, event.uid, event.recurrence_id)
        prior = observed.get(identity)
        if prior is not None:
            if prior != event:
                complete = False
                sources_complete = False
                warnings.append("Противоречивые экземпляры события; рабочие окна не определены.")
            continue
        observed[identity] = event
        if event.original_start:
            moves.append(f"{plain(event.title)}: {event.original_start} → {event.start}")
        category = classify(event)
        if event.event_status == "CANCELLED" or (event.participation == "DECLINED" and category.kind != "control"):
            continue
        a, b = instant(event.start), instant(event.end)
        if not (a < finish and b > start) and not (start <= a < finish and b <= a):
            continue
        if significant_date(event):
            dates.append(f"{a:%d.%m}: {plain(event.title)}")
            continue
        if event.transparency == "TRANSPARENT":
            continue
        classified.append(dict(event_id=event_id(event), title=plain(event.title), date=a.date().isoformat(),
                               start=event.start, end=event.end, **asdict(category)))
        if category.kind in {"reminder", "information", "control"}:
            continue
        if category.kind == "unknown" or (category.kind == "control" and
                (category.responsibility == "unknown" or event.all_day or re.search(r"\b(?:срок|дедлайн)\b", event.title, re.I))):
            complete = False
            uncertain_events.append(event)
            warnings.append("Есть запись с неопределённым типом, исполнителем или интервалом исполнения; свободные окна не подтверждены.")
            continue
        if b <= a or event.timezone_assumed:
            complete = False
            uncertain_events.append(event)
            warnings.append("Есть событие с неизвестной длительностью или часовым поясом; рабочие окна не определены.")
            continue
        active.append((event, a, b))

    # Conservative copy coalescing: identical UID, instance, interval, title,
    # organizer. Different intervals remain visible, and suppress free claims.
    copies, versions = {}, {}
    for event, a, b in active:
        key = (event.uid, event.recurrence_id, event.organizer, plain(event.title))
        if key in versions and versions[key] != (a, b):
            complete = False
            sources_complete = False
            warnings.append("Копии одного события расходятся по времени; уточните актуальную версию.")
        versions[key] = (a, b)
        copy_key = (*key, a, b)
        if copy_key in copies:
            old = copies[copy_key][0]
            # Keep the least certain copy; never infer acceptance from another
            # account's response. Explicit high importance is retained separately.
            chosen = event if _confirmed(old) and not _confirmed(event) else old
            if working_meeting(event) != working_meeting(old):
                chosen = event if working_meeting(event) else old
                if not _confirmed(old) or not _confirmed(event):
                    chosen = replace(chosen, participation="UNKNOWN", event_status="TENTATIVE")
            importance = min((p for p in (old.priority, event.priority) if 1 <= p <= 9), default=0)
            copies[copy_key] = (replace(chosen, priority=importance), a, b)
        else:
            copies[copy_key] = (event, a, b)
    active = sorted(copies.values(), key=lambda row: (row[1], row[2], row[0].uid))
    candidates = []

    def recommend(kind, day, problem, action, benefit, confirm, priority=0, event_ids=()):
        if len(candidates) >= 20000:
            raise ValueError("Слишком много пересечений для безопасного анализа.")
        candidates.append(dict(kind=kind, date=day.isoformat(), problem=problem,
                               action=action, benefit=benefit, confirm=confirm,
                               explicit_priority=priority, event_ids=list(event_ids),
                               private=any(r["private"] for r in classified if r["event_id"] in event_ids)))

    for index, (event, a, b) in enumerate(active):
        for other, c, d in active[index + 1:]:
            if c >= b + timedelta(minutes=policy.break_minutes):
                break
            if max(a, c, start) < min(b, d, finish):
                recommend("conflict", max(a, c, start).date(),
                          f"Пересечение: {plain(event.title)} / {plain(other.title)} ({max(a, c):%d.%m %H:%M}).",
                          "Согласовать перенос одной из встреч после уточнения важности и участников.",
                          "Устранить одновременные обязательства.", "Какую встречу можно перенести; переносимость неизвестна.",
                          min((p for p in (event.priority, other.priority) if 1 <= p <= 9), default=0),
                          event_ids=(event_id(event), event_id(other)))
            elif (a < finish and start <= c < finish and b <= c and not event.all_day and not other.all_day
                  and classify(event).kind == classify(other).kind == "meeting"):
                recommend("break", c.date(), f"Между «{plain(event.title)}» и «{plain(other.title)}» менее {policy.break_minutes} минут.",
                          f"Согласовать перерыв не менее {policy.break_minutes} минут.",
                          "Оставить время на переключение и переход.", "Доступность участников и время на дорогу.",
                          event_ids=(event_id(event), event_id(other)))
        if not _confirmed(event) and classify(event).kind == "meeting":
            recommend("confirmation", max(a, start).date(), f"Не подтверждено участие: {plain(event.title)}.",
                      "Уточнить статус встречи; пока учитывать её как занятость.",
                      "Не планировать работу поверх предварительной встречи.", "Подтверждение организатора и ваш ответ.", event.priority,
                      event_ids=(event_id(event),))
        if classify(event).kind == "control":
            recommend("preparation", max(a, start).date(), f"Контрольный срок: {plain(event.title)}.",
                      "Уточнить готовность результата и требуемое время подготовки.",
                      "Проверить риск невыполнения срока.",
                      "Трудоёмкость и связь с блоками подготовки неизвестны; достаточность окна не оценена.", event.priority,
                      event_ids=(event_id(event),))
        elif 1 <= event.priority <= 4:
            recommend("important", max(a, start).date(), f"Явно задана высокая важность (PRIORITY={event.priority}): {plain(event.title)}.",
                      "Проверить готовность к обязательству до его начала.", "Снизить риск срыва важной встречи.",
                      "Объём подготовки и возможность переноса неизвестны.", event.priority, event_ids=(event_id(event),))

    days = []
    for offset in range(7):
        day = first + timedelta(days=offset)
        lo = datetime.combine(day, time.min, MOSCOW)
        hi = lo + timedelta(days=1)
        work_lo = datetime.combine(day, policy.work_start, MOSCOW)
        work_hi = datetime.combine(day, policy.work_end, MOSCOW)
        rows = [(e, a, b) for e, a, b in active if a < hi and b > lo]
        windows = []
        busy = [(max(a, work_lo), min(b, work_hi)) for _, a, b in rows if a < work_hi and b > work_lo]
        occupancy = minutes(busy) if day.weekday() < 5 else None
        available = []
        if day.weekday() < 5:
            blocked = union([(max(work_lo, a - timedelta(minutes=policy.break_minutes)),
                              min(work_hi, b + timedelta(minutes=policy.break_minutes)))
                             for _, a, b in active
                             if a - timedelta(minutes=policy.break_minutes) < work_hi
                             and b + timedelta(minutes=policy.break_minutes) > work_lo])
            cursor = work_lo
            for a, b in [*blocked, (work_hi, work_hi)]:
                if a > cursor:
                    available.append((cursor, a))
                cursor = max(cursor, b)
            if complete:
                windows = [{"start": a.isoformat(), "end": b.isoformat(), "minutes": int((b-a).total_seconds()/60)}
                           for a, b in available if (b-a).total_seconds() >= policy.minimum_minutes * 60]
            if occupancy >= int((work_hi - work_lo).total_seconds() / 60 * .7):
                recommend("density", day, f"Занято {occupancy} минут рабочего дня (без двойного счёта пересечений).",
                          "Проверить возможность разгрузить день после согласования приоритетов.",
                          "Снизить плотность встреч.", "Какие обязательства допускают перенос.",
                          event_ids=tuple(event_id(e) for e, _, _ in rows))
            elif complete and available and not windows:
                recommend("fragmented", day, "Промежутки раздроблены: нет непрерывного рабочего окна от 60 минут с учётом перерывов.",
                          "Обсудить объединение коротких промежутков в один блок.", "Создать время для сосредоточенной работы.",
                          "Возможность сдвига соседних встреч.", event_ids=tuple(event_id(e) for e, _, _ in rows))
        days.append(dict(date=day.isoformat(), meetings=sum(classify(e).kind == "meeting" for e, _, _ in rows), work_busy_minutes=occupancy,
                         confirmed_minutes=minutes([(max(a, lo), min(b, hi)) for e, a, b in rows if _confirmed(e)]),
                         provisional_minutes=minutes([(max(a, lo), min(b, hi)) for e, a, b in rows if not _confirmed(e)]),
                         windows=windows))
    rank = {"conflict": 0, "preparation": 1, "important": 1, "break": 2, "density": 3, "fragmented": 3, "confirmation": 4}
    candidates.sort(key=lambda r: (r["date"] != first.isoformat(), rank[r["kind"]],
                                    r["explicit_priority"] if 1 <= r["explicit_priority"] <= 9 else 10,
                                    r["date"], r["problem"]))
    if not complete:
        warnings.append("Анализ неполный. Свободное время не подтверждено; окна не предлагаются.")
    from .optimization_plan import build_plan
    stats = build_plan([e for e, _, _ in active] + uncertain_events, first=first, policy=policy,
                       sources_complete=sources_complete, actions=scenario_actions)
    from .optimization_positive import publication
    published = publication([e for e, _, _ in active] + uncertain_events, first=first, policy=policy,
                            sources_complete=sources_complete, actions=scenario_actions)
    for day, scenario_day in zip(days, stats["days"]):
        day["windows"] = scenario_day["before_windows"]
    from .secretary_reports import operational_items
    return dict(schema=6, generated_at=now.isoformat(), first_day=first.isoformat(), publication=published,
                end_exclusive=(first + timedelta(days=7)).isoformat(), timezone="Europe/Moscow",
                complete=complete, days=days, recommendations=candidates[:5],
                conflict_count=sum(r["kind"] == "conflict" for r in candidates),
                issues=list(dict.fromkeys(warnings)), changes=list(dict.fromkeys(moves)),
                significant_dates=sorted(set(dates)), events=[asdict(e) for e in observed.values()],
                classified=classified, statistics=stats,
                operations=operational_items(list(observed.values()), first, now=now),
                policy=dict(work_start=str(policy.work_start), work_end=str(policy.work_end),
                            minimum_minutes=policy.minimum_minutes, break_minutes=policy.break_minutes))


def _confirmed(event):
    return event.participation == "ACCEPTED" or (event.participation == "UNKNOWN" and event.event_status == "CONFIRMED")


def render(report, *, forward_url=None):
    if report.get("notice_kind") in {"trips", "weekly"}:
        from .secretary_reports import render_notice
        return render_notice(report, forward_url=forward_url)
    if report.get("schema",0)>=6:
        from .optimization_positive_presentation import render_plan
        return render_plan(report, forward_url=forward_url)
    if report.get("schema",0)>=5:
        from .optimization_concise import render_plan
        return render_plan(report, forward_url=forward_url)
    if report.get("schema")==4:
        from .optimization_presentation_v4 import render_plan
        return render_plan(report, forward_url=forward_url)
    if report.get("schema")==3:
        from .optimization_presentation_v3 import render_plan
        return render_plan(report, forward_url=forward_url)
    if report.get("schema", 1) >= 3:
        from .optimization_presentation import render_plan
        return render_plan(report, forward_url=forward_url)
    heading = f"Рекомендации на {report['first_day']} и следующие шесть дней"
    lines = [heading, "Время московское. Анализ: " + report["generated_at"],
             "Только рекомендации: календари не изменяются.", ""]
    lines.extend(report["issues"])
    lines += ["", "Главное — завтра"]
    if not report["recommendations"]:
        lines.append("По доступным данным существенных конфликтов не обнаружено." if report["complete"]
                     else "Для рекомендаций требуется полный анализ календарей.")
    for item in report["recommendations"]:
        lines.extend([f"{item['date']}: {item['problem']}", "Действие: " + item["action"],
                      "Польза: " + item["benefit"], "Подтвердить: " + item["confirm"], ""])
    lines.extend(scenario_lines(report))
    lines.extend(classification_lines(report))
    lines.append("Нагрузка на семь дней (минуты подтверждённой и предварительной занятости могут пересекаться)")
    for day in report["days"]:
        work = str(day["work_busy_minutes"]) if day["work_busy_minutes"] is not None else "выходной"
        lines.append(f"{day['date']}: событий {day['meetings']}; занято в рабочее время: {work}; "
                     f"подтверждено: {day['confirmed_minutes']}; предварительно/неизвестно: {day['provisional_minutes']}.")
        for window in day["windows"]:
            lines.append(f"  Рабочее окно по календарям: {instant(window['start']):%H:%M}–{instant(window['end']):%H:%M} ({window['minutes']} мин).")
    for label, key in (("Переносы и изменения", "changes"), ("Значимые даты", "significant_dates")):
        lines.extend(["", label, *(report[key] or ["Не обнаружены в доступной истории."])])
    lines.extend(["", "Важность учитывается только из явного PRIORITY. Срочность определяется датой; переносимость неизвестна.",
                  "Наличие окна не доказывает достаточность времени для задания с неизвестной трудоёмкостью."])
    body = "\n".join(lines)
    if forward_url:
        body += "\n\nОтправить по почте (адрес вводится после открытия): " + forward_url
    if "statistics" in report:
        body += "\n\n" + "\n".join(summary_lines(report["statistics"]))
    html = email_html(report, forward_url=forward_url)
    if not report["complete"]:
        push = "Анализ расписания неполный. Свободное время не подтверждено. Подробности — в письме."
    elif report["recommendations"]:
        push = "План на завтра и неделю:\n" + "\n".join(
            f"• {date.fromisoformat(r['date']):%d.%m}: {plain(r['problem'], 120)} {plain(r['action'], 120)}"
            for r in report["recommendations"][:3]) + "\nОбоснование — в письме."
    else:
        push = "По доступным данным существенных конфликтов не обнаружено. Обзор семи дней — в письме."
    concrete = report.get("statistics", {}).get("actions", [])
    if report["complete"] and concrete:
        verbs = {"move": "перенести", "shorten": "сократить", "replace": "заменить письменной работой", "cancel": "отменить"}
        push = "Конкретные варианты после согласования:\n" + "\n".join(
            f"• {instant(a['old_start']):%d.%m}: {plain(a['title'], 65)} — {verbs[a['kind']]}: " +
            (f"{instant(a['start']):%d.%m %H:%M}–{instant(a['end']):%d.%m %H:%M}" if "start" in a else "без замены")
            for a in concrete[:2])
    if "statistics" in report:
        statistics = "\n".join(summary_lines(report["statistics"], compact=True))
        # Reserve the statistical footer; truncate only recommendation text.
        limit = max(0, 1024-len(statistics)-2)
        if len(push) > limit:
            push = push[:max(0, limit-1)].rsplit(" ", 1)[0] + "…" if limit else ""
        push += "\n\n" + statistics
    return body, html, push[:1024]


def scenario_lines(report):
    lines = []
    for action in report.get("statistics", {}).get("actions", []):
        lines += ["", "Предлагаемый сценарий: " + plain(action["title"]),
                  "Было: " + action["old_start"] + " — " + action["old_end"],
                  "Предлагается: " + action.get("start", "отмена") + " — " + action.get("end", "без замены"),
                  action.get("reason", "Требует согласования; календари не изменяются.")]
    return lines


def classification_lines(report):
    labels = {"control": "Поручение", "reminder": "Напоминание", "information": "Информация", "unknown": "Требует уточнения"}
    lines = []
    for item in report.get("classified", []):
        if item["kind"] in labels:
            role = {"owner": "ваше исполнение", "other": "другой исполнитель; не занимает ваше время",
                    "unknown": "исполнитель не определён", "none": "без личной занятости"}[item["responsibility"]]
            lines.append(f"{labels[item['kind']]} · {item['date']} · {plain(item['title'])}: {role}. {item['reason']}")
            if item["executors"]:
                lines.append("Исполнители: " + ", ".join(item["executors"]))
    result = ["", "Поручения, напоминания и информация", *lines] if lines else []
    personal = [i for i in report.get("classified", []) if i["private"] and i["kind"] in {"meeting", "personal"}]
    if personal:
        result += ["", "Личные ограничения · только владельцу", *[
            f"{i['start']} — {i['end']}: {plain(i['title'])}. Не входит в статистику рабочих встреч." for i in personal]]
    return result


def email_html(report, *, forward_url=None):
    """Email-safe table layout; every calendar value is escaped as plain text."""
    def text(value):
        return escape(str(value))

    def date_label(value):
        return date.fromisoformat(value).strftime("%d.%m.%Y")

    purple = "#653b92"
    parts = ['<!doctype html><html lang="ru"><head><meta charset="utf-8">'
             '<meta name="viewport" content="width=device-width,initial-scale=1">'
             '<title>Рекомендации по графику</title></head>'
             '<body style="margin:0;background:#f3f0f7;color:#292333;font:16px/1.5 Arial,sans-serif">'
             '<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr><td align="center" style="padding:20px 10px">'
             '<table role="presentation" width="700" cellspacing="0" cellpadding="0" style="width:100%;max-width:700px;background:white">'
             '<tr><td style="padding:28px;border-top:6px solid ' + purple + '">'
             '<p style="margin:0;color:' + purple + ';font-size:13px">🟣 РЕКОМЕНДАЦИИ ПО ГРАФИКУ</p>'
             '<h1 style="font-size:26px;margin:12px 0">Завтра, ' + date_label(report["first_day"]) + '</h1>'
             '<p style="color:#62596c">Обзор до ' + date_label((date.fromisoformat(report["end_exclusive"]) - timedelta(days=1)).isoformat())
             + ' включительно · московское время<br>Анализ: ' + local(datetime.fromisoformat(report["generated_at"])).strftime("%d.%m.%Y %H:%M")
             + '</p><p>Только рекомендации. Календари не изменяются.</p>']
    if report["issues"]:
        parts.append('<div style="padding:14px;background:#fff2dc">' + '<br>'.join(text(i) for i in report["issues"]) + '</div>')
    parts.append('<h2 style="font-size:21px">Что требует внимания</h2>')
    if not report["recommendations"]:
        parts.append('<p>' + ("По доступным данным существенных конфликтов не обнаружено." if report["complete"]
                              else "Для рекомендаций требуется полный анализ календарей.") + '</p>')
    for number, item in enumerate(report["recommendations"], 1):
        parts.append('<div style="margin:16px 0;padding:16px;border-left:4px solid ' + purple + ';background:#f7f4fb">'
                     '<strong>' + str(number) + '. ' + date_label(item["date"]) + ' · ' + text(item["problem"]) + '</strong>')
        for label, key in (("Предлагаю", "action"), ("Польза", "benefit"), ("Нужно подтвердить", "confirm")):
            parts.append('<p style="margin:8px 0"><b>' + label + ':</b> ' + text(item[key]) + '</p>')
        parts.append('</div>')
    parts.append('<h2 style="font-size:21px">Нагрузка и рабочие окна на семь дней</h2>'
                 '<table width="100%" cellpadding="8" cellspacing="0" style="border-collapse:collapse;font-size:14px">'
                 '<thead><tr style="background:#ede5f5;text-align:left"><th scope="col">Дата</th>'
                 '<th scope="col">Нагрузка</th><th scope="col">Рабочие окна</th></tr></thead><tbody>')
    for day in report["days"]:
        weekday = date.fromisoformat(day["date"]).weekday()
        label = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")[weekday]
        load = f"{day['meetings']} событий<br>"
        load += (f"{day['work_busy_minutes']} мин в рабочие часы" if day["work_busy_minutes"] is not None else "Выходной")
        load += f"<br>Подтверждено: {day['confirmed_minutes']} мин<br>Предварительно / неизвестно: {day['provisional_minutes']} мин"
        windows = '<br>'.join(f"{instant(w['start']):%H:%M}–{instant(w['end']):%H:%M} · {w['minutes']} мин" for w in day["windows"])
        if not windows:
            windows = "Не подтверждены" if not report["complete"] else "Не планируются" if weekday >= 5 else "Нет окон от 60 минут"
        parts.append('<tr><th scope="row" style="text-align:left;vertical-align:top;border-bottom:1px solid #e6deed">'
                     + date.fromisoformat(day["date"]).strftime("%d.%m") + '<br>' + label + '</th>'
                     '<td style="vertical-align:top;border-bottom:1px solid #e6deed">' + load + '</td>'
                     '<td style="vertical-align:top;border-bottom:1px solid #e6deed">' + windows + '</td></tr>')
    parts.append('</tbody></table><p style="font-size:13px;color:#62596c">Окна — по календарям, пн–пт 09:00–19:00, '
                 'от 60 минут с перерывами по 15 минут. Подтверждённая и предварительная занятость могут пересекаться.</p>')
    for heading, key in (("Переносы и изменения", "changes"), ("Значимые даты", "significant_dates")):
        parts.append('<h2 style="font-size:21px">' + heading + '</h2><p>' + '<br>'.join(text(v) for v in
                     (report[key] or ["Не обнаружены в доступной истории."])) + '</p>')
    parts.append('<p style="font-size:13px;color:#62596c">Важность — только из явно заданного PRIORITY. '
                 'Срочность определяется датой, переносимость неизвестна. При неизвестной трудоёмкости '
                 'наличие окна не означает, что его достаточно для задания.</p>')
    if forward_url:
        parts.append('<p style="margin:26px 0 12px"><a href="' + escape(forward_url, quote=True)
                     + '" style="display:inline-block;background:' + purple + ';color:white;text-decoration:none;'
                     'padding:14px 18px;border-radius:8px">Отправить по почте</a></p>'
                     '<p style="font-size:13px;color:#62596c">Откроется просмотр отчёта перед отправкой с вашего адреса Яндекса.</p>')
    extra = scenario_lines(report) + classification_lines(report)
    if extra:
        parts.append('<p>' + '<br>'.join(text(v) for v in extra) + '</p>')
    if "statistics" in report:
        stats = report["statistics"]
        parts.append('<h2 style="font-size:21px">Статистика потенциального высвобождения</h2><p>' +
                     '<br>'.join(text(v) for v in summary_lines(stats)) + '</p>')
        if stats["complete"]:
            parts.append('<table width="100%" cellpadding="8" style="border-collapse:collapse;font-size:14px">'
                         '<tr style="background:#ede5f5"><th>Дата</th><th>От встреч</th><th>Чисто</th><th>Окна после изменений</th></tr>')
            for delta, day in zip(stats["days"], stats["after"]["days"]):
                windows = '<br>'.join(text(w["start"][11:16]+'–'+w["end"][11:16]) for w in day["windows"])
                parts.append('<tr><td>'+text(delta["date"])+f'</td><td>{delta["meeting_minutes"]:+d} мин</td>'
                             f'<td>{delta["net_minutes"]:+d} мин</td><td>'+(windows or 'Не предлагаются')+'</td></tr>')
            parts.append('</table><p>Прогноз при принятии рекомендаций, не фактическая экономия.</p>')
    parts.append('</td></tr></table></td></tr></table></body></html>')
    return ''.join(parts)
