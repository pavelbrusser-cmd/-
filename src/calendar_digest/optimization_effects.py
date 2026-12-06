"""Schema 5: actual availability, meeting duration and conflict relief are distinct.

All moves are applied to the comparison baseline first. A move alone therefore
never earns savings, including moves that happen to merge buffer intervals.
Unknown records only invalidate changes touching their conservative intervals.
"""
from dataclasses import replace
from datetime import timedelta

from .optimization_classification import classify
from .optimization_statistics import event_id


def subtract(left, right):
    from .optimization import union
    result = []
    for a, b in union(left):
        cursor = a
        for x, y in union(right):
            if y <= cursor: continue
            if x >= b: break
            if x > cursor: result.append((cursor, min(x, b)))
            cursor = max(cursor, y)
            if cursor >= b: break
        if cursor < b: result.append((cursor, b))
    return result


def occupied(events, lo, hi, policy):
    from .optimization import instant, union
    buffer = timedelta(minutes=policy.break_minutes)
    return union([(max(lo, instant(e.start)-buffer), min(hi, instant(e.end)+buffer))
                  for e in events if classify(e).occupies and instant(e.start)-buffer < hi
                  and instant(e.end)+buffer > lo and e.transparency != "TRANSPARENT"
                  and e.participation != "DECLINED" and e.event_status != "CANCELLED"])


def changed(e, action):
    if action["kind"] == "cancel": return None
    result = replace(e, start=action["start"], end=action["end"])
    if action["kind"] == "replace":
        result = replace(result, title="Работа взамен встречи", analysis_categories=("personal",),
                         description="", attendees=(), scenario_replacement=True)
    return result


def finalize(s, known, blockers, first, policy):
    from .optimization import instant, minutes
    baseline = {event_id(e): e for e in known}
    original = list(known)
    def overlaps(events):
        rows = [(instant(e.start), instant(e.end)) for e in events if classify(e).occupies]
        return [(max(x,u),min(y,v)) for j,(x,y) in enumerate(rows)
                for u,v in rows[j+1:] if max(x,u)<min(y,v)]
    move_overlaps = {}
    for a in s["actions"]:
        if a["kind"] == "move":
            previous_overlap = minutes(overlaps(list(baseline.values())))
            baseline[a["event_id"]] = changed(baseline[a["event_id"]], a)
            move_overlaps[a["event_id"]] = previous_overlap-minutes(overlaps(list(baseline.values())))
    s["redistribution"] = []
    for i in range(7):
        lo=instant((first+timedelta(days=i)).isoformat()); hi=lo+timedelta(days=1)
        before=occupied(original,lo,hi,policy); after=occupied(list(baseline.values()),lo,hi,policy)
        s["redistribution"].append(dict(date=lo.date().isoformat(),
            availability_delta=minutes(before)-minutes(after) if s["sources_complete"] else None))
    scenario = dict(baseline)
    totals = [0]*7
    rejected = any("Не оценена" in issue or "несовместимые" in issue or "неоценённые" in issue for issue in s["issues"])
    valid = [s["sources_complete"] and not (rejected and d["net_minutes"] is None) for d in s["days"]]
    day_intervals = [[] for _ in range(7)]
    for a in s["actions"]:
        previous = list(scenario.values())
        e = scenario[a["event_id"]]
        prep = a.get("preparation_minutes", 0 if a["kind"] == "move" else None)
        prep_valid = type(prep) is int and 0 <= prep <= 1440
        old_duration = int((instant(a["old_end"])-instant(a["old_start"])).total_seconds()/60)
        replacement = 0
        if a["kind"] != "move":
            item = changed(e, a)
            if item is None: del scenario[a["event_id"]]
            else: scenario[a["event_id"]] = item
            if a["kind"] == "replace":
                replacement = int((instant(a["end"])-instant(a["start"])).total_seconds()/60)
        nominal = (0 if a["kind"] == "move" else old_duration if a["kind"] in {"cancel","replace"}
                   else old_duration-int((instant(a["end"])-instant(a["start"])).total_seconds()/60))
        a.update(nominal_minutes=nominal, replacement_minutes=replacement, preparation_minutes=prep if prep_valid else None)
        effects=[]
        for i in range(7):
            lo=instant((first+timedelta(days=i)).isoformat()); hi=lo+timedelta(days=1)
            before=occupied(previous,lo,hi,policy); after=occupied(list(scenario.values()),lo,hi,policy)
            freed, consumed=subtract(before,after),subtract(after,before)
            uncertainty=occupied(blockers,lo,hi,policy)
            touches = any(max(x,u)<min(y,v) for x,y in freed+consumed for u,v in uncertainty)
            affected = a["old_start"][:10]==lo.date().isoformat() or bool(freed or consumed)
            ok = s["sources_complete"] and not touches and (prep_valid or not affected)
            amount = minutes(freed)-minutes(consumed)
            if a["kind"] != "move" and lo.date().isoformat()==a["old_start"][:10] and prep_valid:
                amount -= prep
            totals[i] += amount
            valid[i] = valid[i] and ok
            if prep == 0: day_intervals[i].extend(freed)
            effects.append(dict(date=lo.date().isoformat(), net_minutes=amount if ok else None,
                                available_intervals=[dict(start=x.isoformat(),end=y.isoformat(),minutes=int((y-x).total_seconds()/60))
                                                     for x,y in freed] if ok and prep==0 else []))
        a["day_effects"]=effects
        a["week_net_minutes"]=sum(d["net_minutes"] for d in effects) if all(d["net_minutes"] is not None for d in effects) else None
        a["tomorrow_net_minutes"]=effects[0]["net_minutes"]
        a["assessment"]="conditional" if a["week_net_minutes"] is not None else "unassessed"
        if not prep_valid:
            a["condition"] += " Оценить дополнительную подготовку; пока чистый эффект не определён."
        # Per-action overlap is measured as a union, never as repeated pair sums.
        a["overlap_minutes_removed"] = (move_overlaps.get(a["event_id"], 0) if a["kind"] == "move" else
            minutes(overlaps(previous))-minutes(overlaps(list(scenario.values()))))
    s["scoped_net_minutes"]=sum(totals[i] for i in range(7) if valid[i])
    s["net_minutes"]=sum(totals) if all(valid) else None
    s["complete"]=all(valid)
    s["status"]="conditional" if s["complete"] else "partial"
    s["effect_basis"]="all_occupancy_with_buffers_moves_neutral"
    # Full-day and work-hour effects use the same all-obligation baseline.
    work_total=0
    for i,d in enumerate(s["days"]):
        d["net_minutes"]=totals[i] if valid[i] else None
        d["scoped_net_minutes"]=totals[i] if valid[i] else None
        d["newly_available"]=day_intervals[i] if valid[i] else []
        # JSON-safe intervals, retained for audit rather than inferred free slots.
        d["newly_available"]=[dict(start=x.isoformat(),end=y.isoformat()) for x,y in d["newly_available"]]
        d["changed_windows"]=[w for w in d["windows"] if not any(
            old["start"]<=w["start"] and old["end"]>=w["end"] for old in d["before_windows"])]
        if any(a['date']==d['date'] and a['kind']!='move' and a['preparation_minutes']!=0 for a in s['actions']):
            # Extra preparation has no scheduled slot yet: never promise a slot
            # that may be consumed by it, even when its total minutes are known.
            d['changed_windows']=[]
            d['windows']=d['before_windows']
            d['availability_complete']=False
        if (first+timedelta(days=i)).weekday()<5:
            lo=instant(d["date"]+"T"+str(policy.work_start)+"+03:00")
            hi=instant(d["date"]+"T"+str(policy.work_end)+"+03:00")
            work_total+=minutes(occupied(list(baseline.values()),lo,hi,policy))-minutes(occupied(list(scenario.values()),lo,hi,policy))
            work_total-=sum(a["preparation_minutes"] or 0 for a in s["actions"] if a["date"]==d["date"] and a["kind"]!="move")
    s["availability_complete"] = all(d["availability_complete"] for d in s["days"])
    s["after"]["total"]["window_count"] = sum(len(d["windows"]) for d in s["days"]) if s["availability_complete"] else None
    s["after"]["total"]["window_minutes"] = sum(w["minutes"] for d in s["days"] for w in d["windows"]) if s["availability_complete"] else None
    s["work_net_minutes"]=work_total if all(valid) else None
    s["unassessed_actions"]=sum(a["assessment"]=="unassessed" for a in s["actions"])
    # Unknown action requests rejected by the base planner must not silently be zero.
    if rejected:
        s["net_minutes"]=s["work_net_minutes"]=None;s["complete"]=False;s["status"]="partial"
    return s
