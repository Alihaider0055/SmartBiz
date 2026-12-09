"""SmartBiz routes: subscriptions."""
import hashlib
import logging
import secrets
from datetime import datetime, timedelta

from flask import redirect, render_template, request, session

from smartbiz.core import app, generate_business_license, login_required
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.subscriptions")


# =========================================================
# SUBSCRIPTIONS
# =========================================================

@app.route("/subscriptions", methods=["GET", "POST"])
def subscriptions():
    if not login_required():
        return redirect("/login")

    if session.get("role") != "super_admin":
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()

    if request.method == "POST":
        try:
            business_id = int(request.form.get("business_id"))
            plan = request.form.get("plan", "monthly").strip().lower()
            end_date = request.form.get("end_date") or None

            if plan not in ("trial", "monthly", "yearly", "lifetime"):
                raise ValueError("Invalid subscription plan")
            if plan == "lifetime":
                end_date = None
            elif not end_date:
                duration_days = {"trial": 14, "monthly": 30, "yearly": 365}[plan]
                end_date = (datetime.now().date() + timedelta(days=duration_days)).isoformat()
            elif datetime.fromisoformat(end_date).date() < datetime.now().date():
                raise ValueError("Subscription end date cannot be in the past.")

            cur.execute("""
                INSERT INTO subscriptions
                (business_id, plan, start_date, end_date, status)
                VALUES (%s, %s, CURRENT_DATE, %s, 'active')
                ON CONFLICT (business_id) DO UPDATE
                SET plan=EXCLUDED.plan,
                    start_date=CURRENT_DATE,
                    end_date=EXCLUDED.end_date,
                    status='active'
            """, (business_id, plan, end_date))
            cur.execute("UPDATE businesses SET status='active' WHERE business_id=%s", (business_id,))
            cur.execute("""
                INSERT INTO business_licenses
                    (business_id, license_number, license_key_hash, license_key_hint, status)
                VALUES (%s, %s, %s, %s, 'active')
                ON CONFLICT (business_id) DO UPDATE
                SET status='active', updated_at=CURRENT_TIMESTAMP
            """, (business_id, generate_business_license(),
                  hashlib.sha256(secrets.token_urlsafe(32).encode()).hexdigest(), "AUTO"))
            conn.commit()
        except Exception:
            log.exception("Subscription error")
            conn.rollback()
        cur.close()
        conn.close()
        return redirect("/subscriptions")

    cur.execute("SELECT business_id, business_name, status FROM businesses ORDER BY business_name")
    businesses_data = cur.fetchall()

    cur.execute("""
        SELECT s.subscription_id, b.business_name, s.plan,
               s.start_date, s.end_date,
               CASE WHEN s.end_date IS NOT NULL AND s.end_date < CURRENT_DATE
                    THEN 'expired' ELSE s.status END,
               l.license_number
        FROM subscriptions s
        JOIN businesses b ON b.business_id = s.business_id
        LEFT JOIN business_licenses l ON l.business_id=s.business_id
        ORDER BY s.subscription_id DESC
    """)
    rows = cur.fetchall()

    cur.execute("SELECT COUNT(*) FROM subscriptions WHERE status='active' AND (end_date IS NULL OR end_date >= CURRENT_DATE)")
    active_count = cur.fetchone()[0]

    cur.execute("SELECT COUNT(*) FROM subscriptions WHERE plan='trial'")
    trial_count = cur.fetchone()[0]

    cur.execute("SELECT COUNT(*) FROM subscriptions WHERE status='expired' OR (end_date IS NOT NULL AND end_date < CURRENT_DATE)")
    expired_count = cur.fetchone()[0]

    cur.close()
    conn.close()

    return render_template("subscriptions.html",
                           businesses=businesses_data,
                           subscriptions=rows,
                           active_count=active_count,
                           trial_count=trial_count,
                           expired_count=expired_count,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/subscriptions/toggle/<int:subscription_id>", methods=["POST"])
def toggle_subscription(subscription_id):
    if not login_required():
        return redirect("/login")

    if session.get("role") != "super_admin":
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT business_id, status, end_date
        FROM subscriptions WHERE subscription_id=%s FOR UPDATE
    """, (subscription_id,))
    current = cur.fetchone()
    if current and current[1] != "active" and current[2] is not None and current[2] < datetime.now().date():
        cur.close()
        conn.close()
        return "This subscription has expired. Assign/renew a plan with a new end date before activating it.", 409
    changed = None
    if current:
        new_status = "inactive" if current[1] == "active" else "active"
        cur.execute("UPDATE subscriptions SET status=%s WHERE subscription_id=%s RETURNING business_id, status",
                    (new_status, subscription_id))
        changed = cur.fetchone()
    if changed:
        business_id, new_status = changed
        cur.execute("UPDATE businesses SET status=%s WHERE business_id=%s",
                    ("active" if new_status == "active" else "inactive", business_id))
        cur.execute("UPDATE business_licenses SET status=%s, updated_at=CURRENT_TIMESTAMP WHERE business_id=%s",
                    ("active" if new_status == "active" else "inactive", business_id))
    conn.commit()
    cur.close()
    conn.close()
    return redirect("/subscriptions")
