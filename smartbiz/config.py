"""Central configuration loaded from environment variables.

Every setting has a safe development default. In production
(SMARTBIZ_ENV=production) the dangerous defaults are refused at startup.
"""
import logging
import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover - dotenv is optional at runtime
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _bool(name, default="0"):
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _int(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


ENV = os.getenv("SMARTBIZ_ENV", "development").strip().lower()
IS_PRODUCTION = ENV == "production"
IS_TEST = ENV == "test"

_DEV_SECRET = "dev-only-change-this-secret-before-deployment"
SECRET_KEY = os.getenv("SMARTBIZ_SECRET_KEY", _DEV_SECRET)

# Public URL used in password-reset e-mails. Never derived from the request
# Host header (prevents reset-link poisoning).
# Render sets RENDER_EXTERNAL_URL automatically, so no manual step is needed there.
BASE_URL = (os.getenv("SMARTBIZ_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")

HTTPS = _bool("SMARTBIZ_HTTPS", "1" if IS_PRODUCTION else "0")
TRUST_PROXY = _bool("SMARTBIZ_TRUST_PROXY", "1" if IS_PRODUCTION else "0")
SESSION_HOURS = _int("SMARTBIZ_SESSION_HOURS", 12)
MAX_UPLOAD_MB = _int("SMARTBIZ_MAX_UPLOAD_MB", 20)
AUTO_MIGRATE = _bool("SMARTBIZ_AUTO_MIGRATE", "1")
DB_POOL_MAX = _int("SMARTBIZ_DB_POOL_MAX", 5)

# Brute-force protection
LOGIN_MAX_PER_ACCOUNT = _int("SMARTBIZ_LOGIN_MAX_PER_ACCOUNT", 5)
LOGIN_MAX_PER_IP = _int("SMARTBIZ_LOGIN_MAX_PER_IP", 30)
LOGIN_WINDOW_MINUTES = _int("SMARTBIZ_LOGIN_WINDOW_MINUTES", 15)

SIGNUP_MAX_PER_HOUR = _int("SMARTBIZ_SIGNUP_MAX_PER_HOUR", 5)
PASSWORD_MIN_LENGTH = _int("SMARTBIZ_PASSWORD_MIN_LENGTH", 10)
TRIAL_DAYS = _int("SMARTBIZ_TRIAL_DAYS", 14)


def validate():
    """Fail fast when production is started with unsafe settings."""
    if not IS_PRODUCTION:
        return
    problems = []
    if not os.getenv("SMARTBIZ_SECRET_KEY") or SECRET_KEY == _DEV_SECRET or len(SECRET_KEY) < 32:
        problems.append("SMARTBIZ_SECRET_KEY must be set to a random value of at least 32 characters.")
    if not (os.getenv("SMARTBIZ_DATABASE_URL") or os.getenv("DATABASE_URL") or os.getenv("SMARTBIZ_DB_PASSWORD")):
        problems.append("Set SMARTBIZ_DATABASE_URL (or DATABASE_URL / SMARTBIZ_DB_* variables).")
    if not BASE_URL.startswith("https://"):
        problems.append("SMARTBIZ_BASE_URL must be your public https:// address, e.g. https://smartbiz.onrender.com")
    if not os.getenv("SMARTBIZ_BACKUP_ENCRYPTION_KEY"):
        logging.getLogger("smartbiz").warning(
            "SMARTBIZ_BACKUP_ENCRYPTION_KEY is not set: backup downloads are disabled until it is configured.")
    if problems:
        raise RuntimeError("SmartBiz production configuration error:\n - " + "\n - ".join(problems))


# Android app (Trusted Web Activity) verification, see docs/MOBILE_APP.md
ANDROID_PACKAGE = os.getenv("SMARTBIZ_ANDROID_PACKAGE", "").strip()
ANDROID_SHA256 = [f.strip() for f in os.getenv("SMARTBIZ_ANDROID_SHA256", "").split(",") if f.strip()]
