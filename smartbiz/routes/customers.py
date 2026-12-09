"""SmartBiz Customers Management"""
import logging

from flask import Blueprint, redirect, render_template, request, session

from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.customers")

customers_bp = Blueprint("customers", __name__)


def login_required():
    return "user_id" in session


def customer_access_allowed():
    return (
        login_required()
        and session.get("role") != "super_admin"
        and session.get("business_id") is not None
    )


def customer_scope(alias="c"):
    business_id = session.get("business_id")

    if session.get("role") == "super_admin" or business_id is None:
        return " AND 1 = 0", []

    return f" AND {alias}.business_id = %s", [business_id]


def parse_customer_form():
    customer_name = request.form.get("customer_name", "").strip()
    phone = request.form.get("phone", "").strip() or None
    email = request.form.get("email", "").strip() or None
    address = request.form.get("address", "").strip() or None

    if not customer_name:
        raise ValueError("Customer name is required.")

    if email and "@" not in email:
        raise ValueError("Please enter a valid email address.")

    return {
        "customer_name": customer_name,
        "phone": phone,
        "email": email,
        "address": address,
    }


@customers_bp.route("/customers")
def customers():
    if not login_required():
        return redirect("/login")

    if not customer_access_allowed():
        return redirect("/dashboard")

    search = request.args.get("search", "").strip()
    message = request.args.get("message", "")

    conn = get_connection()
    cur = conn.cursor()

    try:
        scope_sql, scope_params = customer_scope("c")

        if search:
            cur.execute("""
                SELECT c.customer_id, c.customer_name, c.phone,
                       c.email, c.address, c.status, c.created_at
                FROM customers c
                WHERE (
                    c.customer_name ILIKE %s
                    OR COALESCE(c.phone, '') ILIKE %s
                    OR COALESCE(c.email, '') ILIKE %s
                )
            """ + scope_sql + " ORDER BY c.customer_id DESC",
                [f"%{search}%"] * 3 + scope_params)
        else:
            cur.execute("""
                SELECT c.customer_id, c.customer_name, c.phone,
                       c.email, c.address, c.status, c.created_at
                FROM customers c
                WHERE 1 = 1
            """ + scope_sql + " ORDER BY c.customer_id DESC",
                scope_params)

        customers_data = cur.fetchall()

    finally:
        cur.close()
        conn.close()

    return render_template(
        "customers.html",
        customers=customers_data,
        search=search,
        message=message,
        full_name=session.get("full_name"),
        role=session.get("role"),
    )


@customers_bp.route("/customers/add", methods=["POST"])
def add_customer():
    if not login_required():
        return redirect("/login")

    if not customer_access_allowed():
        return redirect("/dashboard")

    conn = get_connection()
    cur = conn.cursor()

    try:
        data = parse_customer_form()
        business_id = session.get("business_id")

        cur.execute("""
            SELECT business_id
            FROM businesses
            WHERE business_id = %s AND status = 'active'
        """, (business_id,))

        if cur.fetchone() is None:
            conn.rollback()
            return redirect(
                "/customers?message=Your+business+is+not+active."
            )

        cur.execute("""
            INSERT INTO customers
                (business_id, customer_name, phone, email, address, status)
            VALUES (%s, %s, %s, %s, %s, 'active')
        """, (
            business_id,
            data["customer_name"],
            data["phone"],
            data["email"],
            data["address"],
        ))

        conn.commit()
        message = "Customer added successfully."

    except ValueError as exc:
        conn.rollback()
        message = str(exc)

    except Exception:
        conn.rollback()
        log.exception("Add customer error")
        message = "Could not add customer. Please check the information."

    finally:
        cur.close()
        conn.close()

    from urllib.parse import quote
    return redirect("/customers?message=" + quote(message))


@customers_bp.route("/customers/details/<int:customer_id>")
def customer_details(customer_id):
    if not login_required():
        return redirect("/login")

    if not customer_access_allowed():
        return redirect("/dashboard")

    conn = get_connection()
    cur = conn.cursor()

    try:
        scope_sql, scope_params = customer_scope("c")

        cur.execute("""
            SELECT c.customer_id, c.customer_name, c.phone,
                   c.email, c.address, c.status, c.created_at
            FROM customers c
            WHERE c.customer_id = %s
        """ + scope_sql, [customer_id] + scope_params)

        customer = cur.fetchone()

    finally:
        cur.close()
        conn.close()

    if customer is None:
        return redirect("/customers?message=Customer+not+found.")

    return render_template(
        "customer_details.html",
        customer=customer,
        full_name=session.get("full_name"),
        role=session.get("role"),
    )


@customers_bp.route(
    "/customers/edit/<int:customer_id>",
    methods=["GET", "POST"]
)
def edit_customer(customer_id):
    if not login_required():
        return redirect("/login")

    if not customer_access_allowed():
        return redirect("/dashboard")

    conn = get_connection()
    cur = conn.cursor()

    try:
        scope_sql, scope_params = customer_scope("c")

        if request.method == "POST":
            data = parse_customer_form()

            cur.execute("""
                UPDATE customers c
                SET customer_name = %s,
                    phone = %s,
                    email = %s,
                    address = %s
                WHERE c.customer_id = %s
            """ + scope_sql, [
                data["customer_name"],
                data["phone"],
                data["email"],
                data["address"],
                customer_id,
            ] + scope_params)

            if cur.rowcount == 0:
                conn.rollback()
                return redirect("/customers?message=Customer+not+found.")

            conn.commit()
            return redirect(
                "/customers?message=Customer+updated+successfully."
            )

        cur.execute("""
            SELECT c.customer_id, c.customer_name, c.phone,
                   c.email, c.address, c.status
            FROM customers c
            WHERE c.customer_id = %s
        """ + scope_sql, [customer_id] + scope_params)

        customer = cur.fetchone()

    except ValueError as exc:
        conn.rollback()
        from urllib.parse import quote
        return redirect("/customers?message=" + quote(str(exc)))

    except Exception:
        conn.rollback()
        log.exception("Edit customer error")
        return redirect("/customers?message=Could+not+update+customer.")

    finally:
        cur.close()
        conn.close()

    if customer is None:
        return redirect("/customers?message=Customer+not+found.")

    return render_template(
        "edit_customer.html",
        customer=customer,
        full_name=session.get("full_name"),
        role=session.get("role"),
    )


@customers_bp.route(
    "/customers/toggle/<int:customer_id>",
    methods=["POST"]
)
def toggle_customer(customer_id):
    if not login_required():
        return redirect("/login")

    if not customer_access_allowed():
        return redirect("/dashboard")

    conn = get_connection()
    cur = conn.cursor()

    try:
        scope_sql, scope_params = customer_scope("c")

        cur.execute("""
            UPDATE customers c
            SET status = CASE
                WHEN c.status = 'active' THEN 'inactive'
                ELSE 'active'
            END
            WHERE c.customer_id = %s
        """ + scope_sql, [customer_id] + scope_params)

        if cur.rowcount == 0:
            conn.rollback()
            return redirect("/customers?message=Customer+not+found.")

        conn.commit()

    except Exception:
        conn.rollback()
        log.exception("Toggle customer error")
        return redirect(
            "/customers?message=Could+not+change+customer+status."
        )

    finally:
        cur.close()
        conn.close()

    return redirect("/customers?message=Customer+status+updated.")


@customers_bp.route(
    "/customers/delete/<int:customer_id>",
    methods=["POST"]
)
def delete_customer(customer_id):
    if not login_required():
        return redirect("/login")

    if not customer_access_allowed():
        return redirect("/dashboard")

    conn = get_connection()
    cur = conn.cursor()

    try:
        scope_sql, scope_params = customer_scope("c")

        cur.execute(
            "DELETE FROM customers c WHERE c.customer_id = %s" + scope_sql,
            [customer_id] + scope_params,
        )

        if cur.rowcount == 0:
            conn.rollback()
            return redirect("/customers?message=Customer+not+found.")

        conn.commit()
        message = "Customer deleted successfully."

    except Exception:
        conn.rollback()
        log.exception("Delete customer error")
        message = "Could not delete customer. Please try again."

    finally:
        cur.close()
        conn.close()

    from urllib.parse import quote
    return redirect("/customers?message=" + quote(message))