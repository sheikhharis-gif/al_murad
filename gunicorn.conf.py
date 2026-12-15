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
# settings.py ensures the first hosting startup safely copies any legacy
# database to /data before Django serves requests. Keep backups on that same
# active persistent path.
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


# ---- Weekly off-server copy by email ----------------------------------------
# /data/backups lives on the same disk as the database, so once a week the
# newest backup is gzipped (~300 KB) and emailed out. Settings come from the
# panel's .env (written to /app/.env); nothing is sent until they are filled:
#   BACKUP_EMAIL_TO=someone@example.com      (comma-separate several)
#   SMTP_HOST=smtp.gmail.com
#   SMTP_PORT=587
#   SMTP_USER=sender@gmail.com
#   SMTP_PASSWORD=<app password>
ENV_FILE = "/app/.env"
EMAIL_EVERY_DAYS = 7
EMAIL_MARKER = "/data/backups/.last_emailed"


def _env():
    import os

    values = dict(os.environ)
    try:
        with open(ENV_FILE, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, val = line.split("=", 1)
                    values[key.strip()] = val.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return values


def _email_backup(log):
    import glob
    import gzip
    import os
    import smtplib
    import time
    from email.message import EmailMessage

    env = _env()
    to = [a.strip() for a in env.get("BACKUP_EMAIL_TO", "").split(",") if a.strip()]
    host, user, password = env.get("SMTP_HOST"), env.get("SMTP_USER"), env.get("SMTP_PASSWORD")
    if not (to and host and user and password):
        return
    try:
        if time.time() - os.path.getmtime(EMAIL_MARKER) < EMAIL_EVERY_DAYS * 86400:
            return
    except FileNotFoundError:
        pass
    backups = sorted(glob.glob(os.path.join(BACKUP_DIR, "db-*.sqlite3")))
    if not backups:
        return
    latest = backups[-1]
    name = os.path.basename(latest)
    with open(latest, "rb") as fh:
        data = gzip.compress(fh.read())

    msg = EmailMessage()
    msg["Subject"] = f"Al Murad database backup {name[3:13]}"
    msg["From"] = user
    msg["To"] = ", ".join(to)
    msg.set_content(
        f"Weekly backup of the Al Murad Fleet Management database ({name}).\n\n"
        "Keep this email. To restore: unzip the attachment, upload it to the server "
        "as /data/db.sqlite3 and restart the app.\n")
    msg.add_attachment(data, maintype="application", subtype="gzip", filename=name + ".gz")

    port = int(env.get("SMTP_PORT") or 587)
    if port == 465:
        smtp = smtplib.SMTP_SSL(host, port, timeout=60)
    else:
        smtp = smtplib.SMTP(host, port, timeout=60)
        smtp.starttls()
    with smtp:
        smtp.login(user, password)
        smtp.send_message(msg)
    with open(EMAIL_MARKER, "w") as fh:
        fh.write(name)
    log.info("backup %s emailed to %s", name, ", ".join(to))


# ---- Public demo copy (DEMO_MODE=1 in the panel's .env) ----------------------
# First start on an empty database: fill it with made-up sample data and keep
# a clean copy. Every night at 3 AM (Pakistan) the clean copy is put back, so
# whatever visitors changed during the day is gone the next morning.
DEMO_SEED = "/data/demo-seed.sqlite3"
DEMO_RESET_MARKER = "/data/.demo_last_reset"


def _demo_on():
    return _env().get("DEMO_MODE", "").lower() in ("1", "true", "yes", "on")


def _sqlite_copy(src_path, dst_path):
    import sqlite3

    src = sqlite3.connect(src_path, timeout=60)
    dst = sqlite3.connect(dst_path, timeout=60)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _manage(*args):
    import subprocess
    import sys

    subprocess.run([sys.executable, "manage.py", *args], check=True, timeout=600)


def _demo_prepare(log):
    import os

    if not os.path.exists(DEMO_SEED):
        _manage("seed_demo")  # refuses to run if the database already has data
        _sqlite_copy(DB_PATH, DEMO_SEED)
        log.info("demo: sample data created and saved to %s", DEMO_SEED)
    _manage("seed_demo", "--user-only")  # picks up a changed DEMO_PASSWORD


def _demo_nightly_reset(log):
    import os
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone(timedelta(hours=5)))
    if now.hour != 3 or not os.path.exists(DEMO_SEED):
        return
    today = now.strftime("%Y-%m-%d")
    try:
        with open(DEMO_RESET_MARKER) as fh:
            if fh.read().strip() == today:
                return
    except FileNotFoundError:
        pass
    _sqlite_copy(DEMO_SEED, DB_PATH)
    _manage("seed_demo", "--user-only")
    with open(DEMO_RESET_MARKER, "w") as fh:
        fh.write(today)
    log.info("demo: database reset to the sample data")


def on_starting(server):
    if _demo_on():
        try:
            _demo_prepare(server.log)
        except Exception:
            server.log.exception("demo: preparing sample data failed")


def when_ready(server):
    import threading
    import time

    demo = _demo_on()

    def loop():
        while True:
            if demo:
                try:
                    _demo_nightly_reset(server.log)
                except Exception:
                    server.log.exception("demo: nightly reset failed")
                time.sleep(900)
                continue
            try:
                _backup_once(server.log)
            except Exception:
                server.log.exception("daily backup failed")
            try:
                _email_backup(server.log)
            except Exception:
                server.log.exception("emailing the backup failed")
            time.sleep(3600)

    threading.Thread(target=loop, name="daily-db-backup", daemon=True).start()
