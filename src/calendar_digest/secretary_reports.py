"""Read-only operational lists; public work sources only, no inferred bookings."""

from datetime import datetime, timedelta
from html import escape
import re

from .optimization_classification import classify, responsibility, _ROLE
from .optimization_statistics import event_id

WORK_ACCOUNTS = {"mailru_1": "infrastructure.gpb@mail.ru", "mailru_2": "gpb.control@mail.ru",
                 "mailru_3": "gpb.infrastructure.2.0@mail.ru"}


def marked(title, word):
    return bool(re.search(r"(?<![^\W_])" + re.escape(word) + r"(?![^\W_])", title, re.I))


def operational_items(events, first, *, now):
    from .optimization import instant, plain
    last = first + timedelta(days=7)
    result = dict(save=[], trips=[], reminders=[], urgent=[])
    seen = set()
    for e in sorted(events, key=lambda e: (e.start, e.title)):
        if (WORK_ACCOUNTS.get(e.source_id) != e.account_email.casefold() or
                e.event_status == "CANCELLED" or e.participation == "DECLINED"):
            continue
        a = instant(e.start)
        c = classify(e)
        executors=c.executors
        if c.kind=="reminder" and _ROLE.search(e.description):
            role,people,_=responsibility(e)
            if role in {"owner","other"}: executors=people
        # Coalesce the same occurrence without confusing different repetitions.
        identity = (e.uid, e.recurrence_id, e.start, e.title)
        if identity in seen:
            continue
        seen.add(identity)
        item = dict(event_id=event_id(e), title=plain(e.title), start=e.start, end=e.end,
                    all_day=e.all_day, location=plain(e.location or "") or "уточнить адрес",
                    organizer=plain(e.organizer.removeprefix("mailto:")) or "уточнить организатора",
                    status=e.event_status, participation=e.participation,
                    executors=list(executors),
                    timezone_assumed=e.timezone_assumed)
        reminder = c.kind=="reminder" or marked(e.title, "Напоминание")
        if a.date()==now.date() and (e.all_day or a>=now) and reminder:
            result["urgent"].append(item)
        if not first <= a.date() < last:
            continue
        if marked(e.title, "Save") and c.kind not in {"control", "reminder", "information", "personal"}:
            result["save"].append(item)
        if marked(e.title, "Выезд") and a.date()==first:
            result["trips"].append(item)
        if reminder:
            result["reminders"].append(item)
    return result


def item_line(item):
    from .optimization_presentation import interval, when
    period = item["start"][:10]+" · весь день" if item["all_day"] else interval(item["start"],item["end"])
    if item.get("timezone_assumed"):
        period += " · часовой пояс требует проверки"
    return period+" · "+item["title"]


def operational_lines(report, kind):
    items = report.get("operations", {}).get(kind, [])
    headings={"save":"Save — проверить подтверждение", "trips":"Выезды завтра",
              "reminders":"Напоминания на следующие семь дней", "urgent":"Проверить сегодня"}
    lines=[headings[kind]]
    if not items:
        lines.append("Записей нет." if report["statistics"]["sources_complete"] else "Полнота источников не подтверждена; список может быть неполным.")
    for item in items:
        lines.append(item_line(item))
        if kind=="save":
            answers={"ACCEPTED":"принято", "DECLINED":"отклонено", "TENTATIVE":"предварительно", "NEEDS-ACTION":"ожидается ответ", "UNKNOWN":"неизвестно"}
            lines += ["Организатор: "+item["organizer"]+"; ответ: "+answers.get(item["participation"],"неизвестно")+".",
                      "Уточнить проведение, участие, место/формат. Пометка Save сохраняется; принятие приглашения не подтверждает организационную готовность."]
        elif kind=="trips":
            lines += ["Адрес: "+item["location"]+".",
                      "Проверить бронь ресторана/переговорной, пропуск, адрес и контакт, транспорт и время дороги. Выполнение проверок не подтверждено."]
        else:
            lines.append("Проверить актуальность и необходимые действия. Ответственный: "+(", ".join(item["executors"]) or "не указан достоверно")+".")
    return lines


def render_notice(report, *, forward_url=None):
    from .report_email_layout import render_email
    kind=report["notice_kind"]
    title="Выезды завтра — подготовка" if kind=="trips" else "Пятничные напоминания для проверки"
    intro=[]
    if not report["statistics"]["sources_complete"]:
        intro.append("Источники прочитаны не полностью; отсутствие записей не подтверждено.")
    groups=("trips",) if kind=="trips" else ("urgent","reminders")
    sections=[]
    number=0
    for group in groups:
        blocks=[]
        for item in report.get('operations',{}).get(group,[]):
            number+=1
            # Use the existing factual fields; never infer deadlines, readiness
            # or an executor merely from the owner's calendar participation.
            if group=='trips':
                rows=['Адрес: '+item['location']+'.',
                      'Действие: проверить бронь ресторана/переговорной, пропуск, адрес и контакт, транспорт и время дороги.',
                      'Выполнение проверок не подтверждено.']
            else:
                rows=['Действие: проверить актуальность и необходимые действия.',
                      'Ответственный: '+(', '.join(item['executors']) or 'не указан достоверно')+'.']
            blocks.append((str(number)+'. '+item_line(item),rows))
        heading={'urgent':'Проверить сегодня','reminders':'На следующие 7 дней','trips':'Выезды завтра'}[group]
        sections.append((heading,blocks))
    items=[i for group in groups for i in report.get("operations",{}).get(group,[])]
    if not items and report['statistics']['sources_complete']:
        intro.append('Записей для проверки нет.')
    first=datetime.fromisoformat(report['first_day']).date()
    subtitle=(first.strftime('%d.%m') if kind=='trips' else first.strftime('%d.%m')+'–'+(first+timedelta(days=6)).strftime('%d.%m'))+' · МСК'
    body,html=render_email('Выезды завтра — подготовка' if kind=='trips' else 'Пятничная проверка',
        subtitle, summary=('К проверке: '+str(len(items))+(' · найденные записи' if not report['statistics']['sources_complete'] else '')) if items else None,
        intro=intro, sections=sections,
        footer=['Рабочие календарные записи. Календари не изменяются; брони и пропуска автоматически не проверяются.'],
        forward_url=forward_url)
    footer=("Проверить бронь, пропуск, адрес и транспорт." if kind=="trips" else "Полный список — в почтовой версии; проверьте актуальность и необходимые действия.")
    if not report["statistics"]["sources_complete"]: footer+=" Источники неполны."
    prefix=title+f" · записей: {len(items)}\n"+"\n".join(item_line(i) for i in items[:3])
    push=prefix[:1020-len(footer)]+"\n"+footer
    return body,html,push
