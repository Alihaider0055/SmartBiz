"""SmartBiz routes: users (business staff accounts)."""
import logging

import psycopg2
from flask import flash, redirect, render_template, request, session, url_for
from werkzeug.security import generate_password_hash

from smartbiz import security
from smartbiz.core import OWNER_ROLES, app, log_action, login_required
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.users")


# =========================================================
# USERS
# =========================================================


@app.route("/users")
def users():
    if not login_required():
        return redirect("/login")

    search = request.args.get("search", "").strip()
    conn = get_connection()
    cur = conn.cursor()

    if session.get("role") == "super_admin":
        scope_sql, scope_params = "", []
    else:
        scope_sql, scope_params = " AND u.business_id=%s", [
            session.get("business_id")
        ]

    if search:
        cur.execute("""
            SELECT u.user_id, u.business_id, b.business_name, u.username,
                   u.full_name, u.role, u.status, u.created_at
            FROM users u
            LEFT JOIN businesses b ON u.business_id = b.business_id
            WHERE (u.username ILIKE %s OR u.full_name ILIKE %s
               OR u.role ILIKE %s OR b.business_name ILIKE %s)
        """ + scope_sql + " ORDER BY u.user_id DESC",
            [f"%{search}%", f"%{search}%", f"%{search}%", f"%{search}%"] + scope_params
        )
    else:
        cur.execute("""
            SELECT u.user_id, u.business_id, b.business_name, u.username,
                   u.full_name, u.role, u.status, u.created_at
            FROM users u
            LEFT JOIN businesses b ON u.business_id = b.business_id
            WHERE 1=1
        """ + scope_sql + " ORDER BY u.user_id DESC", scope_params)

    users_data = cur.fetchall()

    if session.get("role") == "super_admin":
        cur.execute("""
            SELECT business_id, business_name, status
            FROM businesses ORDER BY business_name
        """)
    else:
        cur.execute("""
            SELECT business_id, business_name, status
            FROM businesses WHERE business_id=%s
        """, (session.get("business_id"),))

    businesses_data = cur.fetchall()

    admin_count = 0
    manager_count = 0
    staff_count = 0

    for role_name in ("admin", "manager", "staff"):
        cur.execute(
            "SELECT COUNT(*) FROM users u WHERE u.role=%s" + scope_sql,
            [role_name] + scope_params
        )
        count = cur.fetchone()[0]

        if role_name == "admin":
            admin_count = count
        elif role_name == "manager":
            manager_count = count
        else:
            staff_count = count

    cur.close()
    conn.close()

    return render_template(
        "users.html",
        users=users_data,
        businesses=businesses_data,
        search=search,
        admin_count=admin_count,
        manager_count=manager_count,
        staff_count=staff_count,
        full_name=session.get("full_name"),
        role=session.get("role")
    )




STAFF_ROLES = ("manager", "staff", "cashier")


def _staff_form():
    return {
        "username": request.form.get("username", "").strip()[:80],
        "full_name": request.form.get("full_name", "").strip()[:150],
        "email": (request.form.get("email", "").strip().lower() or None),
        "phone": request.form.get("phone", "").strip()[:40] or None,
        "address": request.form.get("address", "").strip() or None,
        "designation": request.form.get("designation", "").strip()[:100] or None,
        "joining_date": request.form.get("joining_date") or None,
        "role": request.form.get("role", "staff").strip(),
    }


@app.route("/users/add", methods=["POST"])
def add_user():
    business_id = session.get("business_id")
    form = _staff_form()
    password = request.form.get("password", "")
    if form["role"] not in STAFF_ROLES:
        form["role"] = "staff"
    if not form["username"] or not form["full_name"] or not password:
        flash("Username, full name and password are required.", "error")
        return redirect("/users")
    problem = security.password_problem(password, form["username"], form["email"])
    if problem:
        flash(problem, "error")
        return redirect("/users")

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO users
            (business_id, username, email, password_hash, full_name, role, status,
             phone, address, designation, joining_date)
            VALUES (%s, %s, %s, %s, %s, %s, 'active', %s, %s, %s, %s)
            RETURNING user_id
        """, (business_id, form["username"], form["email"], generate_password_hash(password),
              form["full_name"], form["role"], form["phone"], form["address"],
              form["designation"], form["joining_date"]))
        new_id = cur.fetchone()[0]
        conn.commit()
        log_action("create_user", "user", new_id, "Staff account created: " + form["username"])
        flash("Staff account created for " + form["full_name"] + ".", "success")
    except psycopg2.errors.UniqueViolation:
        conn.rollback()
        flash("That username or email is already in use.", "error")
    except Exception:
        conn.rollback()
        log.exception("Add user failed")
        flash("The staff account could not be created. Check the details and try again.", "error")
    finally:
        cur.close()
        conn.close()
    return redirect("/users")


@app.route("/users/details/<int:user_id>")
def user_details(user_id):
    if not login_required():
        return redirect("/users")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT u.user_id, u.business_id, b.business_name, u.username,
               u.full_name, u.role, u.status, u.created_at,
               u.phone, u.address, u.designation, u.joining_date
        FROM users u LEFT JOIN businesses b ON u.business_id = b.business_id
        WHERE u.user_id = %s
    """, (user_id,))
    user = cur.fetchone()
    cur.close()
    conn.close()

    if user is None or (session.get("role") != "super_admin" and user[1] != session.get("business_id")):
        return redirect("/users")

    return render_template("user_details.html",
                           user=user,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/users/edit/<int:user_id>", methods=["GET", "POST"])
def edit_user(user_id):
    business_id = session.get("business_id")
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""SELECT user_id, business_id, username, full_name, role, status,
                              phone, address, designation, joining_date, email
                       FROM users WHERE user_id=%s AND business_id=%s""", (user_id, business_id))
        user = cur.fetchone()
        if user is None or user[4] == "super_admin":
            return redirect("/users")

        is_owner_account = user[4] in OWNER_ROLES
        if request.method == "POST":
            form = _staff_form()
            password = request.form.get("password", "")
            # The owner/admin role can never be changed from this screen; this
            # also stops an owner from accidentally demoting themselves.
            role = user[4] if is_owner_account else (form["role"] if form["role"] in STAFF_ROLES else "staff")
            if not form["username"] or not form["full_name"]:
                flash("Username and full name are required.", "error")
                return redirect(url_for("edit_user", user_id=user_id))
            if password:
                problem = security.password_problem(password, form["username"], form["email"] or user[10])
                if problem:
                    flash(problem, "error")
                    return redirect(url_for("edit_user", user_id=user_id))
            email = form["email"] if "email" in request.form else user[10]
            try:
                cur.execute("""
                    UPDATE users
                    SET username=%s, full_name=%s, role=%s, email=%s, phone=%s, address=%s,
                        designation=%s, joining_date=%s,
                        password_hash = COALESCE(%s, password_hash),
                        session_version = session_version + CASE WHEN %s OR role <> %s THEN 1 ELSE 0 END
                    WHERE user_id=%s AND business_id=%s
                """, (form["username"], form["full_name"], role, email, form["phone"], form["address"],
                      form["designation"], form["joining_date"],
                      generate_password_hash(password) if password else None,
                      bool(password), role, user_id, business_id))
                conn.commit()
            except psycopg2.errors.UniqueViolation:
                conn.rollback()
                flash("That username or email is already in use.", "error")
                return redirect(url_for("edit_user", user_id=user_id))
            if user_id == session.get("user_id"):
                # Keep the editor signed in after changing their own password.
                cur.execute("SELECT session_version, username, full_name FROM users WHERE user_id=%s", (user_id,))
                sv, uname, fname = cur.fetchone()
                session["sv"], session["username"], session["full_name"] = sv, uname, fname
            log_action("edit_user", "user", user_id, "User updated: " + form["username"])
            flash("User details saved.", "success")
            return redirect("/users")

        cur.execute("SELECT business_id, business_name, status FROM businesses WHERE business_id=%s", (business_id,))
        businesses_data = cur.fetchall()
    finally:
        cur.close()
        conn.close()

    return render_template("edit_user.html",
                           user=user,
                           businesses=businesses_data,
                           is_owner_account=is_owner_account,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


def _target_staff(cur, user_id):
    cur.execute("SELECT role FROM users WHERE user_id=%s AND business_id=%s",
                (user_id, session.get("business_id")))
    row = cur.fetchone()
    return row[0] if row else None


@app.route("/users/toggle/<int:user_id>", methods=["POST"])
def toggle_user(user_id):
    if user_id == session.get("user_id"):
        flash("You cannot deactivate your own account.", "error")
        return redirect("/users")
    conn = get_connection()
    cur = conn.cursor()
    try:
        target_role = _target_staff(cur, user_id)
        if target_role is None or target_role in OWNER_ROLES or target_role == "super_admin":
            flash("This account cannot be changed here.", "error")
            return redirect("/users")
        cur.execute("""
            UPDATE users
            SET status = CASE WHEN status='active' THEN 'inactive' ELSE 'active' END,
                session_version = session_version + 1
            WHERE user_id = %s AND business_id = %s
            RETURNING status
        """, (user_id, session.get("business_id")))
        new_status = cur.fetchone()[0]
        conn.commit()
        log_action("toggle_user", "user", user_id, "User status changed to " + new_status)
        flash("User is now " + new_status + ".", "success")
    finally:
        cur.close()
        conn.close()
    return redirect("/users")


@app.route("/users/delete/<int:user_id>", methods=["POST"])
def delete_user(user_id):
    if user_id == session.get("user_id"):
        flash("You cannot delete your own account.", "error")
        return redirect("/users")
    conn = get_connection()
    cur = conn.cursor()
    try:
        target_role = _target_staff(cur, user_id)
        if target_role is None or target_role in OWNER_ROLES or target_role == "super_admin":
            flash("This account cannot be deleted here.", "error")
            return redirect("/users")
        cur.execute("DELETE FROM users WHERE user_id=%s AND business_id=%s", (user_id, session.get("business_id")))
        conn.commit()
        log_action("delete_user", "user", user_id, "User deleted")
        flash("User deleted.", "success")
    except Exception:
        conn.rollback()
        log.exception("Delete user failed")
        flash("The user could not be deleted.", "error")
    finally:
        cur.close()
        conn.close()
    return redirect("/users")
