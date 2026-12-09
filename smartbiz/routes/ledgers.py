"""SmartBiz routes: ledgers."""
import logging

from flask import redirect, render_template, request, session

from smartbiz.core import app, current_business_id, login_required, safe_float
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.ledgers")


# =========================================================
# CUSTOMER LEDGER
# =========================================================

@app.route("/ledger")
def ledger():
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT business_id, business_name FROM businesses WHERE business_id=%s",
                (session.get("business_id"),))
    businesses_data = cur.fetchall()

    business_filter = str(session.get("business_id"))

    if business_filter:
        cur.execute("""
            SELECT MAX(s.customer_name), s.customer_phone,
                   SUM(s.total_amount),
                   SUM(COALESCE(s.paid_amount, 0)),
                   SUM(COALESCE(s.due_amount, 0)),
                   COUNT(*)
            FROM sales s
            WHERE s.business_id = %s
              AND s.customer_phone IS NOT NULL
              AND s.customer_phone != ''
            GROUP BY s.customer_phone
            HAVING SUM(COALESCE(s.due_amount, 0)) > 0
            ORDER BY SUM(COALESCE(s.due_amount, 0)) DESC
        """, (business_filter,))
    else:
        cur.execute("""
            SELECT MAX(s.customer_name), s.customer_phone,
                   SUM(s.total_amount),
                   SUM(COALESCE(s.paid_amount, 0)),
                   SUM(COALESCE(s.due_amount, 0)),
                   COUNT(*)
            FROM sales s
            WHERE s.customer_phone IS NOT NULL
              AND s.customer_phone != ''
            GROUP BY s.customer_phone
            HAVING SUM(COALESCE(s.due_amount, 0)) > 0
            ORDER BY SUM(COALESCE(s.due_amount, 0)) DESC
        """)

    customers = cur.fetchall()

    cur.execute("SELECT COALESCE(SUM(due_amount),0) FROM sales WHERE due_amount>0 AND business_id=%s",
                (session.get("business_id"),))
    total_due = cur.fetchone()[0]

    cur.close()
    conn.close()

    return render_template("ledger.html",
                           businesses=businesses_data,
                           customers=customers,
                           total_due=total_due,
                           business_filter=business_filter,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/ledger/customer")
def ledger_customer():
    if not login_required():
        return redirect("/login")

    phone = request.args.get("phone", "").strip()
    if not phone:
        return redirect("/ledger")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT MAX(s.customer_name), s.customer_phone,
               SUM(s.total_amount), SUM(COALESCE(s.paid_amount, 0)),
               SUM(COALESCE(s.due_amount, 0))
        FROM sales s
        WHERE s.customer_phone = %s AND s.business_id=%s
        GROUP BY s.customer_phone
    """, (phone, session.get("business_id")))
    customer = cur.fetchone()

    if customer is None:
        cur.close()
        conn.close()
        return redirect("/ledger")

    cur.execute("""
        SELECT s.sale_id, b.business_name, s.total_amount,
               COALESCE(s.paid_amount, 0), COALESCE(s.due_amount, 0),
               COALESCE(s.payment_status, 'paid'), s.created_at
        FROM sales s
        JOIN businesses b ON s.business_id = b.business_id
        WHERE s.customer_phone = %s AND s.business_id=%s
        ORDER BY s.sale_id DESC
    """, (phone, session.get("business_id")))
    sales = cur.fetchall()

    cur.execute("""
        SELECT payment_id, amount, payment_method, notes, created_at
        FROM payment_history
        WHERE customer_phone = %s AND business_id=%s
        ORDER BY payment_id DESC
    """, (phone, session.get("business_id")))
    payments = cur.fetchall()

    cur.close()
    conn.close()

    return render_template("ledger_customer.html",
                           customer=customer,
                           sales=sales,
                           payments=payments,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/ledger/receive-payment", methods=["POST"])
def receive_payment():
    if not login_required():
        return redirect("/ledger")

    sale_id = request.form.get("sale_id")
    amount_text = request.form.get("amount", "0")
    method = request.form.get("payment_method", "cash").lower()

    try:
        amount = safe_float(amount_text)
        if amount <= 0 or not sale_id:
            raise ValueError
    except (ValueError, TypeError):
        return redirect("/ledger")

    conn = get_connection()
    cur = conn.cursor()
    customer_phone = None

    try:
        cur.execute("""
            SELECT business_id, customer_name, customer_phone,
                   total_amount, COALESCE(paid_amount, 0),
                   COALESCE(due_amount, 0)
            FROM sales WHERE sale_id=%s AND business_id=%s FOR UPDATE
        """, (sale_id, session.get("business_id")))
        sale = cur.fetchone()

        if not sale:
            conn.rollback()
            cur.close()
            conn.close()
            return redirect("/ledger")

        business_id, cname, cphone, total, paid, due = sale
        total = float(total or 0)
        paid = float(paid or 0)
        due = float(due or 0)
        customer_phone = cphone

        if amount > due:
            amount = due

        new_paid = paid + amount
        new_due = total - new_paid

        if new_due <= 0:
            new_due = 0
            new_paid = total
            new_status = "paid"
        else:
            new_status = "partial"

        cur.execute("""
            UPDATE sales
            SET paid_amount = %s, due_amount = %s, payment_status = %s
            WHERE sale_id=%s AND business_id=%s
        """, (new_paid, new_due, new_status, sale_id, session.get("business_id")))

        cur.execute("""
            INSERT INTO payment_history
            (sale_id, business_id, customer_name, customer_phone,
             amount, payment_method, notes)
            VALUES (%s, %s, %s, %s, %s, %s, 'Payment received')
        """, (sale_id, business_id, cname, cphone, amount, method))

        conn.commit()
        log.info("PAYMENT RECEIVED: sale=%s amount=%.2f" % (sale_id, amount))

    except Exception:
        log.exception("Payment error")
        conn.rollback()

    cur.close()
    conn.close()

    if customer_phone:
        return redirect("/ledger/customer?phone=" + customer_phone)
    return redirect("/ledger")


# =========================================================
# SUPPLIER LEDGER
# =========================================================

@app.route("/supplier-ledger")
def supplier_ledger():
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT business_id, business_name FROM businesses WHERE business_id=%s",
                (session.get("business_id"),))
    businesses_data = cur.fetchall()

    business_filter = str(session.get("business_id"))

    if business_filter:
        cur.execute("""
            SELECT supplier_name, supplier_phone,
                   SUM(total_amount),
                   SUM(COALESCE(paid_amount, 0)),
                   SUM(COALESCE(due_amount, 0)),
                   COUNT(*)
            FROM purchases
            WHERE business_id = %s
              AND supplier_phone IS NOT NULL
              AND supplier_phone != ''
            GROUP BY supplier_name, supplier_phone
            HAVING SUM(COALESCE(due_amount, 0)) > 0
            ORDER BY SUM(COALESCE(due_amount, 0)) DESC
        """, (business_filter,))
    else:
        cur.execute("""
            SELECT supplier_name, supplier_phone,
                   SUM(total_amount),
                   SUM(COALESCE(paid_amount, 0)),
                   SUM(COALESCE(due_amount, 0)),
                   COUNT(*)
            FROM purchases
            WHERE supplier_phone IS NOT NULL
              AND supplier_phone != ''
            GROUP BY supplier_name, supplier_phone
            HAVING SUM(COALESCE(due_amount, 0)) > 0
            ORDER BY SUM(COALESCE(due_amount, 0)) DESC
        """)

    suppliers = cur.fetchall()

    cur.execute("SELECT COALESCE(SUM(due_amount),0) FROM purchases WHERE due_amount>0 AND business_id=%s",
                (session.get("business_id"),))
    total_payable = cur.fetchone()[0]

    cur.execute("SELECT COALESCE(SUM(total_amount),0) FROM purchases WHERE status='completed' AND business_id=%s",
                (session.get("business_id"),))
    total_purchases = cur.fetchone()[0]

    cur.close()
    conn.close()

    return render_template("supplier_ledger.html",
                           businesses=businesses_data,
                           suppliers=suppliers,
                           total_payable=total_payable,
                           total_purchases=total_purchases,
                           business_filter=business_filter,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/supplier-ledger/detail")
def supplier_ledger_detail():
    if not login_required():
        return redirect("/login")

    phone = request.args.get("phone", "").strip()
    if not phone:
        return redirect("/supplier-ledger")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT p.purchase_id, b.business_name, p.supplier_name,
               p.supplier_phone, p.total_amount,
               COALESCE(p.paid_amount, 0),
               COALESCE(p.due_amount, 0),
               p.status, p.created_at
        FROM purchases p
        JOIN businesses b ON p.business_id = b.business_id
        WHERE p.supplier_phone = %s AND p.business_id=%s
        ORDER BY p.purchase_id DESC
    """, (phone, session.get("business_id")))
    purchases = cur.fetchall()

    cur.close()
    conn.close()

    return render_template("supplier_ledger_detail.html",
                           phone=phone,
                           purchases=purchases,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/supplier-ledger/receive-payment", methods=["POST"])
def supplier_receive_payment():
    if not login_required():
        return redirect("/login")
    try:
        purchase_id = int(request.form.get("purchase_id"))
        amount = safe_float(request.form.get("amount") or 0)
        method = request.form.get("payment_method", "cash").strip().lower()
        if amount <= 0 or method not in ("cash", "bank", "card", "online"):
            raise ValueError
    except (TypeError, ValueError):
        return redirect("/supplier-ledger")
    conn = get_connection(); cur = conn.cursor()
    try:
        cur.execute("""
            SELECT supplier_name,supplier_phone,total_amount,COALESCE(paid_amount,0),COALESCE(due_amount,0)
            FROM purchases WHERE purchase_id=%s AND business_id=%s FOR UPDATE
        """, (purchase_id, current_business_id(cur)))
        purchase = cur.fetchone()
        if not purchase:
            conn.rollback(); return redirect("/supplier-ledger")
        supplier_name,supplier_phone,total,paid,due = purchase
        amount = min(amount, float(due or 0))
        if amount <= 0:
            conn.rollback(); return redirect("/supplier-ledger")
        new_paid = float(paid or 0) + amount
        new_due = max(0.0, float(total or 0) - new_paid)
        status = "paid" if new_due == 0 else "partial"
        cur.execute("""UPDATE purchases SET paid_amount=%s,due_amount=%s,payment_status=%s
                       WHERE purchase_id=%s AND business_id=%s""",
                    (new_paid,new_due,status,purchase_id,current_business_id(cur)))
        cur.execute("""INSERT INTO supplier_payment_history
            (purchase_id,business_id,supplier_name,supplier_phone,amount,payment_method,notes)
            VALUES (%s,%s,%s,%s,%s,%s,'Outstanding supplier payment')""",
            (purchase_id,current_business_id(cur),supplier_name,supplier_phone,amount,method))
        conn.commit()
    except Exception:
        conn.rollback(); log.exception("Supplier payment error")
    finally:
        cur.close(); conn.close()
    return redirect("/supplier-ledger/detail?phone=" + (request.form.get("phone") or ""))
