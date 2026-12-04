"""Scoped, conditional scenarios. Unknown availability never becomes free time.

This module has no calendar or transport access. It changes virtual copies only.
An action's attributed effect is its marginal contribution to ONE scenario.
"""

from collections import Counter
from dataclasses import replace
from datetime import datetime, time, timedelta
import re

from .optimization_classification import classify, working_meeting
from .optimization_statistics import event_id, measure


def build_plan(events, *, first, policy, sources_complete=True, actions=None):
    from .optimization import instant, MOSCOW, plain
    lo = datetime.combine(first, time.min, MOSCOW)
    hi = lo + timedelta(days=7)
    known, blockers, questions, uncertainty = [], [], [], []
    day_names = [(first + timedelta(days=i)).isoformat() for i in range(7)]

    def affected(a, b):
        return [d for d in day_names if a < instant(d)+timedelta(days=1) and b > instant(d)]

    def question(e, text, consequence, kind="classification"):
        return dict(event_id=event_id(e), title=plain(e.title), date=instant(e.start).date().isoformat(),
                    private=classify(e).private, question=text, consequence=consequence, kind=kind)

    for e in events:
        c = classify(e)
        if not c.occupies:
            continue
        a, b = instant(e.start), instant(e.end)
        uncertain = (c.kind == "unknown" or e.timezone_assumed or b <= a or
                     (c.kind == "control" and (c.responsibility == "unknown" or e.all_day or
                                              re.search(r"\b(?:срок|дедлайн)\b", e.title, re.I))))
        if not uncertain:
            known.append(e)
            continue
        # A deadline has no reliable execution interval. Reserve its whole day.
        # Unknown zones cannot safely be localized, so suppress the whole horizon.
        if e.timezone_assumed:
            a, b = lo, hi
        elif b <= a or c.kind == "control":
            a = datetime.combine(a.date(), time.min, MOSCOW)
            b = max(b, a+timedelta(days=1))
        days = affected(a, b)
        uncertainty.append(dict(event_id=event_id(e), dates=days,
                                meeting_scope=not c.private and c.kind in {"unknown", "meeting", "travel"},
                                private=c.private))
        blockers.append(replace(e, start=a.isoformat(), end=b.isoformat(), all_day=False,
                                analysis_categories=("personal",), description="", attendees=()))
        q = ("Кто исполняет поручение и нужен ли вам отдельный интервал работы?" if c.kind == "control"
             else "Эта запись занимает ваше время? Уточните тип и точный интервал.")
        questions.append(question(e, q, "Проверить доступность затронутого времени; не объявлять его свободным."))

    before = measure(known, first, policy)
    original_risks = _risks(known, first, policy)
    index = {event_id(e): e for e in known}
    proposed = _propose(known, blockers, first, policy, sources_complete) if actions is None else list(actions)
    duplicates = {k for k, n in Counter(a.get("event_id") for a in proposed).items() if n > 1}
    projected = dict(index)
    records, errors = [], []
    moved = exported = 0
    unknown_action_dates = set()
    for raw in proposed:
        key = raw.get("event_id")
        e = index.get(key)
        if e is None or not working_meeting(e) or key in duplicates:
            errors.append("Для одной встречи заданы несовместимые варианты или неизвестная встреча.")
            if e: unknown_action_dates.update(affected(instant(e.start), instant(e.end)))
            continue
        a, b = instant(e.start), instant(e.end)
        kind = raw.get("kind")
        previous = measure(list(projected.values()), first, policy)
        try:
            if kind in {"shorten", "move", "replace"}:
                if not all(isinstance(raw.get(k), str) and "T" in raw[k] for k in ("start", "end")):
                    raise ValueError()
                x, y = instant(raw["start"]), instant(raw["end"])
                if not x < y or (kind == "shorten" and not (x == a and y < b)):
                    raise ValueError()
                if kind == "move" and y-x != b-a:
                    raise ValueError()
                if not lo <= x < y <= hi:
                    exported += int((b-a).total_seconds()/60)
                    raise ValueError("export")
                changed = replace(e, start=x.isoformat(), end=y.isoformat())
                if kind == "replace":
                    changed = replace(changed, title="Работа взамен встречи", analysis_categories=("personal",),
                                      scenario_replacement=True, description="", attendees=())
                projected[key] = changed
            elif kind == "cancel" and raw.get("replacement_required") is False:
                x = y = None
                del projected[key]
            else:
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            errors.append("Не оценена замещающая работа, интервал или перенос за границы периода.")
            unknown_action_dates.update(affected(a, b))
            questions.append(question(e, "Уточните вариант изменения и длительность работы взамен.",
                                      "Без этого чистый эффект данного изменения не определён.", "scenario"))
            continue
        after_step = measure(list(projected.values()), first, policy)
        deltas = [dict(date=p["date"], meeting_minutes=p["meeting_minutes"]-n["meeting_minutes"],
                       net_minutes=p["net_minutes"]-n["net_minutes"])
                  for p, n in zip(previous["days"], after_step["days"])]
        if kind == "move" and x.date() != a.date():
            moved += int((b-a).total_seconds()/60)
        records.append(dict(raw, event_id=key, title=plain(e.title), private=classify(e).private,
                            old_start=e.start, old_end=e.end, date=a.date().isoformat(),
                            conditional=True, reason=raw.get("reason", "Предлагаемый вариант требует согласования."),
                            condition=raw.get("condition", "Согласовать повестку, длительность и участие; календари не изменены."),
                            day_effects=deltas,
                            conflicts_removed=previous["total"]["conflicts"]-after_step["total"]["conflicts"],
                            short_breaks_removed=previous["total"]["short_breaks"]-after_step["total"]["short_breaks"],
                            week_net_minutes=sum(d["net_minutes"] for d in deltas),
                            tomorrow_net_minutes=deltas[0]["net_minutes"]))

    # A missing replacement estimate is a question, not assumed zero work.
    used = {a["event_id"] for a in records}
    for e in known:
        if (working_meeting(e) and event_id(e) not in used and
                re.search(r"(?:можно|допустимо)\s+(?:заменить|отменить|сократить)", e.description, re.I)):
            questions.append(question(e, "Какой вариант выбрать и сколько займёт работа взамен?",
                                      "Этот вариант не включён в рассчитанный сценарий.", "scenario"))
            unknown_action_dates.update(affected(instant(e.start), instant(e.end)))
            errors.append("Есть неоценённые варианты изменения встреч; показана только рассчитанная часть.")

    after = measure(list(projected.values()), first, policy)
    safe_before = measure([*known, *blockers], first, policy)
    safe_after = measure([*projected.values(), *blockers], first, policy)
    remaining = _risks(list(projected.values()), first, policy)
    rows = []
    for i, d in enumerate(day_names):
        meeting_complete = sources_complete and not any(u["meeting_scope"] and d in u["dates"] for u in uncertainty)
        availability_complete = sources_complete and not any(d in u["dates"] for u in uncertainty)
        a, b = before["days"][i], after["days"][i]
        old_windows = safe_before["days"][i]["windows"] if sources_complete else []
        windows = safe_after["days"][i]["windows"] if sources_complete else []
        for w in windows:
            w["origin"] = "существовало" if any(w["start"] == o["start"] and w["end"] == o["end"] for o in old_windows) else "создано/изменено"
        scoped = a["net_minutes"] - b["net_minutes"]
        rows.append(dict(date=d, meeting_minutes=a["meeting_minutes"]-b["meeting_minutes"] if meeting_complete else None,
                         net_minutes=scoped if meeting_complete and d not in unknown_action_dates else None,
                         scoped_net_minutes=scoped, meeting_complete=meeting_complete,
                         availability_complete=availability_complete, windows=windows, before_windows=old_windows,
                         before=a, after=b))
        for state, risks in ((a, original_risks), (b, remaining)):
            state["conflicts"] = sum(r["date"]==d and r["kind"]=="conflict" for r in risks)
            state["short_breaks"] = sum(r["date"]==d and r["kind"]=="break" for r in risks)
        a["windows"] = old_windows
        b["windows"] = windows
    meeting_complete = all(d["meeting_complete"] for d in rows)
    availability_complete = all(d["availability_complete"] for d in rows)
    numeric_complete = meeting_complete and not errors
    scoped_net = before["total"]["net_minutes"] - after["total"]["net_minutes"]
    for measurement, key in ((before, "before_windows"), (after, "windows")):
        measurement["total"]["window_count"] = sum(len(d[key]) for d in rows) if availability_complete else None
        measurement["total"]["window_minutes"] = sum(w["minutes"] for d in rows for w in d[key]) if availability_complete else None
    for risk in remaining:
        questions.append(risk)
    for e in known:
        if classify(e).kind == "meeting" and not (e.participation == "ACCEPTED" or
                (e.participation == "UNKNOWN" and e.event_status == "CONFIRMED")):
            questions.append(question(e, "Подтвердите участие или получите решение организатора.",
                                      "До ответа встреча продолжает занимать время.", "confirmation"))
    # Group recurring questions instead of sending the same title seven times.
    groups = {}
    for q in questions:
        k = (q["title"], q["question"])
        if k not in groups: groups[k] = dict(q, dates=[])
        if q["date"] not in groups[k]["dates"]: groups[k]["dates"].append(q["date"])
    questions = sorted(groups.values(), key=lambda q: (q["date"] != day_names[0],
                        {"conflict": 0, "break": 1, "scenario": 2, "confirmation": 3}.get(q["kind"], 4), q["date"]))
    if not sources_complete:
        questions.insert(0, dict(event_id="", title="Неполные источники", date=day_names[0], dates=day_names,
                                private=False, kind="source", question="Дождаться полного чтения источников и сверки копий.",
                                consequence="Свободное время не подтверждено; показана только известная часть графика."))
    if remaining:
        errors.append("В сценарии остаются пересечения или короткие перерывы; их устранение не включено в экономию.")
    return dict(complete=numeric_complete, status="conditional" if numeric_complete else "partial",
                accepted=None, observed=None, sources_complete=sources_complete,
                meeting_complete=meeting_complete, availability_complete=availability_complete,
                before=before, after=after, days=rows, actions=records, questions=questions,
                meeting_minutes=before["total"]["meeting_minutes"]-after["total"]["meeting_minutes"] if meeting_complete else None,
                net_minutes=scoped_net if numeric_complete else None, scoped_net_minutes=scoped_net,
                work_net_minutes=before["total"]["work_net_minutes"]-after["total"]["work_net_minutes"] if numeric_complete else None,
                moved_minutes=moved, exported_minutes=exported, issues=list(dict.fromkeys(errors)),
                coverage=dict(working_meetings=sum(working_meeting(e) for e in known), actions=len(records),
                              unresolved=len(uncertainty), residual_risks=len(remaining)),
                snapshot_basis="one_report_seven_unique_dates")


def _risks(events, first, policy):
    from .optimization import instant, plain
    result = []
    lo = instant(first.isoformat()); hi = lo+timedelta(days=7)
    rows = sorted([(instant(e.start), instant(e.end), e) for e in events], key=lambda x: (x[0], x[1], event_id(x[2])))
    for i, (a, b, e) in enumerate(rows):
        for x, y, f in rows[i+1:]:
            if x >= b+timedelta(minutes=policy.break_minutes): break
            overlap = max(a, x, lo) < min(b, y, hi)
            short = (not overlap and lo <= x < hi and b <= x and
                     classify(e).kind == classify(f).kind == "meeting" and not e.all_day and not f.all_day)
            if not (overlap or short): continue
            c, d = classify(e), classify(f)
            result.append(dict(event_id=event_id(e), event_ids=[event_id(e), event_id(f)],
                               title=plain(e.title)+" / "+plain(f.title), date=max(a, x, lo).date().isoformat(),
                               private=c.private or d.private, kind="conflict" if overlap else "break",
                               question=("Выберите обязательство, которое можно изменить, и подтвердите допустимый интервал."
                                         if overlap else "Можно ли завершить предыдущую встречу раньше, чтобы оставить 15 минут?"),
                               consequence=(f"Пересечение {max(a,x):%H:%M}–{min(b,y):%H:%M}." if overlap else
                                            f"Сейчас перерыв {int((x-b).total_seconds()/60)} мин.")))
    return result


def _propose(events, blockers, first, policy, sources_complete):
    from .optimization import instant
    if len(events)+len(blockers) > 200: return []
    scenario = {event_id(e): e for e in events}
    actions, used = [], set()
    tomorrow = first.isoformat()
    risks = _risks(events, first, policy)
    risky = {k for r in risks for k in r["event_ids"]}

    def allowed(e):
        d = instant(e.start).date().isoformat()
        return sum(a["date"] == tomorrow for a in actions)<3 if d==tomorrow else sum(a["date"]!=tomorrow for a in actions)<2

    ordered = sorted(events, key=lambda e: (instant(e.start).date()!=first, event_id(e) not in risky,
                     bool(1 <= e.priority <= 4), bool(e.original_start), e.participation=="ACCEPTED",
                     -(e.priority if 1<=e.priority<=9 else 0), e.start, event_id(e)))
    for e in ordered:
        if not working_meeting(e) or not allowed(e): continue
        if re.search(r"(?:не|нельзя)\s+(?:сокращать|переносить|менять)", e.description, re.I): continue
        a, b = instant(e.start), instant(e.end)
        duration = int((b-a).total_seconds()/60)
        short = re.search(r"(?:можно|допустимо)\s+сократить(?:\s+встречу)?\s+до\s+(\d{1,3})\s*мин", e.description, re.I)
        written = re.search(r"(?:можно|допустимо)\s+заменить\s+встречу\s+письменн[^\n]{0,80}?\b(\d{1,3})\s*мин", e.description, re.I)
        if short and written: continue
        kind, reason, condition = "shorten", "", ""
        if written and 0 < int(written[1]) < duration:
            target = int(written[1]); kind = "replace"
            reason = "В описании указан вариант письменного результата и длительность работы."
            condition = "Согласовать письменный результат вместо участия; подтвердить указанную трудоёмкость."
        elif short and 0 < int(short[1]) < duration:
            target = int(short[1]); reason = "В описании указан допустимый вариант длительности."
            condition = "Подтвердить новую длительность и достаточность повестки; дополнительная работа не требуется."
        elif (not re.search(r"(?:можно|допустимо)\s+(?:сократить|заменить|отменить)", e.description, re.I)
              and not 1<=e.priority<=4 and 45<=duration<=120
              and not re.search(r"совет директоров|правлени|комитет|собеседован|при[её]м|встреча у", e.title, re.I)
              and (event_id(e) in risky or e.recurring or re.search(r"статус|обсужден|#(?:weekly|monthly|biweekly)", e.title, re.I))):
            target = 30 if duration==45 else 45 if duration<=60 else duration-30
            reason = "Условный вариант сокращения; достаточность повестки ещё не подтверждена."
            condition = "Оставить одно решение и разногласия; использовать уже готовые материалы. Проверить повестку и согласовать. Если нужна новая подготовка, сначала оценить её время."
        else: continue
        end = a+timedelta(minutes=target)
        changed = replace(e, end=end.isoformat(),
            analysis_categories=("personal",) if kind=="replace" else e.analysis_categories,
            scenario_replacement=kind=="replace")
        base = measure(list(scenario.values()), first, policy)["total"]
        trial = measure([v for k,v in scenario.items() if k!=event_id(e)]+[changed],first,policy)["total"]
        if (trial["net_minutes"]>=base["net_minutes"] and trial["conflicts"]>=base["conflicts"]
                and trial["short_breaks"]>=base["short_breaks"]):
            continue
        action = dict(event_id=event_id(e), kind=kind, start=e.start, end=end.isoformat(),
                      date=a.date().isoformat(), reason=reason, condition=condition)
        actions.append(action); used.add(event_id(e))
        scenario[event_id(e)] = changed

    # New times are proposed only in conservatively verified owner windows.
    if not sources_complete: return actions
    evaluations = 0
    for e in ordered:
        key = event_id(e)
        if not working_meeting(e) or key in used or not allowed(e) or 1<=e.priority<=4: continue
        if re.search(r"(?:не|нельзя)\s+(?:переносить|менять)", e.description, re.I): continue
        if key not in {k for r in _risks(list(scenario.values()), first, policy) for k in r["event_ids"]}: continue
        baseline = measure(list(scenario.values()), first, policy)["total"]
        others = [v for k, v in scenario.items() if k != key]
        duration = instant(e.end)-instant(e.start)
        found = False
        for day in measure([*others, *blockers], first, policy)["days"]:
            if day["date"] < instant(e.start).date().isoformat(): continue
            for window in day["windows"]:
                x = instant(window["start"]); y = x+duration
                if y>instant(window["end"]) or x==instant(e.start): continue
                evaluations += 1
                if evaluations>64: return actions
                shifted = replace(e, start=x.isoformat(), end=y.isoformat())
                total = measure([*others, shifted], first, policy)["total"]
                if total["conflicts"]<=baseline["conflicts"] and total["short_breaks"]<=baseline["short_breaks"] and (
                    total["conflicts"], total["short_breaks"]) < (baseline["conflicts"], baseline["short_breaks"]):
                    actions.append(dict(event_id=key, kind="move", start=x.isoformat(), end=y.isoformat(),
                                        date=instant(e.start).date().isoformat(), reason="Уменьшить пересечения или короткие перерывы.",
                                        condition="Это окно проверено только по вашим календарям; согласовать время с участниками и проверить дорогу."))
                    scenario[key] = shifted; used.add(key); found = True; break
            if found: break
    return actions
