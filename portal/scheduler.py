"""Option B: Built-in background scheduler thread running enabled users' auto-apply schedules."""
from datetime import datetime, timedelta
import threading
import time

from .db import open_standalone_db
from .vtu_client import run_user_apply_job

_STOP_EVENT = threading.Event()
_THREAD = None


def _due_users(conn):
    rows = conn.execute(
        """SELECT id, schedule_interval_hours, last_run_at
           FROM users
           WHERE schedule_enabled = 1
             AND (is_owner = 1 OR is_paid = 1)
             AND vtu_email <> '' AND vtu_password_enc IS NOT NULL"""
    ).fetchall()
    now = datetime.utcnow()
    due = []
    for r in rows:
        interval = max(1, int(r["schedule_interval_hours"] or 12))
        last_str = r["last_run_at"]
        if not last_str:
            due.append(r["id"])
            continue
        try:
            last_dt = datetime.strptime(last_str[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            due.append(r["id"])
            continue
        if now - last_dt >= timedelta(hours=interval):
            due.append(r["id"])
    return due


def _loop(db_path, poll_seconds=300):
    while not _STOP_EVENT.is_set():
        conn = None
        try:
            conn = open_standalone_db(db_path)
            for uid in _due_users(conn):
                if _STOP_EVENT.is_set():
                    break
                run_user_apply_job(conn, uid, trigger_type="scheduled", dry_run=False)
        except Exception:
            pass
        finally:
            if conn is not None:
                conn.close()
        _STOP_EVENT.wait(poll_seconds)


def start_scheduler(db_path, poll_seconds=300):
    global _THREAD
    if _THREAD is not None and _THREAD.is_alive():
        return
    _STOP_EVENT.clear()
    _THREAD = threading.Thread(target=_loop, args=(str(db_path), poll_seconds), daemon=True, name="vtu-scheduler")
    _THREAD.start()
