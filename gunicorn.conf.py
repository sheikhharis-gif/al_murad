# Read automatically by gunicorn from the working directory (the origins
# hosting starts "gunicorn -b 0.0.0.0:8000 logistics_project.wsgi:application").
# Without this file gunicorn runs a single sync worker: one request at a time,
# so one slow report or PDF makes every other user wait.

worker_class = "gthread"
workers = 3            # separate processes - a heavy report only ties up one
threads = 4            # each worker serves 4 requests at once
timeout = 120          # big reports / Excel exports get time to finish
graceful_timeout = 30
keepalive = 5
max_requests = 2000    # recycle workers now and then so memory stays flat
max_requests_jitter = 200


# ---- Daily database backup -------------------------------------------------
# The hosting only snapshots /data before a rebuild, so a week without a push
# means a week without a backup. The gunicorn master (one process, survives
# worker restarts) checks every hour and, once per Pakistan day, copies the
# live database to /data/backups/db-YYYY-MM-DD.sqlite3 using SQLite's online
# backup API (safe while people are saving). The newest KEEP_DAYS are kept.
DB_PATH = "/data/db.sqlite3"
BACKUP_DIR = "/data/backups"
KEEP_DAYS = 30


def _backup_once(log):
    import os
    import sqlite3
    from datetime import datetime, timedelta, timezone

    if not os.path.exists(DB_PATH):
        return
    os.makedirs(BACKUP_DIR, exist_ok=True)
    today = datetime.now(timezone(timedelta(hours=5))).strftime("%Y-%m-%d")
    target = os.path.join(BACKUP_DIR, f"db-{today}.sqlite3")
    if os.path.exists(target):
        return
    tmp = target + ".tmp"
    src = sqlite3.connect(DB_PATH, timeout=60)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
        ok = dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        dst.close()
        src.close()
    if not ok:
        os.remove(tmp)
        log.error("daily backup: integrity check failed, %s not written", target)
        return
    os.replace(tmp, target)
    log.info("daily backup written: %s", target)

    backups = sorted(f for f in os.listdir(BACKUP_DIR)
                     if f.startswith("db-") and f.endswith(".sqlite3"))
    for old in backups[:-KEEP_DAYS]:
        os.remove(os.path.join(BACKUP_DIR, old))


def when_ready(server):
    import threading
    import time

    def loop():
        while True:
            try:
                _backup_once(server.log)
            except Exception:
                server.log.exception("daily backup failed")
            time.sleep(3600)

    threading.Thread(target=loop, name="daily-db-backup", daemon=True).start()
