"""Allowlisted external presentation of the SAME immutable report.

No re-analysis, no change to receipt identity, no private source metadata.
Legacy reports without provenance fail closed for free-form narrative.
"""

from html import escape

from .optimization import plain


def render_working(report):
    if report.get("notice_kind") in {"trips", "weekly"}:
        from .secretary_reports import render_notice
        body, html, _ = render_notice(report)
        return body, html
    if report.get("schema",0)>=6:
        from .optimization_positive_presentation import render_plan
        body, html, _ = render_plan(report, external=True)
        return body, html
    if report.get("schema",0)>=5:
        from .optimization_concise import render_plan
        body, html, _ = render_plan(report, external=True)
        return body, html
    if report.get("schema")==4:
        from .optimization_presentation_v4 import render_plan
        body, html, _ = render_plan(report, external=True)
        return body, html
    if report.get("schema")==3:
        from .optimization_presentation_v3 import render_plan
        body, html, _ = render_plan(report, external=True)
        return body, html
    if report.get("schema", 1) >= 3:
        from .optimization_presentation import render_plan
        body, html, _ = render_plan(report, external=True)
        return body, html
    lines = ["Рабочие рекомендации по графику", "Период с " + report["first_day"] + " — семь календарных дней. Время московское.",
             "Рабочая версия сохранённого отчёта. Личные подробности исключены.",
             "Только рекомендации: календари не изменяются."]
    classified = report.get("classified", []) if report.get("schema", 1)>=2 else []
    public = {i["event_id"] for i in classified if i.get("private") is False}
    for r in report.get("recommendations", []):
        ids = r.get("event_ids", [])
        if ids and set(ids)<=public and r.get("private") is False:
            lines += ["", r["date"] + ": " + r["problem"], "Действие: " + r["action"],
                      "Условия: " + r["confirm"]]
    for item in classified:
        if item.get("private") is False and item["kind"] in {"control", "reminder", "information", "unknown"}:
            label = {"control": "Поручение", "reminder": "Напоминание", "information": "Информация", "unknown": "Требует уточнения"}[item["kind"]]
            lines.append(label + ": " + plain(item["title"]) + ". " + item["reason"])
    # Times alone are intentional availability constraints, not private records.
    occupied = sorted({(i["start"], i["end"]) for i in classified if i.get("private") is True
                       and (i["kind"] in {"meeting", "personal", "unknown"} or
                            (i["kind"]=="control" and i["responsibility"]!="other"))})
    if occupied:
        lines += ["", "Ограничения доступности:", *[f"{a} — {b}: занято." for a, b in occupied]]
    stats = report.get("statistics")
    if stats:
        for action in stats.get("actions", []):
            if action["event_id"] in public and action.get("private") is False:
                lines += ["", "Предлагается: " + plain(action["title"]),
                          action["old_start"] + " — " + action["old_end"] + " → " +
                          action.get("start", "отмена") + " — " + action.get("end", "без замены"),
                          "Требуется согласование участников."]
    if not report["complete"]:
        lines.append("Анализ неполный. Свободное время не подтверждено.")
    if stats and stats["complete"]:
        lines += ["", "Статистика по рабочим встречам · если принять рекомендации",
                  f"Завтра: по встречам {stats['days'][0]['meeting_minutes']:+d} мин; чисто {stats['days'][0]['net_minutes']:+d} мин.",
                  f"7 дней: по встречам {stats['meeting_minutes']:+d} мин; чисто {stats['net_minutes']:+d} мин.",
                  "Прогноз, не фактическая экономия. Личная статистика исключена."]
    else:
        lines.append("Статистика: итоговое высвобождение не определено.")
    body = "\n".join(lines)
    html = ('<!doctype html><html lang="ru"><meta charset="utf-8"><body style="font:16px/1.5 Arial,sans-serif">'
            '<h1 style="color:#653b92">Рабочие рекомендации</h1><p>' + '<br>'.join(escape(s) for s in lines) + '</p></body></html>')
    return body, html
