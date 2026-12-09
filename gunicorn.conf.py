"""Gunicorn settings. Tuned for small free-tier instances (512 MB RAM)."""
import os

bind = "0.0.0.0:" + os.getenv("PORT", "10000")
workers = int(os.getenv("WEB_CONCURRENCY", "2"))
threads = int(os.getenv("GUNICORN_THREADS", "4"))
worker_class = "gthread"
timeout = int(os.getenv("GUNICORN_TIMEOUT", "120"))
graceful_timeout = 30
keepalive = 5
max_requests = 1000          # recycle workers to keep memory stable
max_requests_jitter = 100
accesslog = "-"
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info")
forwarded_allow_ips = "*"    # the platform's load balancer sets X-Forwarded-*
