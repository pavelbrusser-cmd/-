"""Owner-agreed source and responsibility rules, isolated from reminder delivery."""

from dataclasses import dataclass
import re

from .control_email_rules import normalize_email

OWNER = frozenset({"pavel.brusser@gazprombank.ru", "brusser@mail.ru", "pavel.brusser@gmail.com"})
SECRETARIES = frozenset({"pab@gazprombank.ru", "pabs@gazprombank.ru"})
SERVICE_ACCOUNTS = frozenset({"gpb.control@mail.ru", "infrastructure.gpb@mail.ru", "gpb.infrastructure.2.0@mail.ru"})
WORK_CALENDAR = "de75a6f0-e564-41b4-b341-65e25b725aa7"
CONTROL_CALENDAR = "7e9015d6-e0ce-4db8-9030-dfb4084f4707"
_PREFIX = re.compile(r"^\s*([А-ЯЁ]{2,3}(?:\s*[,;/]\s*[А-ЯЁ]{2,3})*)(?:\s*[.:–—-]\s*|\s+|$)")
_ROLE = re.compile(r"(?:ответственн(?:ый|ая|ые)|исполнител[ьи])\s*:\s*([^\n;]+)", re.I)
_EMAIL = re.compile(r"[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
_LETTERS = dict(zip("абвгдеёжзийклмнопрстуфхцчшщэюя", (
    "a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "e", "yu", "ya")))


@dataclass(frozen=True)
class Classification:
    kind: str
    responsibility: str = "none"
    executors: tuple[str, ...] = ()
    reason: str = ""
    private: bool = False
    provisional: bool = False
    offsite: bool = False

    @property
    def occupies(self):
        # A control/deadline is not a reservation of the owner's time, even if
        # the calendar uses DTSTART/DTEND. Explicit work blocks are personal.
        return self.kind in {"meeting", "personal", "travel", "unknown"}


def private(event):
    return event.source_id in {"icloud", "google"}


def _latin(value):
    return "".join(_LETTERS.get(c, c) for c in value.casefold())


def _initial(word):
    # A Cyrillic initial may occupy several Latin letters in an email name.
    return next((p for p in ("shch", "zh", "kh", "ts", "ch", "sh", "yu", "ya") if word.startswith(p)), word[:1])


def _aliases(address, name):
    """Existing display names and conventional name-based email spellings only.

    Candidates are matched against ALL attendees; collisions remain unknown.
    Never guess full names from a mailbox, or treat a matching code as an email.
    """
    result = set()
    words = re.findall(r"[А-ЯЁA-Za-z]+", name)
    if 2 <= len(words) <= 3:
        letters = [_latin(w[0]) for w in words]
        result.add("".join(letters))
        # Both Name Patronymic Surname and Surname Name Patronymic are used.
        if len(letters) == 3:
            result.update({letters[0] + letters[2], letters[1] + letters[0],
                           letters[1] + letters[2] + letters[0]})
    local = address.split("@")[0]
    parts = re.split(r"[._-]", local)
    if 2 <= len(parts) <= 3 and all(p.isalpha() for p in parts):
        result.add(_initial(parts[0]) + _initial(parts[-1]))
        if len(parts) == 3:
            result.add("".join(_initial(p) for p in parts))
    # Surname followed by two initials, e.g. murashovva, gaevskiyov.
    if (local.isalpha() and len(local) >= 7 and len(parts) == 1
            and re.search(r"(?:ov|ova|ev|eva|in|ina|skiy|sky|skii|vich|enko|ko)$", local[:-2])):
        result.update({local[-2] + local[0], local[-2:] + local[0]})
    return result


def responsibility(event):
    people = {email: name for email, name in event.attendees if normalize_email(email)}
    candidates = {email: _aliases(email, name) for email, name in people.items()
                  if email not in SERVICE_ACCOUNTS | SECRETARIES}
    prefix = _PREFIX.match(re.sub(r"^[^А-ЯЁA-Za-z0-9]+", "", event.title))
    designated = set()
    if prefix:
        for code in re.split(r"\s*[,;/]\s*", prefix[1]):
            matches = {email for email, aliases in candidates.items() if _latin(code) in aliases}
            if len(matches) != 1:
                return "unknown", (), "Обозначение исполнителя не сопоставлено однозначно с участником."
            designated.update(matches)
    explicit = set()
    for role in _ROLE.findall(event.description):
        addresses = {s.casefold() for s in _EMAIL.findall(role)}
        if addresses:
            if not addresses <= people.keys():
                return "unknown", (), "Исполнитель из описания отсутствует среди участников."
            explicit.update(addresses)
        else:
            words = re.findall(r"[А-ЯЁA-Za-z]+", role)
            codes = {_latin("".join(w[0] for w in words))} if 2 <= len(words) <= 3 else set()
            matches = {email for email, aliases in candidates.items()
                       if (people[email] and role.casefold().strip() == people[email].casefold().strip()) or codes & aliases}
            if role.casefold().strip() == "я":
                matches = people.keys() & OWNER
            if len(matches) != 1:
                return "unknown", (), "Исполнитель в описании требует уточнения."
            explicit.update(matches)
    if designated and explicit and designated != explicit:
        return "unknown", (), "Название и описание указывают разных исполнителей."
    designated = explicit or designated
    if designated:
        return ("owner" if designated & OWNER else "other"), tuple(sorted(designated)), "По тексту поручения и email участника."
    if not prefix and people.keys() & OWNER:
        return "owner", tuple(sorted(people.keys() & OWNER)), "Нет инициалов: поручение владельцу по согласованному правилу."
    return "unknown", (), "Нет инициалов, но личный адрес владельца не подтверждён среди участников."


def classify(event):
    labels = {str(c).casefold().strip() for c in event.analysis_categories}
    title = re.sub(r"^[^А-ЯЁA-Za-z0-9]+", "", event.title.strip())
    hidden = private(event)
    provisional = bool(re.search(r"(?<![^\W_])save(?![^\W_])", title, re.I))
    offsite = bool(re.search(r"(?<![^\W_])выезд(?![^\W_])", title, re.I))
    # Save/location are orthogonal markers, including before a reminder title.
    semantic_title = re.sub(r"^(?:(?:save|выезд)[\W_]*)+", "", title, flags=re.I)
    # Operational prefixes describe the record, even in a meeting calendar.
    # Conflicting explicit labels fail closed instead of creating fake meetings.
    marker = None
    if re.match(r"^(?:напоминание|напомнить)(?=$|[\W_])", semantic_title, re.I):
        marker = "reminder"
    elif re.match(r"^(?:поручение|контроль|срок сдачи)(?=$|[\W_])", semantic_title, re.I):
        marker = "control"
    elif re.match(r"^(?:подготовить|организовать|забронировать|проверить бронь|оформить пропуск)(?=$|[\W_])", semantic_title, re.I):
        marker = "information"
    elif re.match(r"^(?:повестка|бронирование|подготовка|организация)(?=$|[\W_])", semantic_title, re.I):
        marker = "unknown"
    if marker == "information" and event.source_id == "mailru_2" and event.calendar_id == CONTROL_CALENDAR:
        marker = "control"
    kinds = set()
    for kind, values in {
        "meeting": {"meeting", "встреча", "совещание"},
        "control": {"task", "control", "поручение", "контроль"},
        "reminder": {"reminder", "напоминание"},
        "information": {"information", "информация"},
        "personal": {"personal", "личное", "занято", "work_block", "личная работа"},
        "travel": {"travel", "дорога", "выезд"},
    }.items():
        if labels & values:
            kinds.add(kind)
    if kinds == {"personal", "control"}:
        kinds = {"personal"}  # Explicit reserved work, rather than a due date.
    if len(kinds) > 1:
        return Classification("unknown", reason="Противоречивые типы записи.", private=hidden)
    kind = next(iter(kinds), None)
    if marker and kind != "personal":
        kind = marker if kind in {None, marker, "meeting"} else "unknown"
    if kind is None:
        if re.match(r"^(?:личная работа|блок работы)(?=$|[\W_])", title, re.I):
            kind = "personal"
        elif re.match(r"^(?:напоминание|напомнить)(?=$|[\W_])", title, re.I):
            kind = "reminder"
        elif re.match(r"^(?:коперник\s+)?(?:фитнес|тренировка|массаж|баня|отпуск|приём у врача|прием у врача)(?=$|[\W_])", title, re.I):
            kind = "personal"
        elif re.match(r"^(?:выезд|дорога|переезд|перел[её]т|командировка)(?=$|[\W_])", title, re.I):
            if offsite and re.search(r"\b(?:встреча|совещание|переговоры|заседание|деловой завтрак|завтрак)\b", title, re.I):
                kind = "meeting"
            elif re.match(r"^выезд\s*[.)_:—–-]*\s*$", title, re.I) or not offsite:
                kind = "travel"
            else:
                kind = "unknown"  # An offsite event is not automatically driving.
        elif re.match(r"^(?:поручение|контроль|срок сдачи)\b", title, re.I):
            kind = "control"
        elif (event.source_id == "mailru_2" and event.account_email.casefold() == "gpb.control@mail.ru"
              and event.calendar_id == CONTROL_CALENDAR):
            kind = "control"
        elif (event.source_id == "mailru_1" and event.account_email.casefold() == "infrastructure.gpb@mail.ru"
              and event.calendar_id == WORK_CALENDAR):
            kind = ("meeting" if re.search(r"\b(?:встреча|совещание|переговоры|созвон|видеоконференция|заседание|комитет|конференция|совет директоров|деловой завтрак|обсуждение)\b|^(?:ОС|РКС)\b", title, re.I)
                    else "unknown")
        elif re.search(r"\b(?:встреча|совещание|переговоры|созвон|видеоконференция)\b", title, re.I):
            kind = "meeting"
        elif re.match(r"^(?:командировка|отпуск|личное|приём у врача|прием у врача)\b", title, re.I):
            kind = "personal"
        else:
            kind = "unknown"
    if kind == "control":
        role, executors, reason = responsibility(event)
        return Classification(kind, role, executors, reason, hidden)
    return Classification(kind, reason="Тип записи требует уточнения." if kind == "unknown" else "",
                          private=hidden, provisional=provisional, offsite=offsite)


def working_meeting(event, classification=None):
    c = classification or classify(event)
    return c.kind == "meeting" and event.source_id in {"mailru_1", "mailru_2", "mailru_3"} and not event.all_day
