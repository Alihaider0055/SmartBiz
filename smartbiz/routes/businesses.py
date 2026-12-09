"""SmartBiz routes: businesses."""
import hashlib

from flask import redirect, render_template, request, session

from smartbiz.core import (
    app,
    current_business_id,
    generate_business_license,
    login_required,
    super_admin_required,
)
from smartbiz.db import get_connection

# =========================================================
# BUSINESSES
# =========================================================

@app.route("/businesses")
def businesses():
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    search = request.args.get("search", "").strip()
    conn = get_connection()
    cur = conn.cursor()
    current_business_id(cur)

    if search:
        cur.execute("""
            SELECT business_id, business_name, owner_name, business_type,
                   phone, email, status
            FROM businesses
            WHERE business_name ILIKE %s OR owner_name ILIKE %s
               OR business_type ILIKE %s
            ORDER BY business_id DESC
        """, (f"%{search}%", f"%{search}%", f"%{search}%"))
    else:
        cur.execute("""
            SELECT business_id, business_name, owner_name, business_type,
                   phone, email, status
            FROM businesses ORDER BY business_id DESC
        """)

    businesses_data = cur.fetchall()
    cur.close()
    conn.close()

    return render_template("business.html",
                           businesses=businesses_data,
                           search=search,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/businesses/add", methods=["POST"])
def add_business():
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    business_name = request.form.get("business_name", "").strip()
    owner_name = request.form.get("owner_name", "").strip()
    business_type = request.form.get("business_type", "").strip()
    phone = request.form.get("phone", "").strip()
    email = request.form.get("email", "").strip()

    if not business_name or not owner_name:
        return redirect("/businesses")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO businesses
        (business_name, owner_name, business_type, phone, email, status)
        VALUES (%s, %s, %s, %s, %s, 'active')
        RETURNING business_id
    """, (business_name, owner_name, business_type, phone, email))
    business_id = cur.fetchone()[0]
    license_number = generate_business_license()
    cur.execute("""
        INSERT INTO subscriptions (business_id, plan, start_date, end_date, status)
        VALUES (%s, 'trial', CURRENT_DATE, CURRENT_DATE + 14, 'active')
        ON CONFLICT (business_id) DO NOTHING
    """, (business_id,))
    cur.execute("""
        INSERT INTO business_licenses (business_id, license_number, license_key_hash, license_key_hint, status)
        VALUES (%s, %s, %s, %s, 'active')
        ON CONFLICT (business_id) DO NOTHING
    """, (business_id, license_number, hashlib.sha256(license_number.encode()).hexdigest(), license_number[-4:]))
    conn.commit()
    cur.close()
    conn.close()
    return redirect("/businesses")


@app.route("/businesses/details/<int:business_id>")
def business_details(business_id):
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT business_id, business_name, owner_name, business_type,
               phone, email, status
        FROM businesses WHERE business_id = %s
    """, (business_id,))
    business = cur.fetchone()
    cur.close()
    conn.close()

    if business is None:
        return redirect("/businesses")

    return render_template("business_details.html",
                           business=business,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/businesses/edit/<int:business_id>", methods=["GET", "POST"])
def edit_business(business_id):
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()

    if request.method == "POST":
        business_name = request.form.get("business_name", "").strip()
        owner_name = request.form.get("owner_name", "").strip()
        business_type = request.form.get("business_type", "").strip()
        phone = request.form.get("phone", "").strip()
        email = request.form.get("email", "").strip()

        cur.execute("""
            UPDATE businesses
            SET business_name=%s, owner_name=%s, business_type=%s,
                phone=%s, email=%s
            WHERE business_id=%s
        """, (business_name, owner_name, business_type, phone, email, business_id))
        conn.commit()
        cur.close()
        conn.close()
        return redirect("/businesses")

    cur.execute("""
        SELECT business_id, business_name, owner_name, business_type,
               phone, email, status
        FROM businesses WHERE business_id = %s
    """, (business_id,))
    business = cur.fetchone()
    cur.close()
    conn.close()

    if business is None:
        return redirect("/businesses")

    return render_template("edit_business.html",
                           business=business,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/businesses/toggle/<int:business_id>", methods=["POST"])
def toggle_business(business_id):
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        UPDATE businesses
        SET status = CASE WHEN status='active' THEN 'inactive' ELSE 'active' END
        WHERE business_id = %s RETURNING status
    """, (business_id,))
    changed = cur.fetchone()
    if changed:
        cur.execute("UPDATE business_licenses SET status=%s, updated_at=CURRENT_TIMESTAMP WHERE business_id=%s",
                    ("active" if changed[0] == "active" else "inactive", business_id))
    conn.commit()
    cur.close()
    conn.close()
    return redirect("/businesses")


@app.route("/businesses/delete/<int:business_id>", methods=["POST"])
def delete_business(business_id):
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM businesses WHERE business_id = %s", (business_id,))
        conn.commit()
    except Exception:
        conn.rollback()
    cur.close()
    conn.close()
    return redirect("/businesses")
