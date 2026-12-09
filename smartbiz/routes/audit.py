"""SmartBiz routes: audit."""
import logging

from flask import redirect, render_template, request, session

from smartbiz.core import app, login_required
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.audit")


# =========================================================
# AUDIT LOG
# =========================================================

@app.route("/audit-log")
def audit_log():
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()

    search = request.args.get("search", "").strip()
    action_filter = request.args.get("action_filter", "").strip()

    conditions = []
    params = []

    if search:
        conditions.append("""(
            username ILIKE %s
            OR action ILIKE %s
            OR COALESCE(target_type, '') ILIKE %s
            OR COALESCE(details, '') ILIKE %s
        )""")
        params.extend([f"%{search}%"] * 4)

    if action_filter:
        conditions.append("action = %s")
        params.append(action_filter)

    if session.get("role") != "super_admin":
        conditions.append("user_id IN (SELECT user_id FROM users WHERE business_id=%s)")
        params.append(session.get("business_id"))
    where_clause = ""
    if conditions:
        where_clause = "WHERE " + " AND ".join(conditions)

    cur.execute("""
        SELECT log_id, username, action, target_type, target_id,
               details, created_at
        FROM audit_log
        """ + where_clause + """
        ORDER BY log_id DESC LIMIT 500
    """, params)
    logs = cur.fetchall()

    scope = "" if session.get("role") == "super_admin" else " AND user_id IN (SELECT user_id FROM users WHERE business_id=%s)"
    scope_params = [] if session.get("role") == "super_admin" else [session.get("business_id")]
    cur.execute("SELECT COUNT(*) FROM audit_log WHERE action='create'" + scope, scope_params)
    create_count = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM audit_log WHERE action='update'" + scope, scope_params)
    update_count = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM audit_log WHERE action='delete'" + scope, scope_params)
    delete_count = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM audit_log WHERE 1=1" + scope, scope_params)
    total_logs = cur.fetchone()[0]

    cur.close()
    conn.close()

    return render_template("audit_log.html",
                           logs=logs,
                           create_count=create_count,
                           update_count=update_count,
                           delete_count=delete_count,
                           total_logs=total_logs,
                           search=search,
                           action_filter=action_filter,
                           full_name=session.get("full_name"),
                           role=session.get("role"))
