"""Private, transactional reports and independent delivery receipts.

Caller holds the namespace lock throughout collection/delivery. SQLite FULL
commits persist submission intent before transport can accept the message.
"""

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat

from .calendar_operation_lock import calendar_operation_lock


class OptimizationError(Exception):
    """Fixed safe diagnostics only."""


def encoded(report):
    return json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Store:
    def __init__(self, connection, directory=None):
        self.db = connection
        self.directory = directory

    def get(self, key):
        row = self.db.execute("SELECT payload, digest, frozen FROM reports WHERE report_key=?", (key,)).fetchone()
        if row is None:
            return None
        if hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
            raise OptimizationError("Отчёт повреждён; отправка остановлена.")
        return dict(report=json.loads(row[0]), digest=row[1], frozen=bool(row[2]))

    def save(self, key, report):
        previous = self.get(key)
        if previous and previous["frozen"]:
            return previous
        payload = encoded(report)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with self.db:
            self.db.execute("INSERT INTO reports VALUES (?, ?, ?, 0) ON CONFLICT(report_key) "
                            "DO UPDATE SET payload=excluded.payload, digest=excluded.digest",
                            (key, payload, digest))
        return self.get(key)

    def freeze(self, key, channels=("email", "push")):
        with self.db:
            self.db.execute("UPDATE reports SET frozen=1 WHERE report_key=?", (key,))
            for channel in channels:
                self.db.execute("INSERT OR IGNORE INTO receipts VALUES (?, ?, 'pending', 0, NULL)", (key, channel))

    def receipts(self, key):
        return {row[0]: dict(state=row[1], attempts=row[2], retry_at=row[3]) for row in
                self.db.execute("SELECT channel,state,attempts,retry_at FROM receipts WHERE report_key=?", (key,))}

    def transition(self, key, channel, state, *, retry_at=None, attempt=False):
        with self.db:
            self.db.execute("UPDATE receipts SET state=?, retry_at=?, attempts=attempts+? "
                            "WHERE report_key=? AND channel=?", (state, retry_at, int(attempt), key, channel))

    def recover(self, key):
        with self.db:
            self.db.execute("UPDATE receipts SET state='uncertain' WHERE report_key=? AND state='submitting'", (key,))
            self.db.execute("UPDATE receipts SET state='pending' WHERE report_key=? AND state='sending'", (key,))

    def cache(self):
        row = self.db.execute("SELECT payload FROM cache WHERE id=1").fetchone()
        return json.loads(row[0]) if row else None

    def save_cache(self, value):
        with self.db:
            self.db.execute("INSERT INTO cache VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload", (encoded(value),))

    def forward_link(self, key, digest, expires_at):
        import secrets
        row = self.db.execute("SELECT id,expires_at FROM forward_links WHERE report_key=? AND digest=?",
                              (key, digest)).fetchone()
        if row:
            return row[0], row[1]
        identifier = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute("INSERT INTO forward_links VALUES (?, ?, ?, ?)", (identifier, key, digest, expires_at))
        return identifier, expires_at

    def read_forward_link(self, identifier):
        row = self.db.execute("SELECT report_key,digest,expires_at FROM forward_links WHERE id=?", (identifier,)).fetchone()
        if not row:
            raise OptimizationError("Ссылка рекомендаций недоступна.")
        return dict(key=row[0], digest=row[1], expires_at=row[2])

    def prepare_forward(self, key, channel="forward"):
        with self.db:
            self.db.execute("UPDATE reports SET frozen=1 WHERE report_key=?", (key,))
            self.db.execute("INSERT OR IGNORE INTO receipts VALUES (?, ?, 'pending', 0, NULL)", (key, channel))

    def reset_analysis_alert(self):
        with self.db:
            self.db.execute("DELETE FROM analysis_alerts")

    def analysis_alert_seen(self, channel, key):
        row = self.db.execute("SELECT report_key FROM analysis_alerts WHERE channel=?", (channel,)).fetchone()
        if not row or row[0] == key:
            return False
        self.recover(row[0])
        return self.receipts(row[0]).get(channel, {}).get("state") in {"accepted", "uncertain", "submitting"}

    def track_analysis_alert(self, channel, key):
        # Record the receipt reference before transport. A restart can inspect
        # its durable submission intent even if the final receipt write failed.
        with self.db:
            self.db.execute("INSERT INTO analysis_alerts VALUES (?, ?) ON CONFLICT(channel) "
                            "DO UPDATE SET report_key=excluded.report_key", (channel, key))


@contextmanager
def store(directory: Path):
    root = Path(directory) / "optimization"
    with calendar_operation_lock(root):
        path = root / "reports.sqlite3"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_nlink != 1:
                raise OptimizationError("Не удалось открыть журнал рекомендаций.")
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        connection = sqlite3.connect(path)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            connection.executescript('''
                CREATE TABLE IF NOT EXISTS reports (
                  report_key TEXT PRIMARY KEY, payload TEXT NOT NULL, digest TEXT NOT NULL, frozen INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS receipts (
                  report_key TEXT NOT NULL, channel TEXT NOT NULL, state TEXT NOT NULL,
                  attempts INTEGER NOT NULL, retry_at TEXT, PRIMARY KEY(report_key,channel));
                CREATE TABLE IF NOT EXISTS cache (id INTEGER PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS analysis_alerts (channel TEXT PRIMARY KEY, report_key TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS forward_links (
                  id TEXT PRIMARY KEY, report_key TEXT NOT NULL, digest TEXT NOT NULL, expires_at TEXT NOT NULL,
                  UNIQUE(report_key,digest));
            ''')
            yield Store(connection, Path(directory))
        finally:
            connection.close()
