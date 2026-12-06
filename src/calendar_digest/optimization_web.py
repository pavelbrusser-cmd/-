"""Authenticated, CSRF-protected manual forwarding; GET never sends mail."""

from datetime import datetime, timezone
import hashlib
import hmac
from pathlib import Path
import secrets
import time

from flask import redirect, render_template_string, request, session

from .calendar_operation_lock import CalendarBusy
from .optimization import render
from .optimization_working_copy import render_working
from .optimization_forward import forward, read_link, settings, normalize_recipient, receipt_channel
from .optimization_store import OptimizationError, store
from .smtp_delivery import SMTPDeliveryError

TEMPLATE = '''<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Отправить рекомендации</title>
<style>body{background:#f5f2f8;color:#292333;font:16px/1.5 system-ui;margin:0}main{max-width:760px;margin:24px auto;padding:24px;background:white;border-top:6px solid #653b92}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}button{background:#653b92;color:white;border:0;border-radius:8px;padding:14px;font:inherit;cursor:pointer}input{font:inherit;padding:12px;max-width:90%}input[type=email]{display:block;box-sizing:border-box;width:100%;max-width:100%;margin-top:6px}button:focus-visible,input:focus-visible{outline:3px solid #dfaa00;outline-offset:3px}.note{padding:16px;background:#eee7f5}label{display:block;margin:12px 0}</style></head>
<body><main><h1>Отправить рекомендации</h1>{% if message %}<p class="note" role="status">{{ message }}</p>{% endif %}
{% if login %}<p>Войдите с существующим паролем сервиса календаря.</p><form method="post">
<input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="operation" value="login">
<label>Пароль сервиса <input type="password" name="password" autocomplete="current-password" maxlength="256" required></label>
<button type="submit">Войти</button></form>{% endif %}
{% if body %}<p>От: <strong>{{ sender }}</strong></p>
<p>Введите email получателя. Будет отправлена рабочая версия ниже: личные подробности исключены, ограничения времени обозначены «занято».</p>
<p>Для pabs@gazprombank.ru письмо отправится с копией brusser@mail.ru и push владельцу. Отправка начинается только после нажатия «Отправить».</p>
<form method="post"><input type="hidden" name="csrf" value="{{ csrf }}">
<input type="hidden" name="operation" value="forward"><input type="hidden" name="sender" value="{{ sender }}">
<label>Кому <input type="email" name="recipient" placeholder="Введите email получателя" autocomplete="off" maxlength="254" required></label>
<button type="submit">Отправить</button></form><pre>{{ body }}</pre>{% if attachment %}<details><summary>Вложение: подробный расчёт</summary><pre>{{ attachment }}</pre></details>{% endif %}{% endif %}
</main></body></html>'''

MESSAGES = {
    "accepted": "Почтовый сервер Яндекса принял письмо. Повторная отправка этого отчёта этому получателю заблокирована.",
    "uncertain": "Результат отправки неизвестен. Письмо могло быть принято; повтор заблокирован.",
    "submitting": "Отправка началась. Не повторяйте её до проверки результата.",
    "sending": "Подключение к почтовому серверу началось. Обновите страницу для проверки результата.",
    "retry": "Письмо не принято. Через пять минут можно повторить отправку этой кнопкой.",
    "failed": "Письмо отклонено. Проверьте настройки SMTP; автоматического повтора нет.",
}


def register_optimization(app, *, attempts, attempts_lock, password_digest):
    def page(status=200, **values):
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        return render_template_string(TEMPLATE, csrf=session["csrf"], **values), status

    @app.route("/recommendations/<token>", methods=["GET", "POST"])
    def recommendation_forward(token):
        if request.method == "POST":
            csrf = request.form.get("csrf", "")
            if not csrf or not hmac.compare_digest(csrf, session.get("csrf", "")):
                return page(400, message="Не удалось проверить форму. Откройте ссылку заново.")
        if not session.get("owner"):
            if request.method == "POST" and request.form.get("operation") == "login":
                with attempts_lock:
                    now = time.monotonic()
                    attempts[:] = [moment for moment in attempts if now - moment < 60]
                    limited = len(attempts) >= 10
                    if not limited:
                        attempts.append(now)
                if limited:
                    return page(429, login=True, message="Слишком много попыток. Подождите минуту.")
                supplied = hashlib.sha256(request.form.get("password", "").encode()).digest()
                if hmac.compare_digest(password_digest, supplied):
                    session.clear()
                    session.update(owner=True, csrf=secrets.token_urlsafe(32))
                    session.permanent = True
                    return redirect(request.path, code=303)
                return page(401, login=True, message="Пароль не подошёл.")
            return page(login=True)
        try:
            clock = app.config.get("OPTIMIZATION_CLOCK", lambda: datetime.now(timezone.utc))
            with store(Path(app.config["STATE_DIR"])) as journal:
                link, saved = read_link(journal, token, now=clock(), secret=app.config["SECRET_KEY"])
                account = settings()
                body, _ = render_working(saved["report"])
                attachment = None
                if saved["report"].get("schema",0)>=5 and not saved["report"].get("notice_kind"):
                    from .optimization_concise import details
                    attachment = details(saved["report"], external=True)[0]
                # The namespace lock excludes any live sender. Recover only
                # interrupted receipts; opening the page never dispatches mail.
                journal.recover(link["key"])
                if request.method == "POST":
                    if request.form.get("operation") != "forward":
                        return page(400, message="Неизвестное действие формы.")
                    try:
                        recipient = normalize_recipient(request.form.get("recipient", ""))
                        state = forward(journal, token, clock=clock, secret=app.config["SECRET_KEY"],
                                        expected_sender=request.form.get("sender", ""), recipient=recipient)
                    except OptimizationError as error:
                        return page(400, body=body, attachment=attachment, sender=account.username, message=str(error))
                    session["optimization_feedback"] = dict(key=link["key"], recipient=recipient, state=state)
                    return redirect(request.path, code=303)
                feedback = session.get("optimization_feedback", {})
                message = None
                if feedback.get("key") == link["key"]:
                    recipient = feedback["recipient"]
                    receipt = journal.receipts(link["key"]).get(receipt_channel(recipient), {})
                    state = receipt.get("state", feedback.get("state"))
                    if saved["report"].get("schema",0)>=4 and recipient.casefold()=="pabs@gazprombank.ru":
                        from .secretary_automation import shared_state
                        state=shared_state(journal,link["key"],receipt_channel(recipient))
                    message = "Получатель: " + recipient + ". " + MESSAGES.get(state, "")
                    if saved["report"].get("schema",0)>=4 and recipient.casefold()=="pabs@gazprombank.ru":
                        from .secretary_automation import channels
                        states=[journal.receipts(link["key"]).get(c,{}).get("state","pending") for c in channels(receipt_channel(recipient))]
                        labels={"accepted":"принято сервером","retry":"ожидает повторной попытки","failed":"ошибка",
                                "uncertain":"результат неизвестен, повтор заблокирован","pending":"ожидает отправки"}
                        message="; ".join(name+": "+labels.get(value,"отправляется") for name,value in zip(("Письмо секретарям","Копия владельцу","Push"),states))
                return page(body=body, attachment=attachment, sender=account.username, message=message)
        except CalendarBusy:
            return page(409, message="Отчёт сейчас обрабатывается. Повторите открытие страницы немного позже.")
        except (OptimizationError, SMTPDeliveryError) as error:
            return page(400, message=str(error))
        except Exception:
            return page(503, message="Не удалось проверить результат отправки. Повтор без проверки журнала запрещён.")
