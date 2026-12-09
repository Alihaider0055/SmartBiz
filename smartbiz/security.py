"""Authentication hardening helpers: password policy and rate limiting."""
import logging
import random
import re

from flask import request

from . import config
from .db import get_connection

log = logging.getLogger("smartbiz.security")

_COMMON_PASSWORDS = {
    "password", "password1", "password123", "123456789", "1234567890", "qwerty123",
    "qwertyuiop", "11111111", "iloveyou", "admin123", "welcome123", "pakistan",
    "pakistan123", "abc123456", "smartbiz", "smartbiz123", "letmein123",
}


def password_problem(password, username=None, email=None):
    """Return a human readable problem with the password, or None if it is acceptable."""
    password = password or ""
    if len(password) < config.PASSWORD_MIN_LENGTH:
        return f"Password must contain at least {config.PASSWORD_MIN_LENGTH} characters."
    if len(password) > 128:
        return "Password must be 128 characters or fewer."
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return "Password must contain both letters and numbers."
    lowered = password.lower()
    if lowered in _COMMON_PASSWORDS:
        return "This password is too common. Please choose another one."
    for value in (username, (email or "").split("@")[0]):
        if value and len(value) >= 4 and value.lower() in lowered:
            return "Password must not contain your username or email."
    return None


def client_ip():
    return (request.remote_addr or "unknown")[:64]


def _count(cur, bucket, minutes):
    cur.execute(
        "SELECT COUNT(*) FROM login_attempts WHERE bucket=%s AND created_at > NOW() - (%s * INTERVAL '1 minute')",
        (bucket, minutes),
    )
    return cur.fetchone()[0]


def is_limited(buckets):
    """buckets: list of (bucket_name, max_attempts, window_minutes). True if any is exceeded."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        for bucket, limit, minutes in buckets:
            if _count(cur, bucket, minutes) >= limit:
                return True
        return False
    except Exception:
        log.exception("Rate-limit check failed")
        return False
    finally:
        cur.close()
        conn.close()


def record(*bucket_names):
    conn = get_connection()
    cur = conn.cursor()
    try:
        for bucket in bucket_names:
            cur.execute("INSERT INTO login_attempts (bucket) VALUES (%s)", (bucket[:200],))
        if random.random() < 0.02:  # opportunistic cleanup
            cur.execute("DELETE FROM login_attempts WHERE created_at < NOW() - INTERVAL '2 days'")
        conn.commit()
    except Exception:
        conn.rollback()
        log.exception("Rate-limit record failed")
    finally:
        cur.close()
        conn.close()


def clear(bucket):
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM login_attempts WHERE bucket=%s", (bucket,))
        conn.commit()
    finally:
        cur.close()
        conn.close()


def login_buckets(identifier):
    window = config.LOGIN_WINDOW_MINUTES
    return [
        ("login-account:" + identifier.strip().lower(), config.LOGIN_MAX_PER_ACCOUNT, window),
        ("login-ip:" + client_ip(), config.LOGIN_MAX_PER_IP, window),
    ]
