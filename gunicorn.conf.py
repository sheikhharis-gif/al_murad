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
