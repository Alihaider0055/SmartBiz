"""SmartBiz routes: settings."""
import logging

from flask import redirect, render_template, request, session

from smartbiz.core import app, login_required, safe_float
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.settings")


# =========================================================
# BUSINESS SETTINGS
# =========================================================

@app.route("/settings", methods=["GET", "POST"])
def settings():
    if not login_required():
        return redirect("/login")

    if session.get("role") == "super_admin" or not session.get("business_id"):
        return "Business account access required.", 403

    conn = get_connection()
    cur = conn.cursor()

    if request.method == "POST":
        try:
            business_id = int(session.get("business_id"))
            business_name = request.form.get("business_name", "").strip()
            address = request.form.get("address", "").strip()
            phone = request.form.get("phone", "").strip()
            email = request.form.get("email", "").strip()
            footer_message = request.form.get("footer_message", "").strip()
            currency = request.form.get("currency", "PKR").strip().upper()
            tax = safe_float(request.form.get("tax_percent", "0"))
            prefix = request.form.get("invoice_prefix", "SB-").strip()
            logo_url = request.form.get("logo_url", "").strip()

            if tax < 0 or tax > 100:
                raise ValueError

            cur.execute("""
                INSERT INTO business_settings
                (business_id, business_name, address, phone, email,
                 footer_message, currency, tax_percent, invoice_prefix,
                 logo_url)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (business_id) DO UPDATE
                SET business_name = EXCLUDED.business_name,
                    address = EXCLUDED.address,
                    phone = EXCLUDED.phone,
                    email = EXCLUDED.email,
                    footer_message = EXCLUDED.footer_message,
                    currency = EXCLUDED.currency,
                    tax_percent = EXCLUDED.tax_percent,
                    invoice_prefix = EXCLUDED.invoice_prefix,
                    logo_url = EXCLUDED.logo_url,
                    updated_at = CURRENT_TIMESTAMP
            """, (business_id, business_name, address, phone, email,
                  footer_message, currency, tax, prefix, logo_url))
            conn.commit()
        except Exception:
            log.exception("Settings error")
            conn.rollback()
        cur.close()
        conn.close()
        return redirect("/settings")

    cur.execute("SELECT business_id, business_name FROM businesses WHERE business_id=%s", (session.get("business_id"),))
    businesses_data = cur.fetchall()

    cur.execute("""
        SELECT bs.business_id, b.business_name,
               bs.business_name, bs.address, bs.phone, bs.email,
               bs.footer_message, bs.currency, bs.tax_percent,
               bs.invoice_prefix, bs.updated_at
        FROM business_settings bs
        JOIN businesses b ON b.business_id = bs.business_id
        WHERE bs.business_id = %s
        ORDER BY b.business_name
    """, (session.get("business_id"),))
    rows = cur.fetchall()
    cur.close()
    conn.close()

    return render_template("settings.html",
                           businesses=businesses_data,
                           settings_rows=rows,
                           session_business_id=session.get("business_id"),
                           full_name=session.get("full_name"),
                           role=session.get("role"))
