"""One five-block decision report, with an allowlisted external presentation."""

from datetime import date, timedelta
from html import escape
from collections import Counter
from types import SimpleNamespace


def duration(value, signed=False):
    if value is None: return "не определено"
    sign = ("+" if value > 0 else "−" if value < 0 else "") if signed else ("−" if value < 0 else "")
    n = abs(int(value)); h, m = divmod(n, 60)
    return sign + (f"{h} ч" + (f" {m} мин" if m else "") if h else f"{m} мин")


def when(value):
    from .optimization import instant
    return instant(value).strftime("%d.%m %H:%M")


def interval(a, b):
    from .optimization import instant
    if instant(a).date() == instant(b).date():
        return when(a) + "–" + instant(b).strftime("%H:%M")
    return when(a) + " — " + when(b)


def action_change(a):
    verb = {"shorten": "Сократить", "move": "Перенести", "replace": "Заменить письменной работой", "cancel": "Отменить"}[a["kind"]]
    return verb + ": " + interval(a["old_start"], a["old_end"]) + " → " + (
        interval(a["start"], a["end"]) if a.get("start") else "отмена без работы взамен")


def _metric_rows(s, external=False, share_windows=False):
    rows = []
    for label, fn in (
        ("Рабочие встречи: до → после", lambda b,a: duration(b["meeting_minutes"])+" → "+duration(a["meeting_minutes"])),
        ("Сокращение времени встреч", lambda b,a: duration(b["meeting_minutes"]-a["meeting_minutes"], True)),
        ("Работа взамен встреч", lambda b,a: duration(a["replacement_minutes"])),
        ("Чистый эффект сценария", lambda b,a: duration(b["net_minutes"]-a["net_minutes"], True)),
        ("Чисто в рабочие часы", lambda b,a: duration(b["work_net_minutes"]-a["work_net_minutes"], True)),
        ("Чисто вне рабочих часов", lambda b,a: duration(b["net_minutes"]-a["net_minutes"]-b["work_net_minutes"]+a["work_net_minutes"], True)),
    ):
        values = []
        for i in (0, None):
            b = s["before"]["days"][i] if i is not None else s["before"]["total"]
            a = s["after"]["days"][i] if i is not None else s["after"]["total"]
            coverage = s["days"][i]["meeting_complete"] if i is not None else s["meeting_complete"]
            valid = s["days"][i]["net_minutes"] is not None if i is not None else s["complete"]
            text = fn(b,a)
            if not coverage: text += " · известная часть"
            elif not valid and label.startswith("Чист"): text += " · оценённые действия; полный итог не определён"
            values.append(text)
        rows.append((label, *values))
    if not external or share_windows:
        for label, key, low, high in (("Окна 30–59 мин: количество", "count",30,60),
                ("Окна 30–59 мин: длительность", "minutes",30,60),
                ("Окна ≥60 мин: количество", "count",60,float("inf")),
                ("Окна ≥60 мин: длительность", "minutes",60,float("inf"))):
            values = []
            for ds in ([s["days"][0]], s["days"]):
                if not all(d["availability_complete"] for d in ds):
                    values.append("не определено: есть ограничения доступности")
                else:
                    f = (lambda ws: len(ws)) if key=="count" else (lambda ws: sum(w["minutes"] for w in ws))
                    b=sum(f([w for w in d["before_windows"] if low<=w["minutes"]<high]) for d in ds)
                    a=sum(f([w for w in d["windows"] if low<=w["minutes"]<high]) for d in ds)
                    form = str if key=="count" else duration
                    values.append(form(b)+" → "+form(a)+"; прирост "+(f"{a-b:+d}" if key=="count" else duration(a-b,True)))
            rows.append((label,*values))
    capacity = s["before"]["total"]["work_capacity_minutes"]
    first_capacity = capacity / sum(date.fromisoformat(d["date"]).weekday()<5 for d in s["days"]) if capacity else 0
    density=[]
    for i, cap in ((0,first_capacity if date.fromisoformat(s["days"][0]["date"]).weekday()<5 else 0),(None,capacity)):
        b=s["before"]["days"][i] if i is not None else s["before"]["total"]
        a=s["after"]["days"][i] if i is not None else s["after"]["total"]
        density.append(f"{100*b['work_meeting_minutes']/cap:.0f}% → {100*a['work_meeting_minutes']/cap:.0f}%" if cap else "выходной")
        if not (s["days"][i]["meeting_complete"] if i is not None else s["meeting_complete"]):
            density[-1] += " · известная часть"
    rows.append(("Плотность рабочих встреч",*density))
    if not external:
        for label,key in (("Пересечения обязательств", "conflicts"),("Перерывы менее 15 мин", "short_breaks")):
            rows.append((label, str(s["days"][0]["before"][key])+" → "+str(s["days"][0]["after"][key])+
                         (" · по определённым записям" if not s["days"][0]["availability_complete"] else ""),
                         str(s["before"]["total"][key])+" → "+str(s["after"]["total"][key])+
                         (" · по определённым записям" if not s["availability_complete"] else "")))
    rows += [("Перенесено между днями", "не является недельной экономией", duration(s["moved_minutes"])),
             ("Вынесено за горизонт", "в экономию не включено", duration(s["exported_minutes"])),
             ("Охват", str(sum(a["date"]==s["days"][0]["date"] for a in s["actions"]))+" действий",
              f"{len(s['actions'])} действий / {s['coverage']['working_meetings']} рабочих встреч"),
             ("Статус", "предложено", "принятие и фактическое изменение не подтверждены")]
    return rows


def render_plan(report, *, forward_url=None, external=False):
    from .optimization import plain
    from .optimization_statistics import event_id
    s = report["statistics"]
    public = {i["event_id"] for i in report["classified"] if i.get("private") is False}
    actions = [a for a in s["actions"] if not external or (a.get("private") is False and a["event_id"] in public)]
    questions = [q for q in s["questions"] if not external or (q.get("private") is False and
                 (q["kind"]=="source" or set(q.get("event_ids", [q["event_id"]]))<=public))]
    first = report["first_day"]
    end = (date.fromisoformat(first)+timedelta(days=6)).strftime("%d.%m")
    title = f"План на {date.fromisoformat(first):%d.%m}–{end} · время московское"
    status = "Условный сценарий: требуется согласование" if s["complete"] else "Частичный расчёт: полный итог не определён"
    tomorrow = s["days"][0]["net_minutes"]
    summary = f"Завтра: {duration(tomorrow,True)}. За 7 дней: {duration(s['net_minutes'],True)}."
    if not s["complete"] and actions:
        summary = (f"Оценённая часть: завтра {duration(s['days'][0]['scoped_net_minutes'],True)}; "
                   f"за 7 дней {duration(s['scoped_net_minutes'],True)}. Полный итог не определён; это не гарантированный минимум.")
    lines=[title, status, "", "1. Результат и решения на завтра", summary,
           f"Решений: {sum(a['date']==first for a in actions)} на завтра; {len(actions)} за семь дней."]
    if questions: lines.append("Главное ограничение: "+questions[0]["title"]+". "+questions[0]["consequence"])
    if not s["sources_complete"]: lines.append("Свободное время не подтверждено: источники неполны или копии противоречат друг другу.")
    if not actions: lines.append("Количественных изменений пока нет. По доступным данным сначала решите вопросы ниже; ноль предложений не означает отсутствие возможностей.")
    eligible = {i["event_id"] for i in report["classified"] if not external or i["event_id"] in public}
    important = [e for e in report.get("events",[]) if 1<=e.get("priority",0)<=4 and event_id(SimpleNamespace(**e)) in eligible]
    lines += ["", "2. Предлагаемый сценарий — что изменить"]
    repeated = Counter(a["condition"] for a in actions)
    for n,a in enumerate(actions,1):
        lines += [f"{n}. {a['title']}", action_change(a), "Основание: "+a["reason"],
                  f"Эффект: завтра {duration(a['tomorrow_net_minutes'],True)}; 7 дней {duration(a['week_net_minutes'],True)}."]
        risk_effect=[]
        if a.get("conflicts_removed",0)>0: risk_effect.append(f"устранить пересечения: {a['conflicts_removed']}")
        if a.get("short_breaks_removed",0)>0: risk_effect.append(f"восстановить перерывы ≥15 мин: {a['short_breaks_removed']}")
        if risk_effect:
            lines.append("Польза: "+"; ".join(risk_effect)+".")
            if a["week_net_minutes"]==0: lines.append("Недельное время не высвобождается: освобождаемый интервал занят другой встречей или перенесённой нагрузкой.")
        if repeated[a["condition"]]==1: lines.append("Условие: "+a["condition"])
        if a["kind"]=="move": lines.append("По дням: "+"; ".join(d["date"]+" "+duration(d["net_minutes"],True) for d in a["day_effects"] if d["net_minutes"]))
    for condition,count in repeated.items():
        if count>1: lines.append("Общее условие для действий "+", ".join(str(i+1) for i,a in enumerate(actions) if a["condition"]==condition)+": "+condition)
    lines += ["", "3. Следующие семь дней"]
    day_rows=[]
    for d in s["days"]:
        effect=duration(d["net_minutes"],True)
        if d["net_minutes"] is None: effect += " (оценённая часть "+duration(d["scoped_net_minutes"],True)+")"
        windows=[] if external and report.get("schema",0)<4 else d["windows"]
        window_text="; ".join(interval(w["start"],w["end"])+" · "+w["origin"] for w in windows)
        if external and report.get("schema",0)<4: window_text="Доступность согласовать с владельцем"
        elif not window_text: window_text="выходной" if date.fromisoformat(d["date"]).weekday()>4 else "окна не предлагаются"
        if not d["availability_complete"]: window_text += "; неопределённые интервалы исключены"
        change="; ".join(a["title"] for a in actions if a["date"]==d["date"] or a.get("start","")[:10]==d["date"])
        if not change:
            q=next((q for q in questions if d["date"] in q.get("dates",[q["date"]])),None)
            protected = [plain(e["title"]) for e in important if e["start"][:10]==d["date"]]
            change=q["consequence"] if q else ("Сохранить явно важное: "+"; ".join(protected) if protected else "изменения не предлагаются")
        row=(d["date"],duration(d["before"]["meeting_minutes"])+" → "+duration(d["after"]["meeting_minutes"])+
             (" · известная часть" if not d["meeting_complete"] else ""),effect,window_text,change)
        day_rows.append(row);lines.append(" | ".join(row))
    lines += ["", "4. Что мешает завершить план"]
    for q in questions[:3]:
        lines.append(q["date"]+" · "+q["title"]+": "+q["question"]+" "+q["consequence"])
    if not questions: lines.append("Остаётся согласовать условия предложенных изменений с участниками.")
    if len(questions)>3: lines.append(f"Ещё {len(questions)-3} сгруппированных ограничений сохранены в анализе; выше — приоритетные.")
    if external and report.get("schema",0)>=4:
        lines.append("Личная занятость учтена в доступности без раскрытия подробностей.")
    if external and report.get("schema",0)<4:
        lines += ["", "Личные подробности исключены. Ограничения доступности:"]
        for i in report["classified"]:
            if i.get("private") is True and (i["kind"] in {"meeting","personal","travel","unknown"} or
                                            (i["kind"]=="control" and i["responsibility"]!="other")):
                lines.append(interval(i["start"],i["end"])+": занято или требует уточнения; не планировать поверх.")
    if report.get("schema",0)>=4:
        from .secretary_reports import operational_lines
        for group in ("save", "trips"):
            lines += ["", *operational_lines(report, group)]
    if forward_url: lines += ["", "Отправить по почте (поле «Кому» пустое): "+forward_url]
    lines += ["", "5. Статистика · если принять рекомендации", "Показатель | Завтра | Семь дней"]
    metrics=_metric_rows(s,external,share_windows=report.get("schema",0)>=4)
    lines += [" | ".join(row) for row in metrics]
    lines += ["База: рабочие встречи; работа взамен вычтена. Личные обязательства ограничивают доступность отдельно.",
              "Окна и устранённые конфликты не прибавляются к экономии. Перекрывающиеся ежедневные прогнозы не суммируются.",
              "Календари не изменяются. Прогноз, не фактическая экономия."]
    body="\n".join(lines)
    # HTML follows the same content; only the two tabular sections gain layout.
    parts=['<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"></head>',
           '<body style="margin:0;background:#f4f3f8;color:#232132;font:15px/1.5 Arial,sans-serif">',
           '<main style="max-width:820px;margin:auto;padding:20px;background:white">']
    in_table=False
    for line in lines:
        if " | " in line:
            if not in_table:
                parts.append('<table style="width:100%;border-collapse:collapse;font-size:13px;margin:12px 0">');in_table=True
            parts.append('<tr>'+''.join('<td style="padding:8px;border-bottom:1px solid #e7e5ef;vertical-align:top">'+escape(v)+'</td>' for v in line.split(" | "))+'</tr>')
            continue
        if in_table: parts.append('</table>');in_table=False
        if not line: continue
        if line==title: parts.append('<h1 style="font-size:23px;color:#653b92">'+escape(line)+'</h1>')
        elif line[:3] in {"1. ","2. ","3. ","4. ","5. "} and line in {
                "1. Результат и решения на завтра","2. Предлагаемый сценарий — что изменить","3. Следующие семь дней",
                "4. Что мешает завершить план","5. Статистика · если принять рекомендации"}:
            parts.append('<h2 style="font-size:18px;margin-top:24px;color:#653b92">'+escape(line)+'</h2>')
        elif forward_url and line.startswith("Отправить по почте"):
            parts.append('<p><a style="display:inline-block;background:#653b92;color:white;padding:12px 18px;text-decoration:none;border-radius:8px" href="'+escape(forward_url,quote=True)+'">Отправить по почте</a><br><small>Пустое поле «Кому». Рабочая копия без личных подробностей.</small></p>')
        else: parts.append('<p style="margin:7px 0">'+escape(line)+'</p>')
    if in_table: parts.append('</table>')
    parts.append('</main></body></html>')

    footer=["Статистика сценария"+(" · расчёт неполный:" if not s["complete"] else ":"), f"Завтра {duration(tomorrow,True)}; 7 дней {duration(s['net_minutes'],True)}."]
    if not s["complete"] and actions:
        footer[1]="Оценённая часть: завтра "+duration(s["days"][0]["scoped_net_minutes"],True)+"; 7 дней "+duration(s["scoped_net_minutes"],True)+". Полный итог не определён."
    if s["availability_complete"]:
        b,a=s["before"]["total"],s["after"]["total"]
        for label,low,high in (("30–59",30,60),("≥60",60,float("inf"))):
            old=[w for d in s["days"] for w in d["before_windows"] if low<=w["minutes"]<high]
            new=[w for d in s["days"] for w in d["windows"] if low<=w["minutes"]<high]
            footer.append(f"Окна {label} мин: {len(old)} → {len(new)}; {duration(sum(w['minutes'] for w in old))} → {duration(sum(w['minutes'] for w in new))}.")
        footer.append(f"Пересечения: {b['conflicts']} → {a['conflicts']}; короткие перерывы: {b['short_breaks']} → {a['short_breaks']}.")
    else: footer.append("Доступность неполная: неопределённые интервалы исключены.")
    footer.append("Прогноз, не фактическая экономия.")
    ops=report.get("operations",{})
    if ops.get("save") or ops.get("trips"):
        footer.append(f"Проверить: Save — {len(ops.get('save',[]))}; выезды завтра — {len(ops.get('trips',[]))}. Подробности в письме.")
    prefix=["План на завтра и 7 дней:"]
    for a in actions[:2]:
        prefix.append(plain(a["title"],65)+" — "+action_change(a))
    if actions: prefix.append("Согласовать повестку и условия из письма.")
    elif questions:
        q=questions[0];prefix.append(plain(q["title"],90)+": "+plain(q["question"],170))
    else: prefix.append("По доступным данным количественных изменений не предложено.")
    tail="\n".join(footer);limit=1024-len(tail)-2
    text="\n".join(prefix)
    if len(text)>limit: text=text[:limit-1].rsplit(" ",1)[0]+"…"
    return body,"".join(parts),text+"\n\n"+tail
