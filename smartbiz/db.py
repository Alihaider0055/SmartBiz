"""PostgreSQL access with a small, self-healing connection pool.

`get_connection()` keeps the same interface the routes always used:
open -> cursor -> commit/rollback -> close(). `close()` returns the
connection to the pool (rolling back anything uncommitted) instead of
tearing down the TCP/TLS session, which matters a lot on hosted
databases such as Neon where every new connection costs ~100-300 ms.

Connections that were never closed by a request (for example because an
exception was raised) are reclaimed automatically at the end of the
request by `release_request_connections()`.
"""
import logging
import os
import threading
import time

import psycopg2
from psycopg2 import pool as pg_pool

from . import config

log = logging.getLogger("smartbiz.db")

_IDLE_PING_SECONDS = 30


def connection_kwargs():
    url = os.getenv("SMARTBIZ_DATABASE_URL") or os.getenv("DATABASE_URL")
    common = {"connect_timeout": 10, "application_name": "SmartBiz"}
    if url:
        kwargs = {"dsn": url, **common}
        if "sslmode=" not in url:
            kwargs["sslmode"] = os.getenv("SMARTBIZ_DB_SSLMODE", "require" if config.IS_PRODUCTION else "prefer")
        return kwargs
    password = os.getenv("SMARTBIZ_DB_PASSWORD")
    if config.IS_PRODUCTION and not password:
        raise RuntimeError("Database password is not configured (SMARTBIZ_DATABASE_URL or SMARTBIZ_DB_PASSWORD).")
    return {
        "host": os.getenv("SMARTBIZ_DB_HOST", "localhost"),
        "port": os.getenv("SMARTBIZ_DB_PORT", "5432"),
        "dbname": os.getenv("SMARTBIZ_DB_NAME", "smartBiz"),
        "user": os.getenv("SMARTBIZ_DB_USER", "postgres"),
        "password": password or "",
        "sslmode": os.getenv("SMARTBIZ_DB_SSLMODE", "require" if config.IS_PRODUCTION else "prefer"),
        **common,
    }


class _Pool:
    def __init__(self):
        self._lock = threading.Lock()
        self._pool = None
        self._pid = None
        self._last_used = {}

    def _ensure(self):
        pid = os.getpid()
        if self._pool is None or self._pid != pid:  # new process after fork
            with self._lock:
                if self._pool is None or self._pid != pid:
                    self._pool = pg_pool.ThreadedConnectionPool(0, max(1, config.DB_POOL_MAX), **connection_kwargs())
                    self._pid = pid
                    self._last_used = {}
        return self._pool

    def get(self):
        pool = self._ensure()
        for _ in range(3):
            try:
                raw = pool.getconn()
            except pg_pool.PoolError:
                # Pool exhausted: fall back to an unpooled connection.
                return psycopg2.connect(**connection_kwargs()), False
            if raw.closed:
                pool.putconn(raw, close=True)
                continue
            idle = time.monotonic() - self._last_used.get(id(raw), 0)
            if idle > _IDLE_PING_SECONDS:
                try:
                    with raw.cursor() as cur:
                        cur.execute("SELECT 1")
                    raw.rollback()
                except Exception:
                    pool.putconn(raw, close=True)
                    continue
            return raw, True
        return psycopg2.connect(**connection_kwargs()), False

    def put(self, raw, pooled):
        if not pooled:
            try:
                raw.close()
            except Exception:
                pass
            return
        broken = bool(raw.closed)
        if not broken:
            try:
                raw.rollback()
                if raw.autocommit:
                    raw.autocommit = False
            except Exception:
                broken = True
        try:
            self._last_used[id(raw)] = time.monotonic()
            self._pool.putconn(raw, close=broken)
        except Exception:
            try:
                raw.close()
            except Exception:
                pass


_POOL = _Pool()


class PooledConnection:
    """Thin proxy around a psycopg2 connection whose close() returns it to the pool."""

    def __init__(self, raw, pooled):
        self._raw = raw
        self._pooled = pooled
        self._released = False

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def __setattr__(self, name, value):
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._raw, name, value)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self._raw.commit()
        self.close()
        return False

    @property
    def closed(self):
        return 1 if self._released else self._raw.closed

    def close(self):
        if self._released:
            return
        self._released = True
        _POOL.put(self._raw, self._pooled)


def _request_registry():
    try:
        from flask import g, has_app_context

        if has_app_context():
            if "_smartbiz_connections" not in g:
                g._smartbiz_connections = []
            return g._smartbiz_connections
    except Exception:
        pass
    return None


def get_connection():
    raw, pooled = _POOL.get()
    conn = PooledConnection(raw, pooled)
    registry = _request_registry()
    if registry is not None:
        registry.append(conn)
    return conn


def release_request_connections(_exc=None):
    """Flask teardown hook: return any connection a request forgot to close."""
    try:
        from flask import g
        conns = g.pop("_smartbiz_connections", [])
    except Exception:
        return
    for conn in conns:
        try:
            conn.close()
        except Exception:
            log.exception("Failed to release database connection")
