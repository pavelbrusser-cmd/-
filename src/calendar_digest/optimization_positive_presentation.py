"""Positive actions only; one summary, mobile cards and no zero-value appendix."""
from datetime import date, timedelta
from html import escape
from .optimization_presentation_v4 import duration, action_change, interval


def period(report):
    first = date.fromisoformat(report["first_day"])
    return first.strftime("%d.%m") + "–" + (first+timedelta(days=6)).strftime("%d.%m")


def subject(report):
    p = report["publication"]
    if p["mode"] == "incomplete":
        return "График: расчёт экономии недоступен"
    return "График " + period(report) + ": можно высвободить " + duration(p["plan"]["net_minutes"])


def view(report, external=False):
    p = report["publication"]
    actions = p["plan"]["actions"]
    if external:
        public = {c["event_id"] for c in report["classified"] if c.get("private") is False}
        # Fail closed instead of leaving a sum dependent on concealed actions.
        if any(a.get("private") or a["event_id"] not in public for a in actions):
            return "none", [], p["plan"]
    return p["mode"], actions, p["plan"]


def render_plan(report, *, forward_url=None, external=False):
    from .optimization import plain
    mode, actions, s = view(report, external)
    if mode == "none":
        return "", "", ""
    if mode == "incomplete":
        title = "Расчёт экономии недоступен"
        text = "Анализ неполный: недостаточно данных для обоснованного расчёта. Свободное время не подтверждено."
        return title+"\n"+text, _html(title, [], [text]), title+". "+text
    title = "График " + period(report) + " · МСК"
    cards, lines = [], [title]
    for a in actions:
        name = plain(a["title"], 100)
        change = action_change(a) + ". " + plain(a["reason"], 180)
        benefit = "Высвободится " + duration(a["week_net_minutes"]) + "."
        cards.append((name, change, benefit))
        lines += [name, change, benefit]
    tomorrow = s["days"][0]["net_minutes"]
    summary = "Потенциал при принятии этих предложений: "
    if tomorrow is not None and tomorrow > 0:
        summary += "завтра " + duration(tomorrow) + "; "
    summary += "за 7 дней " + duration(s["net_minutes"]) + "."
    foot = [summary]
    if tomorrow is not None and tomorrow > 0:
        foot.append("Завтра входит в итог за 7 дней.")
    windows = [w for d in s["days"] for w in d["changed_windows"]]
    if windows:
        w = windows[0]
        foot.append("Новое/увеличенное рабочее окно: " + interval(w["start"],w["end"]) + ".")
    foot.append("Предложения требуют согласования; календари не изменяются.")
    lines += foot
    if forward_url:
        lines.append("Отправить по почте: " + forward_url)
    first = actions[0]
    push = (title+". Предложений: "+str(len(actions))+".\nГлавное: "+plain(first["title"],65)+
            ". "+action_change(first)+".\n"+summary+" Подробности — в письме.")
    return "\n".join(lines), _html(title, cards, foot, forward_url), push


def _html(title, cards, foot, forward_url=None):
    result = ['<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><body style="font:16px/1.5 Arial;color:#252235"><main style="max-width:680px;margin:auto;padding:16px">',
              '<h1>'+escape(title)+'</h1>']
    for name, change, benefit in cards:
        result.append('<section style="border-left:4px solid #653b92;padding:8px 14px;margin:18px 0;background:#f7f4fa"><h2 style="font-size:18px">'+escape(name)+
                      '</h2><p>'+escape(change)+'</p><strong>'+escape(benefit)+'</strong></section>')
    result += ['<p>'+escape(line)+'</p>' for line in foot]
    if forward_url:
        result.append('<p><a style="display:inline-block;background:#653b92;color:white;padding:12px" href="'+escape(forward_url,quote=True)+'">Отправить по почте</a> · поле «Кому» пустое</p>')
    return ''.join(result)+'</main></body></html>'


def details(report, *, external=False):
    mode, actions, s = view(report, external)
    if mode != "positive":
        return "", ""
    lines = ["Проверка выбранных предложений · " + period(report)]
    for a in actions:
        lines += [a["title"], action_change(a), a["reason"],
                  "Номинальное сокращение: "+duration(a["nominal_minutes"])+"; работа взамен: "+duration(a["replacement_minutes"])+
                  "; дополнительная подготовка: "+duration(a["preparation_minutes"])+".",
                  "Реально высвобождается: "+duration(a["week_net_minutes"])+"."]
    lines.append("Эффект рассчитан совместно по выбранным действиям, с учётом другой занятости и перерывов. Пересечения и переносы не прибавляются к экономии.")
    return "\n".join(lines), _html(lines[0], [], lines[1:])
