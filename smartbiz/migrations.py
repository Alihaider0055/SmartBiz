"""Apply database/schema.sql automatically.

The schema file is idempotent (CREATE ... IF NOT EXISTS / ADD COLUMN IF NOT
EXISTS), so running it on every start is safe. A transaction-level advisory lock
makes sure only one worker applies it at a time. Statements that cannot be
applied to an existing database (for example a unique index when old data
already contains duplicates) are logged as warnings instead of stopping the
application.
"""
import logging

from . import config
from .db import get_connection

log = logging.getLogger("smartbiz.migrations")
SCHEMA_FILE = config.PROJECT_ROOT / "database" / "schema.sql"
_LOCK_ID = 74_210_331


def _statements(sql):
    cleaned = "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))
    return [s.strip() for s in cleaned.split(";") if s.strip()]


def apply_schema():
    sql = SCHEMA_FILE.read_text(encoding="utf-8")
    conn = get_connection()
    cur = conn.cursor()
    warnings = []
    try:
        # Transaction-scoped lock: released automatically at COMMIT, and safe
        # behind connection poolers such as PgBouncer / Neon pooler.
        cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_ID,))
        for statement in _statements(sql):
            cur.execute("SAVEPOINT smartbiz_migration")
            try:
                cur.execute(statement)
                cur.execute("RELEASE SAVEPOINT smartbiz_migration")
            except Exception as exc:  # keep going, report at the end
                cur.execute("ROLLBACK TO SAVEPOINT smartbiz_migration")
                warnings.append(f"{statement.splitlines()[0][:90]} -> {str(exc).strip().splitlines()[0]}")
        conn.commit()
    finally:
        cur.close()
        conn.close()
    for warning in warnings:
        log.warning("Schema statement skipped: %s", warning)
    return warnings
