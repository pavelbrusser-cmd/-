"""One audible notification for the Moscow 09:00 slot, across producers.

Frozen parts retain every input character and each action URL. The common
private outbox owns submission receipts; source journals may reconcile later.
Only proven rejections can release the sound reservation. An interrupted or
ambiguous HTTP request is never replayed, nor does it permit another sound.
"""

from contextlib import contextmanager
from datetime import datetime, time
import os
from pathlib import Path
import sqlite3

from .calendar_operation_lock import calendar_operation_lock
from .push_queue import _private_open, _same_file
from .push_timing import MOSCOW
from .push_transport import PushError, PushUncertain, send_notification


def slot(value):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("An aware notification time is required")
    value = value.astimezone(MOSCOW)
    return value.date().isoformat() if value.time() == time(9) else None


def in_window(day, now):
    now = now.astimezone(MOSCOW)
    return now.date().isoformat() == day and time(9) <= now.time() < time(9, 30)


@contextmanager
def outbox(directory):
    root = Path(directory) / "morning-push"
    with calendar_operation_lock(root):
        directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptor = connection = None
        try:
            os.fchmod(directory_fd, 0o700)
            descriptor = _private_open("outbox.sqlite3", directory_fd)
            # Validate any persistent SQLite sidecars before SQLite opens them.
            for suffix in ("-journal", "-wal", "-shm"):
                if os.path.lexists(root / ("outbox.sqlite3" + suffix)):
                    fd = _private_open("outbox.sqlite3" + suffix, directory_fd)
                    os.close(fd)
            connection = sqlite3.connect(root / "outbox.sqlite3")
            _same_file("outbox.sqlite3", descriptor, directory_fd)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.executescript('''
                CREATE TABLE IF NOT EXISTS days (
                    day TEXT PRIMARY KEY, audible_part INTEGER);
                CREATE TABLE IF NOT EXISTS items (
                    identity TEXT PRIMARY KEY, day TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS parts (
                    id INTEGER PRIMARY KEY, day TEXT NOT NULL,
                    title TEXT NOT NULL, message TEXT NOT NULL,
                    url TEXT, url_title TEXT, state TEXT NOT NULL,
                    retry_at REAL, attempts INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS members (
                    identity TEXT NOT NULL, part INTEGER NOT NULL,
                    PRIMARY KEY(identity,part));
            ''')
            with connection:
                connection.execute("UPDATE parts SET state='uncertain' WHERE state='sending'")
            os.fsync(descriptor)
            os.fsync(directory_fd)
            yield connection
        finally:
            if connection is not None:
                connection.close()
            if descriptor is not None:
                os.close(descriptor)
            os.close(directory_fd)


def enqueue(db, day, entries):
    """Pack new items atomically, retaining separate buttons when necessary.

    Identity is the original reminder identity, not its changing presentation.
    An already registered item cannot be replayed after a source-journal crash.
    """
    chunks = []
    known = set()
    for entry in entries:
        identity = entry["id"]
        if identity in known or db.execute("SELECT 1 FROM items WHERE identity=?", (identity,)).fetchone():
            continue
        known.add(identity)
        text = entry["title"] + "\n" + entry["message"]
        url, label = entry.get("url"), entry.get("url_title")
        # Split an exceptionally long item losslessly; most items stay intact.
        pieces = [text[n:n + 1024] for n in range(0, len(text), 1024)]
        for piece in pieces:
            if (chunks and chunks[-1]["url"] == url and chunks[-1]["url_title"] == label
                    and len(chunks[-1]["message"]) + 2 + len(piece) <= 1024):
                chunks[-1]["message"] += "\n\n" + piece
                chunks[-1]["ids"].add(identity)
            else:
                chunks.append(dict(message=piece, url=url, url_title=label, ids={identity}))
    with db:
        db.execute("INSERT OR IGNORE INTO days(day) VALUES (?)", (day,))
        offset = db.execute("SELECT COUNT(*) FROM parts WHERE day=?", (day,)).fetchone()[0]
        for identity in known:
            db.execute("INSERT INTO items VALUES (?,?)", (identity, day))
        for number, chunk in enumerate(chunks, start=1):
            title = f"Утро · 09:00 МСК · {day} · часть {offset + number}"
            part = db.execute("INSERT INTO parts(day,title,message,url,url_title,state) "
                              "VALUES (?,?,?,?,?,'pending')",
                              (day, title, chunk["message"], chunk["url"], chunk["url_title"])).lastrowid
            db.executemany("INSERT INTO members VALUES (?,?)", [(identity, part) for identity in chunk["ids"]])


def states(db, day):
    result = {}
    for row in db.execute("SELECT items.identity,parts.state FROM items JOIN members USING(identity) "
                          "JOIN parts ON parts.id=members.part WHERE items.day=?", (day,)):
        result.setdefault(row[0], []).append(row[1])
    return {identity: ("accepted" if all(s == "accepted" for s in values) else
                       "uncertain" if "uncertain" in values else
                       "failed" if "failed" in values else "pending")
            for identity, values in result.items()}


def deliver(directory, *, day, entries, settings, clock, gate=lambda: True, transport=None,
            allow=lambda identity: True):
    """Register and drain the shared slot, returning original-item receipts.

    A source failure does not invalidate already frozen independent producers.
    gate checks freshness/window again immediately before each HTTP submission.
    """
    transport = transport or send_notification
    with outbox(directory) as db:
        enqueue(db, day, entries)
        for part in db.execute("SELECT * FROM parts WHERE day=? AND state='pending' ORDER BY id", (day,)).fetchall():
            members = [r[0] for r in db.execute("SELECT identity FROM members WHERE part=?", (part["id"],))]
            if not all(allow(identity) for identity in members):
                continue
            if not in_window(day, clock()) or not gate():
                break
            if part["retry_at"] and clock().timestamp() < part["retry_at"]:
                continue
            audible = db.execute("SELECT audible_part FROM days WHERE day=?", (day,)).fetchone()[0]
            priority = 0 if audible is None else -1
            claimed = False

            def checkpoint():
                nonlocal claimed
                if not in_window(day, clock()) or not gate():
                    raise PushError("Утреннее окно отправки или свежесть данных истекли.", retryable=True)
                with db:
                    db.execute("UPDATE parts SET state='sending',attempts=attempts+1 WHERE id=?", (part["id"],))
                    if priority == 0:
                        db.execute("UPDATE days SET audible_part=? WHERE day=?", (part["id"], day))
                claimed = True

            try:
                result = transport(settings, title=part["title"], message=part["message"],
                                   url=part["url"], url_title=part["url_title"],
                                   priority=priority, before_send=checkpoint)
                if not claimed or not result or result.get("state") != "accepted" or result.get("encrypted") is not True:
                    raise PushUncertain("Не подтверждён приём утреннего push.")
            except PushUncertain:
                with db:
                    db.execute("UPDATE parts SET state='uncertain' WHERE id=?", (part["id"],))
                    # A faulty transport may omit its checkpoint. Consume sound
                    # conservatively even then; never send a second audible part.
                    if priority == 0:
                        db.execute("UPDATE days SET audible_part=? WHERE day=?", (part["id"], day))
            except PushError as error:
                with db:
                    db.execute("UPDATE parts SET state=?,retry_at=? WHERE id=?",
                               ("pending" if error.retryable else "failed", clock().timestamp() + 60, part["id"]))
                    db.execute("UPDATE days SET audible_part=NULL WHERE day=? AND audible_part=?", (day, part["id"]))
                break
            except Exception:
                # Preserve a possibly committed checkpoint on an I/O failure.
                # Recovery consumes 'sending'; untouched pending parts survive.
                raise
            else:
                with db:
                    db.execute("UPDATE parts SET state='accepted',retry_at=NULL WHERE id=?", (part["id"],))
        return states(db, day)


def send_notice(directory, *, identity, day, settings, clock, before_send, transport, **content):
    """Bridge the existing trip receipt to the common outbox, preserving URL."""
    # Persist ownership before the source receipt reaches its submission state.
    with outbox(directory) as db:
        enqueue(db, day, [dict(id=identity, **content)])
    before_send()
    # A trip sender does not bypass the ordinary queue's freshness check or
    # PUSH_SCHEDULE_ENABLED switch by draining calendar reminders itself.
    results = deliver(directory, day=day, entries=[], settings=settings, clock=clock, transport=transport,
                      allow=lambda item: item.startswith("notice:"))
    state = results[identity]
    if state == "uncertain":
        raise PushUncertain("Не подтверждён результат утреннего уведомления.")
    if state != "accepted":
        raise PushError("Утреннее уведомление ожидает доставки.", retryable=state == "pending")
    return dict(state="accepted", encrypted=True)


def status(directory):
    """Safe counters for recent packages, including unconfirmed/unfinished parts."""
    from .calendar_operation_lock import CalendarBusy
    if not (Path(directory) / "morning-push" / "outbox.sqlite3").exists():
        return dict(batches=[])
    try:
        with outbox(directory) as db:
            batches = []
            for row in db.execute("SELECT day,audible_part FROM days ORDER BY day DESC LIMIT 7").fetchall():
                counts = dict.fromkeys(("pending", "sending", "accepted", "failed", "uncertain"), 0)
                counts.update(dict(db.execute("SELECT state,COUNT(*) FROM parts WHERE day=? GROUP BY state", (row[0],))))
                batches.append(dict(day=row[0], sound_reserved=row[1] is not None, parts=counts))
            return dict(batches=batches)
    except CalendarBusy:
        return dict(busy=True)
