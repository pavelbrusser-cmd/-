# Вечерние рекомендации

## Обновление от 3 декабря 2026

Владелец согласовал новые формы и реализацию статистики. Горизонт повторно
подтверждён: семь календарных дней с завтра, главный акцент на завтра.
Примеры и полный контракт: [формат и статистика](proposals/evening-report-v2-2026-12-03.md).

Анализ различает рабочие встречи, личные события, контрольные поручения,
напоминания и информационные даты. Основная статистика считает только рабочие
встречи Mail.ru. Окна и пересечения отдельно учитывают все известные личные
обязательства. Чужие поручения не занимают время владельца.

Исполнитель поручения определяется по обозначению в названии/описании и email
участника. Если инициалов нет, применяется согласованное правило личного
поручения с проверкой личного адреса. Личный адрес владельца —
`pavel.brusser@gazprombank.ru`; `pab@gazprombank.ru` и `pabs@gazprombank.ru`
обозначают секретарей. Само присутствие владельца в ATTENDEE служит синхронизации,
не личному исполнению. Неоднозначности не разрешаются догадками. Новых
обязательных полей календаря нет; действующие внешние письма не меняются.

Статистика хранится в одном отчёте schema=2 и показывает исходный/виртуальный
сценарий, сокращение встреч и чистый эффект после новой замещающей работы,
ежедневные значения, плотность встреч, длинные окна, пересечения и короткие
перерывы. Буферы не считаются фактически затраченным временем. Перенос между
днями не даёт мнимой недельной экономии; вынос за горизонт явно отмечается и не
кредитуется. Принятие и наблюдаемое изменение пока имеют статус «нет данных»;
накопленная фактическая экономия не заявляется.

Автоматический планировщик сценария предлагает ограниченное число конкретных
переносов, уменьшающих пересечения/нарушения перерыва, и сокращения/письменные
замены только при явно указанной в описании допустимой длительности. Например,
«Можно сократить встречу до 30 мин» или «Можно заменить встречу письменным
результатом за 20 мин». Это поддерживаемые естественные формулировки, не новые
обязательные поля. Произвольные проценты сокращения не выдумываются. Когда
длительность/тип/исполнитель/совместимость неизвестны, итог не определён.

Все iCloud и Google данные считаются личными независимо от цвета календаря.
Владелец получает полный отчёт. Кнопка теперь показывает и отправляет **рабочую
версию того же сохранённого отчёта** любому явно введённому получателю: без
личных названий, описаний, участников, источников, истории и личной статистики;
ограничения времени отображаются как «занято». Получатель по-прежнему пустой,
отправитель — существующий Яндекс. GET ничего не отправляет. Квитанции и
исторический канал `forward` сохраняются; адреса pab/pabs автоматически не
переписываются. Старые отчёты без provenance не пересылают свободный текст.

В обоих каналах статистика завершает отчёт. Push резервирует место для неё
перед сокращением текста рекомендаций. Рабочая пересылка не раскрывает
полную личную статистику. Заметки и VTODO в сбор VEVENT автоматически не
добавляются; неопределённые обязательства не превращаются в свободное время.


Форматы push и подробного письма согласованы владельцем 2 декабря 2026 года.
Используем эти формы; дальнейшие изменения оформления — по отдельной просьбе.
Позднее 2 декабря владелец попросил заменить фиксированный адрес ручной отправки
пустым полем «Кому». Кнопка теперь называется «Отправить по почте».
Согласование формы не означает проверки реальной доставки или включения расписания.

Новый режим по умолчанию выключен: `OPTIMIZATION_ENABLED=false`.
В этой реализации производственные переменные, `render.yaml` и действующие
расписания не меняются. Включение — после согласования форм, просмотра реального
отчёта и проверки получения обоих каналов.

## Расписание и анализ

- Ежедневно, включая выходные: подготовка с 18:40, доставка с 19:00 МСК.
- По согласованию владельца от 2 декабря 2026 года одна задача подготовки
  может работать до 20 минут. При приближении 19:20 лимит сокращается до этой
  границы, чтобы сохранить резервное окно доставки до 19:30.
- Повторные попытки — до 19:30, без отправки пропущенного отчёта на следующий день.
- В 19:20 при отсутствии свежего полного результата сохраняется сообщение о
  неполном анализе. Оставшиеся десять минут отведены доставке этого сообщения.
- Полнота проверяется для всех действующих источников: iCloud, трёх Mail.ru,
  подключённого Google и включённых дней рождения из контактов.
- Анализируются семь календарных дней начиная с завтра. Завтрашние рекомендации
  стоят первыми; всего до пяти, в push — до трёх.
- Записи каждой серии разбираются один раз для всех семи дней; проверенные
  правила выбора событий по отдельным дням и сравнения переносов сохраняются.
  Неизменившиеся записи предыдущего снимка не разбираются повторно; отличающаяся
  история по-прежнему проверяется для определения переносов.
- Чтение и обновление снимка рекомендаций разделяют один временный кэш
  компактных метаданных исходного ICS. Изменённые записи проверяются заново;
  кэш не сохраняется между запусками. Правила снимков обычного дайджеста прежние.
- Рабочие окна: пн–пт 09:00–19:00 МСК, от 60 минут, с отступами 15 минут
  от соседних событий. Пересечения проверяются в любое время суток и в выходные.
- Отменённые, отклонённые и явно прозрачные события не занимают время.
  Предварительные приглашения и неизвестное участие занимают время.
- Неизвестная длительность, предполагаемый часовой пояс, противоречивые версии
  или неполный сбор исключают утверждения о свободном времени.
- События на весь день блокируют день, кроме явных категорий/календарей дней
  рождения и праздников. Одного названия для освобождения дня недостаточно.
  Встреча по случаю дня рождения с заданным временем продолжает занимать время.
- Занятость считается объединением интервалов. Копии с одинаковыми UID,
  экземпляром, названием, организатором и интервалом объединяются. Расходящиеся
  интервалы копий исключают выводы о свободных окнах.
- Явная важность берётся из iCalendar `PRIORITY` (1–4 высокая, 0 не задана).
  Важность внешних контрольных писем не становится важностью задания.
  Срочность определяется датой, возможность переноса не предполагается.
- Контрольные сроки требуют проверки готовности. Без трудоёмкости и явной связи
  с блоком подготовки нельзя утверждать, что конкретного окна достаточно.

Это только рекомендации. Новый код не изменяет календари, приглашения или
расписания напоминаний; Google сохраняет доступ только на чтение.

## Отчёт и доставка

Один отчёт сохраняется в `DIGEST_STATE_DIR/optimization/reports.sqlite3`.
Его содержимое фиксируется до первой доставки; письмо и push используют один
SHA-256 отчёта. Письмо направляется только на `brusser@mail.ru` через существующий
SMTP, push — через существующий Pushover с обязательным шифрованием.

Состояния каналов независимы: `pending`, `sending`, `submitting`, `accepted`,
`retry`, `failed`, `uncertain`. Безопасный временный отказ повторяется через
пять минут. После потери ответа или перезапуска во время передачи состояние
становится `uncertain`, автоматического повтора нет. `accepted` означает приём
сервером, а не подтверждение получения адресатом или расшифровки на iPhone.
Не удаляйте журнал для повторной отправки: он обеспечивает защиту от дублей.

Сбор использует общий замок календарных операций. Кэш и история переносов
рекомендаций находятся в собственном каталоге; история основного дайджеста,
очереди push и внешних писем остаются прежними. До первого снимка прошлые переносы
неизвестны. Свежесть измеряется от начала сбора: не более пяти минут перед
фиксацией полного отчёта. Повтор отдельного канала использует уже фиксированный
отчёт, чтобы содержание каналов не расходилось.

## Оформление push

Три маркера в зашифрованном заголовке:

| Категория | Пример заголовка |
|---|---|
| Дни рождения | 🟡 День рождения · за 1 день |
| Встречи, события и поручения | 🔵 Событие Google · за 1 час |
| Рекомендации | 🟣 Рекомендации по графику |

Цвет относится к символу, а не ко всему баннеру. Pushover удаляет HTML-оформление
из мобильных уведомлений; точный вид emoji зависит от устройства.
Приоритет, звук, правила времени и идентификаторы очередей не меняются.
Источник: [официальный API Pushover](https://pushover.net/api#html).

## Кнопка отправки на рабочую почту

В письме — кнопка «Отправить по почте», в push — зашифрованные
`url` и `url_title` с такой же подписью. Обе ведут на один сохранённый отчёт.
Страница открывается с пустым полем «Кому». Владелец вводит один полный email
и нажимает «Отправить». Получатель берётся только из явного POST формы, не из
URL и не из настроек. Списки адресов, имена и инъекции заголовков отклоняются.

Страница `/recommendations/<token>` требует существующий пароль сервиса,
показывает полный отчёт, реальный `SMTP_USERNAME` и поле получателя. Отправка происходит
только после явного POST с проверкой CSRF, через существующий SMTP Яндекса.
Открытие ссылки, предпросмотр почтовым клиентом или GET ничего не отправляют.
Стандартные параметры сервиса — `DIGEST_PUBLIC_URL` (либо `RENDER_EXTERNAL_URL`),
`DIGEST_ACTION_SECRET`, `DIGEST_WEB_PASSWORD` — используются без изменения.

Ссылка действует семь дней, связана с хешем конкретного отчёта. Ручная отправка
имеет отдельную квитанцию для каждой пары «отчёт + получатель»: успех или
неопределённый результат блокирует дубли с обеих кнопок этому получателю.
Можно явно отправить тот же отчёт на другой введённый адрес. Старые квитанции
фиксированного адреса сохраняют защиту от дублей. Временный отказ допускает только ручной повтор через пять
минут; вечерний планировщик никогда не отправляет на рабочую почту сам.
В пересылаемое письмо не включается приватная кнопка отправки.

## Проверка до включения

Команды выполняются в окружении с действующими защищёнными настройками. Они не
включают расписание и не изменяют календари.

1. Создать предпросмотр без доставки:

   ```sh
   calendar-digest preview-optimization --directory /var/data
   ```

   Результат содержит ID и приватные файлы HTML, текста, push и JSON. Убедитесь,
   что данные полны, формы согласованы и `forward_button_ready=true`.
   Без настроенного публичного URL и секрета локальный предпросмотр возможен,
   но кнопка не готова; реальная доставка без её настройки не выполняется.

2. Только после просмотра выполнить явную тестовую доставку **того же отчёта**:

   ```sh
   calendar-digest send-optimization-test --directory /var/data \
     --report-id preview-ХЕШ_ИЗ_ПРЕДПРОСМОТРА --acknowledge-preview
   ```

   Повтор этой команды не дублирует принятый канал. Код выхода 0 означает,
   что оба сервера приняли сообщения. Тест использует отдельный журнал ключей
   и не расходует ежедневную отправку. Функция остаётся выключенной.

3. Проверить получение письма и расшифровку push, внешний вид цветных маркеров
   и обе кнопки. Открытие страницы безопасно; кнопка на самой странице отправит
   реальное письмо на введённый владельцем адрес от показанного ящика Яндекса.

4. Посмотреть ежедневное состояние:

   ```sh
   calendar-digest optimization-status --directory /var/data
   ```

Только после этих проверок можно отдельно разрешить `OPTIMIZATION_ENABLED=true`
и перезапустить сервис. Остальные переключатели сохраняются. В рамках текущей
разработки эта настройка не меняется.

## Локальные проверки

```sh
.venv/bin/python -m unittest discover -s tests -p 'test_optimization*.py'
.venv/bin/python -m unittest discover -s tests -p 'test_push_style.py'
TMPDIR=/private/tmp .venv/bin/python -m unittest discover -s tests
```

На данном Mac установка setgid (`chmod 2775`) в тестовом временном каталоге
возвращает `0775`. Семь существовавших проверок сохранения setgid воспроизводимо
падают и на исходном HEAD. При запуске на macOS канонический `TMPDIR` также
исключает различие `/var/...` и `/private/var/...` в проверках путей.

## Decision report (schema 3, approved 2026-12-04)

The owner-approved presentation has five blocks: tomorrow's result and decisions,
concrete changes, seven daily rows, up to three prioritized questions, and a
permanent statistics table. The push contains up to two actions and a protected
statistical footer. Birthdays, unrelated tasks, participant mailboxes and change
history remain report data and do not fill the optimization message.

`optimization_plan` builds one virtual scenario. It separates meeting accounting
from availability: unknown private intervals block those intervals, deadlines
without effort block their whole day, and assumed zones or incomplete sources
block all free-time claims. Independent meeting effects remain visible with
explicit coverage. Remaining conflicts are reported rather than erasing other
metrics. Partial effects are neither complete totals nor guaranteed lower bounds.
All interval unions, replacement-work deductions and daily transfers are still
computed once; out-of-horizon moves receive no saving credit.

Besides explicit duration alternatives, recurring/status/conflicting meetings
can receive a conditional duration proposal. The proposal does not assert an
existing permission or an adequate agenda. Its conditions require agreement,
existing materials and no additional uncounted preparation. Explicitly important,
formal and non-shortenable meetings are protected. New times use conservatively
verified owner windows; attendee availability is never inferred. At most three
changes concern tomorrow and two concern other days; speculative changes with
neither time benefit nor risk reduction are omitted. Search is bounded.

Calendar membership alone does not turn fitness or travel into a meeting.
Explicit categories take precedence. Mixed travel/meeting titles remain
unresolved until separated; they are not optimized as independent meetings.
No automatic calendar edits, new delivery channel, recipient default or schedule
change is introduced. Schema 1/2 saved reports retain their existing renderers.
Owner and working presentations consume the same saved schema-3 report; the
working view uses source provenance to omit private titles/questions and private
availability statistics. The recipient form remains blank.

Validation includes the approved 105-minute gross / 85-minute net example,
localized unknown intervals, missing sources, residual conflicts, unknown
replacement work, overlapping effects, action quotas, private forwarding,
legacy rendering and bounded/escaped push/HTML. Actual delivery still needs its
existing independent journal receipts; tests are not evidence of human receipt.

## Approved secretary workflow — 4 December 2026 (schema 4)

The owner approved all five requests and then narrowed external automation:
**only the Friday reminder summary is automatic to secretaries**. SMTP remains
`telegrampb@yandex.ru` (the subsequently mentioned `pb` was corrected by the
owner), To `pabs@gazprombank.ru`, Cc `brusser@mail.ru`. Every new dispatch includes
the owner's existing encrypted Pushover. Ordinary digest, birthday/control push
and participant-email rules are unchanged.

- Available windows start at 30 minutes after the existing 15-minute buffers;
  30–59 and >=60 minute groups are disjoint. Weekday 09–19 bounds, source failure
  conservatism and the seven-calendar-day horizon remain unchanged.
- Classified controls/deadlines do not reserve time, including owner and
  ambiguous executor controls. Responsibility remains metadata. Explicit
  `work_block` / `личная работа` or a `Личная работа` / `Блок работы` title reserves
  personal time separately. An unknown event type still blocks availability.
- Public work-source `Save` / `Save the date` markers produce a dedicated list,
  even for ACCEPTED invitations. `Выезд` produces tomorrow's preparation list:
  booking, pass, address/contact and transport remain checks, not claims.
- Daily recommendations still go automatically **to the owner only** at 19:00.
  Morning trip preparation goes to the owner at 09:00 on the preceding calendar
  day; an empty complete list is skipped. Both have a private forwarding button.
- Friday 15:00: public work reminders for Saturday–next Friday plus remaining
  Friday entries. No private iCloud/Google data. A complete empty list is stated;
  incomplete collection produces a limitation notice, never a false empty list.

Preparation windows are 08:40/14:40 (Friday only), send 09:00/15:00, fallback
+20 minutes, cutoff +30 minutes. Jobs have the existing bounded 20-minute budget
and calendar lock. No past-day catch-up. The existing enabled optimization
scheduler handles all three kinds; no duplicate desktop automation is created.

Owner-authenticated POST to pabs sends a working copy, Cc owner and push. Merely
opening the blank-recipient page sends nothing. Recipient-specific receipts
protect the main envelope, copy and push independently. SMTP copies have the
same MIME, To/Cc headers, Message-ID and report digest. Ambiguous submissions
are never automatically retried. Private forwarding capabilities are never
included in the shared email or Friday push. Other manually entered recipients
keep the existing manual-forwarding contract.

Schema-3 frozen reports retain `optimization_presentation_v3`; prior schemas and
receipts are preserved. `preview-optimization --kind daily|trips|weekly` writes
private previews without delivery. Friday previews include today plus seven days
in one bounded parse. No new external mail is sent by preview or tests.

## Краткий отчёт и реальное свободное время — 6 декабря 2026 (schema 5)

Согласовано владельцем 6 декабря после аудита отчёта daily-2026-12-04.
Основное письмо: результат завтра/7 дней, не более трёх действий с временем
до/после и условиями, статистика до четырёх строк. Save и выезды — отдельная
организационная строка. Полный расчёт, плотность, охват, условия, окна до/после
и операционные списки находятся во вложении `schedule-details.html`.
Push использует тот же сценарий и показывает главный результат и действие.

Правила расчёта:

- Номинальное сокращение конкретной встречи (`nominal_minutes`) отдельно от
  прироста незанятых минут (`net_minutes`). Последний вычисляется по объединению
  всех занятых интервалов владельца с 15-минутными буферами, с вычетом работы
  взамен и дополнительной подготовки. Перекрытия учитываются один раз.
- ОС ААМ 09:30–11:00 → 10:30 при Совете директоров 10:30–13:00:
  встреча короче на 30 минут, пересечение меньше на 30, **свободно 0 минут**.
- Все переносы сначала применяются к базовому сценарию. Их вклад в недельную
  экономию всегда нулевой; изменения доступности по дням сохраняются отдельно
  в `redistribution`. Сокращения/замены оцениваются совместно на этой базе.
  Вынос встречи за горизонт не становится экономией.
- Неизвестная подготовка — `None`, не ноль. Явная оценка подготовки вычитается;
  пока для неё не определён слот, новые окна этого дня не обещаются.
  Неизвестная запись отменяет оценку только затронутого ею изменения;
  непрочитанный источник отменяет общий расчёт свободного времени.
- Новые/увеличенные окна 30–59 / >=60 минут, уменьшение пересечений и коротких
  перерывов — самостоятельные показатели, не слагаемые экономии.
- Нет шаблонных сокращений по названию или повторяемости встречи. Используются
  явно заданные варианты длительности/работы взамен; остальные решения требуют
  уточнения. Одно действие на встречу, максимум три на основной сценарий.

Классификация проверяется до расчётов. Название рабочего календаря само по себе
не доказывает, что запись является встречей. Явные «Напоминание», «Контроль»,
«Организовать встречу», «Подготовить повестку» не занимают время как совещания.
«Повестка встречи», «Бронирование» без уточнения — неоднозначные записи,
консервативно ограничивающие доступность. Явный личный блок работы остаётся
занятостью, но не встречей. Save и Выезд — независимые признаки. Save резервирует
время, но не оптимизируется до уточнения. «Выезд. Заседание Совета директоров»
и «(ВЫЕЗД) Деловой завтрак» — встречи; длительность дороги не выдумывается.

Старые замороженные schema-4 отчёты используют сохранённый renderer
`optimization_presentation_v4.py`. Новые email, push и ручная пересылка берут
один сохранённый schema-5 отчёт; независимые квитанции/дедупликация сохранены.
Рабочая копия и её вложение исключают личные подробности. Кнопка пересылки
с пустым полем «Кому», отправитель, расписания и согласования не меняются.
Пятничная сводка остаётся единственной автоматической рассылкой секретарям.
Календари не изменяются.

Проверки: `tests/test_optimization_v5.py` (реальное пересечение из аудита,
напоминания с маркерами Save/Выезд, личная занятость, неизвестные данные,
подготовка, работа взамен, переносы, MIME-вложение, приватность, старый renderer),
а также регрессия всего проекта. Предпросмотр v5 дополнительно сохраняет
`*-details.html`; это локальный файл, а не публикация или отправка письма.
