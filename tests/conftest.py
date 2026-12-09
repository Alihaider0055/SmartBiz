"""Pytest fixtures: run SmartBiz against a real, throw-away PostgreSQL database.

Set SMARTBIZ_TEST_DATABASE_URL-style variables (see below) before running:
    SMARTBIZ_DB_HOST, SMARTBIZ_DB_PORT, SMARTBIZ_DB_NAME, SMARTBIZ_DB_USER,
    SMARTBIZ_DB_PASSWORD
The test database is WIPED. Never point it at real data.
"""
import os
import re
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("SMARTBIZ_ENV", "test")
os.environ.setdefault("SMARTBIZ_SECRET_KEY", "test-secret-key-for-pytest-only-0123456789")
os.environ.setdefault("SMARTBIZ_DB_HOST", "localhost")
os.environ.setdefault("SMARTBIZ_DB_NAME", "smartbiz_test")
os.environ.setdefault("SMARTBIZ_DB_USER", "postgres")
os.environ.setdefault("SMARTBIZ_DB_PASSWORD", "testpass")
os.environ.setdefault("SMARTBIZ_DB_SSLMODE", "disable")
os.environ.setdefault("SMARTBIZ_BACKUP_ENCRYPTION_KEY", Fernet.generate_key().decode())
os.environ.setdefault("SMARTBIZ_BASE_URL", "http://localhost:5000")
os.environ.setdefault("SMARTBIZ_SIGNUP_MAX_PER_HOUR", "10000")

if "test" not in os.environ["SMARTBIZ_DB_NAME"].lower():
    raise RuntimeError("Refusing to run tests: SMARTBIZ_DB_NAME must contain 'test'.")


def _reset_database():
    import psycopg2
    conn = psycopg2.connect(
        host=os.environ["SMARTBIZ_DB_HOST"], port=os.getenv("SMARTBIZ_DB_PORT", "5432"),
        dbname=os.environ["SMARTBIZ_DB_NAME"], user=os.environ["SMARTBIZ_DB_USER"],
        password=os.environ["SMARTBIZ_DB_PASSWORD"], sslmode=os.environ["SMARTBIZ_DB_SSLMODE"])
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    cur.close()
    conn.close()


_reset_database()

from wsgi import app as flask_app  # noqa: E402  (schema is auto-applied on import)


@pytest.fixture(scope="session")
def app():
    flask_app.config.update(TESTING=True)
    return flask_app


@pytest.fixture()
def client(app):
    return app.test_client()


def csrf_from(client):
    html = client.get("/dashboard").get_data(as_text=True)
    m = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert m, "CSRF meta tag missing"
    return m.group(1)


_counter = {"n": 0}


def unique(prefix):
    _counter["n"] += 1
    return f"{prefix}{os.getpid()}x{_counter['n']}"


def signup_and_login(client, password="Str0ng!Passw0rd"):
    name = unique("owner")
    r = client.post("/sign-up", data={
        "full_name": "Owner " + name, "username": name, "email": name + "@example.com",
        "business_name": "Shop " + name, "business_type": "Retail", "phone": "03001234567",
        "password": password, "confirm_password": password,
    })
    assert r.status_code == 302, r.get_data(as_text=True)[:500]
    r = client.post("/login", data={"identifier": name, "password": password})
    assert r.status_code == 302 and "/dashboard" in r.headers["Location"], r.get_data(as_text=True)[:500]
    return name
