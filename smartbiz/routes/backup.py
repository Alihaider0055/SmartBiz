"""SmartBiz routes: backup."""
import csv
import io
import json
import logging
import os
import subprocess
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from flask import flash, redirect, render_template, request, send_file, session

from smartbiz.core import app, log_action, login_required, utc_now
from smartbiz.db import connection_kwargs, get_connection

log = logging.getLogger("smartbiz.backup")


# =========================================================
# BACKUP / RESTORE
# =========================================================

BACKUP_TABLES = [
    "businesses", "users", "subscriptions", "business_licenses", "business_settings",
    "products", "sales", "sale_items", "purchases", "purchase_items", "expenses",
    "customers", "payment_history", "refunds", "refund_items", "supplier_payment_history",
    "staff_payroll", "staff_payroll_transactions", "audit_log",
]
TENANT_DIRECT_TABLES = [
    "business_settings", "products", "sales", "purchases", "expenses",
    "customers", "payment_history", "refunds", "supplier_payment_history",
    "staff_payroll", "staff_payroll_transactions",
]
TENANT_CHILD_TABLES = {
    "sale_items": ("sale_id", "sales"),
    "purchase_items": ("purchase_id", "purchases"),
    "refund_items": ("refund_id", "refunds"),
}



def _backup_fernet():
    """Return the configured backup encryption cipher or fail closed."""
    from cryptography.fernet import Fernet
    key = os.getenv("SMARTBIZ_BACKUP_ENCRYPTION_KEY", "").strip()
    if not key:
        raise RuntimeError("SMARTBIZ_BACKUP_ENCRYPTION_KEY is not configured")
    return Fernet(key.encode("ascii"))

def _json_value(value):
    from datetime import date, datetime
    from decimal import Decimal
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    return value


def _tenant_backup_payload(cur, business_id):
    payload = {"format": "smartbiz-tenant-backup", "version": 2,
               "created_at": utc_now().isoformat() + "Z", "business_id": business_id,
               "tables": {}}
    for table in TENANT_DIRECT_TABLES:
        cur.execute(f"SELECT * FROM {table} WHERE business_id=%s", (business_id,))
        columns = [d[0] for d in cur.description]
        payload["tables"][table] = {"columns": columns,
            "rows": [[_json_value(v) for v in row] for row in cur.fetchall()]}
    for table, (fk, parent) in TENANT_CHILD_TABLES.items():
        cur.execute(f"SELECT c.* FROM {table} c JOIN {parent} p ON p.{fk}=c.{fk} WHERE p.business_id=%s", (business_id,))
        columns = [d[0] for d in cur.description]
        payload["tables"][table] = {"columns": columns,
            "rows": [[_json_value(v) for v in row] for row in cur.fetchall()]}
    return payload


@app.route("/backup")
def backup():
    if not login_required():
        return redirect("/login")
    last_backup = None
    if session.get("role") == "super_admin":
        conn = get_connection(); cur = conn.cursor()
        cur.execute("SELECT created_at FROM audit_log WHERE action='backup' ORDER BY log_id DESC LIMIT 1")
        row = cur.fetchone(); last_backup = row[0] if row else None
        cur.close(); conn.close()
        return render_template("backup.html", last_backup=last_backup,
                               full_name=session.get("full_name"), role="super_admin")
    if not session.get("business_id"):
        flash("Business account required.", "error")
        return redirect("/backup")
    return render_template("backup.html", last_backup=None,
                           full_name=session.get("full_name"), role="business_owner")


def _pg_env():
    """Translate the app's DB settings into libpq PG* environment variables."""
    from psycopg2.extensions import parse_dsn

    kwargs = dict(connection_kwargs())
    if "dsn" in kwargs:
        kwargs.update(parse_dsn(kwargs.pop("dsn")))
    mapping = {"host": "PGHOST", "port": "PGPORT", "dbname": "PGDATABASE", "user": "PGUSER",
               "password": "PGPASSWORD", "sslmode": "PGSSLMODE"}
    if kwargs.get("host"):
        # pg_dump needs a direct connection; Neon pooled hosts end in "-pooler".
        kwargs["host"] = str(kwargs["host"]).replace("-pooler.", ".")
    env = os.environ.copy()
    for key, var in mapping.items():
        if kwargs.get(key):
            env[var] = str(kwargs[key])
    return env


def _encryption_ready():
    try:
        _backup_fernet()
        return True
    except Exception:
        return False


@app.route("/backup/download")
def backup_download():
    if not _encryption_ready():
        flash("Backups are disabled until SMARTBIZ_BACKUP_ENCRYPTION_KEY is configured on the server.", "error")
        return redirect("/backup")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if session.get("role") == "super_admin":
        # Full platform backup: native PostgreSQL custom-format dump, encrypted.
        with tempfile.NamedTemporaryFile(suffix=".dump", delete=False) as tmp:
            dump_path = tmp.name
        try:
            result = subprocess.run(["pg_dump", "-Fc", "--no-owner", "-f", dump_path],
                                    env=_pg_env(), capture_output=True, text=True, timeout=600)
            if result.returncode != 0:
                log.error("pg_dump failed: %s", result.stderr[:2000])
                flash("Platform backup failed. The server log contains the details.", "error")
                return redirect("/backup")
            dump_bytes = _backup_fernet().encrypt(Path(dump_path).read_bytes())
        except FileNotFoundError:
            flash("pg_dump is not installed on this server.", "error")
            return redirect("/backup")
        finally:
            Path(dump_path).unlink(missing_ok=True)
        log_action("backup", "platform", None, "Full PostgreSQL platform backup downloaded")
        return send_file(io.BytesIO(dump_bytes), mimetype="application/octet-stream", as_attachment=True,
                         download_name=f"smartbiz_platform_{stamp}.dump.enc", etag=False, max_age=0)

    business_id = session.get("business_id")
    conn = get_connection()
    cur = conn.cursor()
    try:
        payload = _tenant_backup_payload(cur, business_id)
    finally:
        cur.close()
        conn.close()
    log_action("backup", "business", business_id, "Business data export downloaded")
    data = _backup_fernet().encrypt(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
    return send_file(io.BytesIO(data), mimetype="application/octet-stream", as_attachment=True,
                     download_name=f"smartbiz_business_{business_id}_backup_{stamp}.json.enc",
                     etag=False, max_age=0)


@app.route("/backup/export-excel")
def backup_export_excel():
    """Readable copy of the business data: a ZIP of CSV files that open in Excel."""
    business_id = session.get("business_id")
    if session.get("role") == "super_admin" or not business_id:
        flash("Business account required.", "error")
        return redirect("/backup")
    conn = get_connection()
    cur = conn.cursor()
    try:
        payload = _tenant_backup_payload(cur, business_id)
    finally:
        cur.close()
        conn.close()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for table, block in payload["tables"].items():
            text = io.StringIO()
            writer = csv.writer(text)
            writer.writerow(block["columns"])
            writer.writerows(block["rows"])
            # UTF-8 BOM so Excel shows Urdu/Unicode text correctly.
            archive.writestr(f"{table}.csv", "\ufeff" + text.getvalue())
    buffer.seek(0)
    log_action("export", "business", business_id, "Excel (CSV) export downloaded")
    return send_file(buffer, mimetype="application/zip", as_attachment=True,
                     download_name=f"smartbiz_business_{business_id}_excel_{datetime.now():%Y%m%d_%H%M%S}.zip",
                     etag=False, max_age=0)


@app.route("/backup/restore", methods=["POST"])
def backup_restore():
    if not login_required():
        return redirect("/login")
    if session.get("role") == "super_admin" or not session.get("business_id"):
        flash("Business Owner restore only. Full platform recovery must be performed by the database administrator.", "error")
        return redirect("/backup")
    upload = request.files.get("backup_file")
    if not upload or not upload.filename.lower().endswith(".json.enc"):
        flash("Please choose an encrypted SmartBiz business backup (.json.enc).", "error")
        return redirect("/backup")
    if request.form.get("confirm_replace") != "yes":
        flash("Restore requires explicit confirmation because it replaces the current business records.", "error")
        return redirect("/backup")
    try:
        payload_bytes = _backup_fernet().decrypt(upload.read())
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        flash("The backup could not be decrypted or is invalid. Verify the backup encryption key and file.", "error")
        return redirect("/backup")
    business_id = int(session["business_id"])
    if not isinstance(payload, dict):
        flash("Unsupported or invalid SmartBiz backup format.", "error")
        return redirect("/backup")
    if payload.get("format") != "smartbiz-tenant-backup" or payload.get("version") not in (1, 2):
        flash("Unsupported or invalid SmartBiz backup format.", "error")
        return redirect("/backup")
    try:
        backup_business_id = int(payload.get("business_id", -1))
    except (TypeError, ValueError):
        flash("The backup does not contain a valid business identifier.", "error")
        return redirect("/backup")
    if backup_business_id != business_id:
        flash("This backup belongs to a different business account.", "error")
        return redirect("/backup")

    # Allowlisted tables and dependency-safe restore order. Never accept SQL/table names from upload.
    restore_order = ["business_settings", "products", "customers", "sales", "purchases",
                     "expenses", "payment_history", "refunds", "supplier_payment_history",
                     "staff_payroll", "staff_payroll_transactions", "sale_items", "purchase_items", "refund_items"]
    child_tables = {"sale_items", "purchase_items", "refund_items"}
    conn = get_connection(); cur = conn.cursor()
    try:
        # Validate payload table set and column names against this database schema.
        tables = payload.get("tables", {})
        legacy_direct_tables = [
            "business_settings", "products", "sales", "purchases", "expenses",
            "customers", "payment_history", "refunds",
        ]
        if payload.get("version") == 1:
            if set(tables) != set(legacy_direct_tables + list(TENANT_CHILD_TABLES)):
                raise ValueError("Legacy backup table set is invalid.")
            for optional_table in ("supplier_payment_history", "staff_payroll", "staff_payroll_transactions"):
                tables[optional_table] = {"columns": [], "rows": []}
        elif set(tables) != set(TENANT_DIRECT_TABLES + list(TENANT_CHILD_TABLES)):
            raise ValueError("Backup table set does not match the supported SmartBiz format.")
        allowed_columns = {}
        for table in restore_order:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position", (table,))
            allowed_columns[table] = [r[0] for r in cur.fetchall()]
            block = tables[table]
            if not isinstance(block.get("columns"), list) or not isinstance(block.get("rows"), list):
                raise ValueError("Malformed backup table: " + table)
            if any(c not in allowed_columns[table] for c in block["columns"]):
                raise ValueError("Backup contains unknown columns in " + table)
        # Delete only this tenant's rows, in dependency order.
        for table in ["sale_items", "purchase_items", "refund_items"]:
            fk, parent = TENANT_CHILD_TABLES[table]
            cur.execute(f"DELETE FROM {table} c USING {parent} p WHERE c.{fk}=p.{fk} AND p.business_id=%s", (business_id,))
        for table in ["staff_payroll_transactions", "staff_payroll", "supplier_payment_history", "refunds", "payment_history", "sales", "purchases", "expenses", "customers", "products", "business_settings"]:
            cur.execute(f"DELETE FROM {table} WHERE business_id=%s", (business_id,))
        # Insert parent records before child records, forcing this tenant ID on direct tables.
        for table in restore_order:
            block = tables[table]
            columns = block["columns"]
            if not columns:
                continue
            for raw_row in block["rows"]:
                if len(raw_row) != len(columns):
                    raise ValueError("Invalid row width in " + table)
                row = list(raw_row)
                if table not in child_tables:
                    if "business_id" not in columns:
                        raise ValueError("Missing tenant scope in " + table)
                    row[columns.index("business_id")] = business_id
                placeholders = ",".join(["%s"] * len(columns))
                col_sql = ",".join('"' + c.replace('"', '') + '"' for c in columns)
                cur.execute(f'INSERT INTO "{table}" ({col_sql}) OVERRIDING SYSTEM VALUE VALUES ({placeholders})', row)
        sequence_keys = {
            "products":"product_id", "sales":"sale_id", "purchases":"purchase_id",
            "expenses":"expense_id", "customers":"customer_id", "payment_history":"payment_id",
            "refunds":"refund_id", "sale_items":"sale_item_id",
            "purchase_items":"purchase_item_id", "refund_items":"refund_item_id",
            "supplier_payment_history":"supplier_payment_id",
            "staff_payroll":"payroll_id", "staff_payroll_transactions":"transaction_id",
        }
        for table, pk in sequence_keys.items():
            cur.execute("SELECT pg_get_serial_sequence(%s,%s)", (table, pk)); seq = cur.fetchone()[0]
            if seq:
                cur.execute(f"SELECT setval(%s, COALESCE((SELECT MAX({pk}) FROM {table}),1), true)", (seq,))
        cur.execute("INSERT INTO audit_log (user_id, username, action, target_type, target_id, details) VALUES (%s,%s,'restore','business',%s,'Business backup restored')",
                    (session.get("user_id"), session.get("username"), business_id))
        conn.commit()
        flash("Backup restored successfully.", "success")
        return redirect("/backup?restored=1")
    except Exception:
        conn.rollback()
        log.exception("Business restore error")
        flash("Restore failed and nothing was changed. Make sure the file is a SmartBiz backup of this business.", "error")
        return redirect("/backup")
    finally:
        cur.close(); conn.close()
