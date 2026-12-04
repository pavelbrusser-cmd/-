"""Lightweight supervisor for bounded evening jobs; disabled by default."""

from datetime import datetime, time as wall_time, timedelta, timezone
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from zoneinfo import ZoneInfo

from .calendar_operation_lock import calendar_operation_lock

MOSCOW = ZoneInfo("Europe/Moscow")
PREPARE = wall_time(18, 40)
SEND = wall_time(19)
FALLBACK = wall_time(19, 20)
CUTOFF = wall_time(19, 30)
MAX_JOB_SECONDS = 20 * 60


def job_timeout(now):
    now = now.astimezone(MOSCOW)
    from .secretary_automation import notice_window
    window=notice_window(now)
    if window:
        _, _, _, fallback, cutoff=window
        boundary=fallback if now<fallback else cutoff
        return min(MAX_JOB_SECONDS,(boundary-now).total_seconds())
    if not PREPARE <= now.time() < CUTOFF:
        return 0
    # Stop slow collection at the fallback boundary, leaving ten minutes for
    # the explicit incomplete-analysis message and transport retries.
    boundary = FALLBACK if now.time() < FALLBACK else CUTOFF
    return min(MAX_JOB_SECONDS, (datetime.combine(now.date(), boundary, MOSCOW) - now).total_seconds())


def delay(now, *, busy=False):
    now = now.astimezone(MOSCOW)
    values=[wall_time(8,40),wall_time(9),wall_time(9,20),wall_time(9,30),PREPARE,SEND,FALLBACK,CUTOFF]
    if now.weekday()==4: values += [wall_time(14,40),wall_time(15),wall_time(15,20),wall_time(15,30)]
    boundaries = [datetime.combine(now.date(), value, MOSCOW) for value in values]
    return min([30 if busy else 300, *((b - now).total_seconds() for b in boundaries if b > now)])


def run_job(directory, *, stop, timeout):
    if stop.is_set() or timeout <= 0:
        return 1
    process = subprocess.Popen([sys.executable, "-m", "calendar_digest", "optimization-cycle",
                                "--directory", str(directory)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + min(timeout, MAX_JOB_SECONDS)
    try:
        while process.poll() is None:
            if stop.is_set() or time.monotonic() >= deadline:
                return 1
            stop.wait(.2)
        return process.returncode
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        process.wait(timeout=2)


def serve(directory, *, stop, clock=lambda: datetime.now(timezone.utc)):
    while not stop.is_set():
        timeout = job_timeout(clock())
        code = 0
        if timeout:
            try:
                code = run_job(directory, stop=stop, timeout=timeout)
            except OSError:
                code = 1
        # Interruptible stop, with a boundary-aware cadence. No catch-up after
        # 19:30 and no historical daily report is sent on the next day.
        stop.wait(delay(clock(), busy=code == 75))


def main():
    from .runtime import optimization_enabled
    try:
        if not optimization_enabled():
            return 0
        directory = Path(os.environ.get("DIGEST_STATE_DIR", ".local"))
        stop = threading.Event()
        handlers = {sig: signal.signal(sig, lambda *_: stop.set()) for sig in (signal.SIGTERM, signal.SIGINT)}
        try:
            with calendar_operation_lock(directory / "optimization-scheduler"):
                serve(directory, stop=stop)
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
        return 0
    except Exception:
        print("Планировщик рекомендаций остановлен; проверьте настройки и журнал.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
