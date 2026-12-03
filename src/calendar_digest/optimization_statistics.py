"""One virtual, read-only scenario. Meeting savings and availability stay separate."""

from dataclasses import asdict, replace
from datetime import date, datetime, time, timedelta
import hashlib
import json
import re

from .optimization_classification import classify, working_meeting


def event_id(event):
    return hashlib.sha256(json.dumps([event.source_id, event.calendar_id, event.uid,
                                    event.recurrence_id], ensure_ascii=False).encode()).hexdigest()


def _sum(intervals):
    from .optimization import minutes
    return minutes(intervals)


def measure(events, first, policy):
    from .optimization import instant, union, MOSCOW
    rows = [(e, instant(e.start), instant(e.end), classify(e)) for e in events]
    rows = [(e, a, b, c) for e, a, b, c in rows if b > a and c.occupies
            and e.event_status != "CANCELLED" and e.transparency != "TRANSPARENT"
            and (e.participation != "DECLINED" or c.kind == "control")]
    days = []
    for offset in range(7):
        day = first + timedelta(days=offset)
        lo = datetime.combine(day, time.min, MOSCOW); hi = lo + timedelta(days=1)
        wlo = datetime.combine(day, policy.work_start, MOSCOW)
        whi = datetime.combine(day, policy.work_end, MOSCOW)
        active = [(e, a, b, c) for e, a, b, c in rows if a < hi and b > lo]
        meetings = [(a, b) for e, a, b, c in active if working_meeting(e, c)]
        # Replacement work is a modelled obligation, never an old control item.
        replacement = [(a, b) for e, a, b, c in active if e.scenario_replacement]
        clipped = lambda xs, lower, upper: [(max(a, lower), min(b, upper)) for a, b in xs if a < upper and b > lower]
        windows = []
        if day.weekday() < 5:
            blocked = union(clipped([(a-timedelta(minutes=policy.break_minutes), b+timedelta(minutes=policy.break_minutes))
                                     for e, a, b, c in rows], wlo, whi))
            cursor = wlo
            for a, b in [*blocked, (whi, whi)]:
                if (a-cursor).total_seconds() >= policy.minimum_minutes*60:
                    windows.append(dict(start=cursor.isoformat(), end=a.isoformat(), minutes=int((a-cursor).total_seconds()/60)))
                cursor = max(cursor, b)
        days.append(dict(date=day.isoformat(), meeting_minutes=_sum(clipped(meetings, lo, hi)),
                         net_minutes=_sum(clipped(meetings+replacement, lo, hi)),
                         replacement_minutes=_sum(clipped(replacement, lo, hi)),
                         work_meeting_minutes=_sum(clipped(meetings, wlo, whi)) if day.weekday()<5 else 0,
                         work_net_minutes=_sum(clipped(meetings+replacement, wlo, whi)) if day.weekday()<5 else 0,
                         windows=windows))
    conflicts = breaks = 0
    start = datetime.combine(first, time.min, MOSCOW); finish = start+timedelta(days=7)
    for i, (e, a, b, c) in enumerate(rows):
        for f, x, y, d in rows[i+1:]:
            if max(a, x, start) < min(b, y, finish):
                conflicts += 1
            elif c.kind == d.kind == "meeting" and not e.all_day and not f.all_day:
                end, begin = (b, x) if a <= x else (y, a)
                if start <= begin < finish and timedelta(0) <= begin-end < timedelta(minutes=policy.break_minutes):
                    breaks += 1
    total = {key: sum(d[key] for d in days) for key in (
        "meeting_minutes", "net_minutes", "replacement_minutes", "work_meeting_minutes", "work_net_minutes")}
    work_minutes = sum(1 for d in days if date.fromisoformat(d["date"]).weekday()<5) * int(
        (datetime.combine(first, policy.work_end)-datetime.combine(first, policy.work_start)).total_seconds()/60)
    total.update(window_count=sum(len(d["windows"]) for d in days),
                 window_minutes=sum(w["minutes"] for d in days for w in d["windows"]),
                 conflicts=conflicts, short_breaks=breaks, work_capacity_minutes=work_minutes,
                 meeting_density=round(100*total["work_meeting_minutes"]/work_minutes, 1) if work_minutes else None)
    return dict(days=days, total=total)


def propose(events, first, policy):
    """Use explicit duration alternatives or concrete conflict/break relocations.

    No invented shortening percentages, cancellation assumptions or workload.
    Existing calendar text is data for conditional advice, never an instruction
    to perform any action. No network or calendar writer exists in this module.
    """
    from .optimization import instant
    scenario = list(events); actions = []
    if len(events) > 200:
        return []
    for original in events:
        if len(actions) >= 5:
            break
        if not working_meeting(original) or original.all_day:
            continue
        a, b = instant(original.start), instant(original.end)
        duration = int((b-a).total_seconds()/60)
        match = re.search(r"(?:можно|допустимо)\s+сократить(?:\s+встречу)?\s+до\s+(\d{1,3})\s*мин", original.description, re.I)
        replacement = re.search(r"(?:можно|допустимо)\s+заменить\s+встречу\s+письменн[^\n]{0,80}?\b(\d{1,3})\s*мин", original.description, re.I)
        if replacement and match:
            continue  # Alternative scenarios are not silently combined.
        if replacement and 0 < int(replacement[1]) <= 600:
            new_end = a+timedelta(minutes=int(replacement[1]))
            actions.append(dict(event_id=event_id(original), kind="replace", start=original.start, end=new_end.isoformat(),
                                reason="Письменная замена и её трудоёмкость явно указаны; требуется согласование."))
            scenario = [replace(e, end=new_end.isoformat(), analysis_categories=("personal",), scenario_replacement=True)
                        if event_id(e)==event_id(original) else e for e in scenario]
            continue
        if match and 0 < int(match[1]) < duration:
            new_end = a+timedelta(minutes=int(match[1]))
            action = dict(event_id=event_id(original), kind="shorten", start=original.start, end=new_end.isoformat(),
                          reason="В описании явно указан допустимый вариант длительности.")
            actions.append(action)
            scenario = [replace(e, end=new_end.isoformat()) if event_id(e)==event_id(original) else e for e in scenario]
    # One relocation per event, only when it reduces a measured violation.
    evaluations = 0
    for original in sorted(scenario, key=lambda e: (1<=e.priority<=4, e.participation=="ACCEPTED", e.start)):
        if len(actions) >= 5:
            break
        if not working_meeting(original) or original.all_day or 1<=original.priority<=4:
            continue
        if any(a["event_id"]==event_id(original) for a in actions):
            continue
        before = measure(scenario, first, policy)
        if not before["total"]["conflicts"] and not before["total"]["short_breaks"]:
            break
        duration = instant(original.end)-instant(original.start)
        others = [e for e in scenario if event_id(e)!=event_id(original)]
        moved = False
        for day in measure(others, first, policy)["days"]:
            for window in day["windows"]:
                a = instant(window["start"]); b = a+duration
                if b > instant(window["end"]) or a == instant(original.start):
                    continue
                candidate = replace(original, start=a.isoformat(), end=b.isoformat())
                evaluations += 1
                if evaluations > 64:
                    return actions
                after = measure([*others, candidate], first, policy)
                if (after["total"]["conflicts"]<=before["total"]["conflicts"]
                        and after["total"]["short_breaks"]<=before["total"]["short_breaks"]
                        and (after["total"]["conflicts"], after["total"]["short_breaks"]) !=
                            (before["total"]["conflicts"], before["total"]["short_breaks"])):
                    actions.append(dict(event_id=event_id(original), kind="move", start=a.isoformat(), end=b.isoformat(),
                                        reason="Снизить пересечения/нарушения перерыва; доступность участников требует согласования."))
                    scenario = [*others, candidate]; moved = True; break
            if moved:
                break
    return actions


def calculate(events, *, first, policy, complete, actions=None, unquantified=()):
    from .optimization import instant, MOSCOW
    before = measure(events, first, policy)
    index = {event_id(e): e for e in events}
    automatic = actions is None
    actions = (propose(events, first, policy) if automatic else list(actions)) if complete else []
    projected = dict(index); used = set(); errors = list(unquantified); records = []
    moved = exported = 0
    if automatic and complete:
        proposed = {a["event_id"] for a in actions}
        if any(working_meeting(e) and event_id(e) not in proposed and
               re.search(r"(?:можно|допустимо)\s+(?:сократить|заменить|отменить)", e.description, re.I) for e in events):
            errors.append("Для части вариантов из описаний не определена длительность или не выбран совместимый вариант.")
    lo = datetime.combine(first, time.min, MOSCOW); hi = lo+timedelta(days=7)
    for action in actions:
        try:
            key = action["event_id"]; original = index[key]
            if key in used or not working_meeting(original) or original.all_day:
                raise ValueError()
            used.add(key)
            old_start, old_end = instant(original.start), instant(original.end)
            kind = action["kind"]
            if kind not in {"move", "shorten", "replace", "cancel"}:
                raise ValueError()
            if kind in {"move", "shorten", "replace"}:
                if not all(isinstance(action.get(k), str) and "T" in action[k] for k in ("start", "end")):
                    raise ValueError()
                a, b = instant(action["start"]), instant(action["end"])
                if not a < b or a.date().isoformat()!=action["start"][:10]:
                    raise ValueError()
                if kind=="move" and b-a != old_end-old_start:
                    raise ValueError()
                if kind=="shorten" and not (a==old_start and b<old_end):
                    raise ValueError()
                if not (lo <= a < b <= hi):
                    exported += int((old_end-old_start).total_seconds()/60)
                    # Preserve its original burden; never reward export.
                    errors.append("Перенос за пределы периода: недельная экономия не определена.")
                    continue
                if kind=="move" and a.date()!=old_start.date():
                    moved += int((old_end-old_start).total_seconds()/60)
                if kind=="replace":
                    projected[key] = replace(original, title="Работа взамен встречи", start=a.isoformat(), end=b.isoformat(),
                                             analysis_categories=("personal",), scenario_replacement=True,
                                             description="", attendees=())
                else:
                    projected[key] = replace(original, start=a.isoformat(), end=b.isoformat())
            else:
                if action.get("replacement_required") is not False:
                    raise ValueError()
                del projected[key]
            records.append({**action, "title": original.title, "old_start": original.start, "old_end": original.end,
                            "private": classify(original).private})
        except (ValueError, KeyError, TypeError):
            errors.append("Неопределённые или несовместимые действия: единый сценарий не рассчитан.")
    after = measure(list(projected.values()), first, policy)
    if after["total"]["conflicts"] or after["total"]["short_breaks"]:
        errors.append("Для оставшихся пересечений или коротких перерывов полного сценария пока нет.")
    valid = complete and not errors
    rows = [dict(date=b["date"], meeting_minutes=b["meeting_minutes"]-a["meeting_minutes"] if valid else None,
                 net_minutes=b["net_minutes"]-a["net_minutes"] if valid else None)
            for b, a in zip(before["days"], after["days"])]
    return dict(complete=valid, status="proposed", accepted=None, observed=None,
                before=before if complete else None, after=after if valid else None, days=rows,
                meeting_minutes=before["total"]["meeting_minutes"]-after["total"]["meeting_minutes"] if valid else None,
                net_minutes=before["total"]["net_minutes"]-after["total"]["net_minutes"] if valid else None,
                work_net_minutes=before["total"]["work_net_minutes"]-after["total"]["work_net_minutes"] if valid else None,
                moved_minutes=moved, exported_minutes=exported, actions=records,
                issues=list(dict.fromkeys(errors)), snapshot_basis="one_report_seven_unique_dates")


def summary_lines(stats, *, compact=False):
    if not stats["complete"]:
        return ["Статистика: расчёт неполный; итоговое высвобождение не определено.",
                *([] if compact else [*stats["issues"],
                   f"Нагрузка, предложенная к выносу за период: {stats['exported_minutes']} мин; в экономию не включена.",
                   "Отсутствие оценки не означает нулевую трудоёмкость или свободное время."])]
    before, after = stats["before"]["total"], stats["after"]["total"]
    number = lambda n: f"{n:+d} мин" if n else "0 мин"
    lines = ["Статистика · если принять рекомендации", 
             f"Завтра по встречам: {number(stats['days'][0]['meeting_minutes'])}; чисто: {number(stats['days'][0]['net_minutes'])}.",
             f"7 дней по встречам: {number(stats['meeting_minutes'])}; чистый эффект: {number(stats['net_minutes'])}.",
             f"Окна ≥60 мин: {before['window_count']} → {after['window_count']}; {before['window_minutes']} → {after['window_minutes']} мин.",
             f"Плотность встреч: {before['meeting_density']}% → {after['meeting_density']}%.",
             f"Пересечения: {before['conflicts']} → {after['conflicts']}; короткие перерывы: {before['short_breaks']} → {after['short_breaks']}."]
    if not compact:
        lines += ["База: только рабочие встречи и совещания. Окна учитывают другие ваши обязательства отдельно.",
                  f"В числовом сценарии: {len(stats['actions'])} конкретных изменений. Общие проверки и уточнения не дают часов экономии.",
                  f"Время встреч: {before['meeting_minutes']} → {after['meeting_minutes']} мин; работа взамен: {after['replacement_minutes']} мин.",
                  f"В рабочие часы: {number(stats['work_net_minutes'])}; вне рабочих часов: {number(stats['net_minutes']-stats['work_net_minutes'])}.",
                  f"Перенесено между днями: {stats['moved_minutes']} мин; за пределы периода: {stats['exported_minutes']} мин.",
                  *[f"{d['date']}: по встречам {number(d['meeting_minutes'])}, чисто {number(d['net_minutes'])}." for d in stats["days"]],
                  *[f"{d['date']}: окна после изменений — " + (", ".join(w["start"][11:16]+"–"+w["end"][11:16] for w in d["windows"]) or "не предлагаются")
                    for d in stats["after"]["days"]],
                  "Прирост окон и устранение конфликтов не прибавляются к экономии. Перекрывающиеся ежедневные прогнозы не суммируются.",
                  "Статус: предложено; принятие и наблюдаемое изменение — нет данных."]
    lines.append("Прогноз, не фактическая экономия.")
    return lines
