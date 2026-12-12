"""Positive actions only; one summary, mobile cards and no zero-value appendix."""
from datetime import date, timedelta
from .optimization_presentation_v4 import duration, action_change, interval
from .report_email_layout import render_email


def period(report):
    first = date.fromisoformat(report["first_day"])
    return first.strftime("%d.%m") + "–" + (first+timedelta(days=6)).strftime("%d.%m")


def subject(report):
    p = report["publication"]
    if p["mode"] == "incomplete":
        return "График: расчёт экономии недоступен"
    # The bank profile preserves the Russian subject in the body. Keep the
    # total in the report itself, so that conversion does not repeat it.
    return "Рекомендации по графику · " + report['first_day']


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
    cards = []
    for number, a in enumerate(actions, 1):
        name = str(number)+'. '+plain(a["title"])
        rows = ['Действие: '+action_change(a)+'.',
                'Основание: '+plain(a['reason']),
                'Высвободится: '+duration(a['week_net_minutes'])+'.']
        costs = []
        if a['replacement_minutes'] > 0:
            costs.append('работа взамен '+duration(a['replacement_minutes']))
        if a['preparation_minutes'] > 0:
            costs.append('подготовка '+duration(a['preparation_minutes']))
        if costs:
            rows.append('Уже учтено в эффекте: '+', '.join(costs)+'.')
        if a['nominal_minutes'] != a['week_net_minutes']:
            rows.append('Сокращение встречи: '+duration(a['nominal_minutes'])+'; выше указан чистый эффект с учётом затрат и занятости.')
        cards.append((name, rows))
    tomorrow = s["days"][0]["net_minutes"]
    summary = "Потенциал при принятии этих предложений: "
    if tomorrow is not None and tomorrow > 0:
        summary += "завтра " + duration(tomorrow) + "; "
    summary += "за 7 дней " + duration(s["net_minutes"]) + "."
    days = [(None, [('Завтра · ' if d['date']==report['first_day'] else '')+
                    date.fromisoformat(d['date']).strftime('%d.%m')+' — '+duration(d['net_minutes'])])
            for d in s['days'] if d['net_minutes'] is not None and d['net_minutes'] > 0]
    foot = []
    windows = [w for d in s["days"] for w in d["changed_windows"]]
    if windows:
        w = windows[0]
        foot.append("Новое/увеличенное рабочее окно: " + interval(w["start"],w["end"]) + ".")
    foot.append("Предложения требуют согласования; календари не изменяются.")
    body, html = render_email('Оптимизация графика', period(report)+' · МСК',
        summary='Потенциал при принятии предложений: за 7 дней '+duration(s['net_minutes'])+'.',
        sections=[('Что изменить', cards), ('Когда высвободится время', days)],
        footer=foot, forward_url=forward_url)
    first = actions[0]
    push = (title+". Предложений: "+str(len(actions))+".\nГлавное: "+plain(first["title"],65)+
            ". "+action_change(first)+".\n"+summary+" Подробности — в письме.")
    return body, html, push


def _html(title, cards, foot, forward_url=None):
    return render_email(title, '', intro=foot, forward_url=forward_url)[1]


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
