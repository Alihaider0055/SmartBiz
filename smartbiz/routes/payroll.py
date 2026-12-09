"""SmartBiz routes: payroll."""
import logging

from flask import redirect, render_template, request, session

from smartbiz.core import app, current_business_id, login_required, safe_float
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.payroll")


# =========================================================
# STAFF PAYROLL
# =========================================================

@app.route("/payroll")
def payroll():
    if not login_required():
        return redirect("/login")
    business_id = current_business_id()
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT u.user_id, u.full_name, u.username, u.role, u.phone,
                   COALESCE(p.monthly_salary, 0), p.effective_from, p.status
            FROM users u
            LEFT JOIN staff_payroll p ON p.user_id=u.user_id AND p.business_id=u.business_id
            WHERE u.business_id=%s AND u.role IN ('manager','staff','cashier')
            ORDER BY u.full_name
        """, (business_id,))
        staff_rows = cur.fetchall()
        cur.execute("""
            SELECT t.transaction_id, u.full_name, t.transaction_type, t.amount,
                   t.period_month, t.payment_date, t.payment_method, t.notes
            FROM staff_payroll_transactions t
            JOIN users u ON u.user_id=t.user_id AND u.business_id=t.business_id
            WHERE t.business_id=%s ORDER BY t.transaction_id DESC LIMIT 100
        """, (business_id,))
        transactions = cur.fetchall()
        cur.execute("""
            SELECT COALESCE(SUM(CASE WHEN transaction_type='salary' THEN amount ELSE 0 END),0),
                   COALESCE(SUM(CASE WHEN transaction_type='advance' THEN amount ELSE 0 END),0)
            FROM staff_payroll_transactions WHERE business_id=%s
              AND date_trunc('month', payment_date::timestamp)=date_trunc('month', CURRENT_DATE)
        """, (business_id,))
        salary_total, advance_total = cur.fetchone()
    finally:
        cur.close(); conn.close()
    return render_template("payroll.html", staff=staff_rows, transactions=transactions,
                           salary_total=salary_total, advance_total=advance_total,
                           full_name=session.get("full_name"), role=session.get("role"))


@app.route("/payroll/save", methods=["POST"])
def payroll_save():
    if not login_required():
        return redirect("/login")
    business_id = current_business_id()
    try:
        user_id = int(request.form.get("user_id"))
        salary = safe_float(request.form.get("monthly_salary") or 0)
        if salary < 0: raise ValueError
    except (TypeError, ValueError):
        return redirect("/payroll")
    conn = get_connection(); cur = conn.cursor()
    try:
        cur.execute("SELECT 1 FROM users WHERE user_id=%s AND business_id=%s AND role IN ('manager','staff','cashier')", (user_id, business_id))
        if not cur.fetchone():
            conn.rollback(); return redirect("/payroll")
        cur.execute("""
            INSERT INTO staff_payroll (business_id,user_id,monthly_salary,effective_from,status)
            VALUES (%s,%s,%s,COALESCE(%s::date,CURRENT_DATE),'active')
            ON CONFLICT (business_id,user_id) DO UPDATE
            SET monthly_salary=EXCLUDED.monthly_salary,effective_from=EXCLUDED.effective_from,status='active'
        """, (business_id,user_id,salary,request.form.get("effective_from") or None))
        conn.commit()
    except Exception:
        conn.rollback(); log.exception("Payroll save error")
    finally:
        cur.close(); conn.close()
    return redirect("/payroll")


@app.route("/payroll/transaction", methods=["POST"])
def payroll_transaction():
    if not login_required():
        return redirect("/login")
    business_id = current_business_id()
    try:
        user_id = int(request.form.get("user_id"))
        amount = safe_float(request.form.get("amount") or 0)
        transaction_type = request.form.get("transaction_type", "").strip().lower()
        if amount <= 0 or transaction_type not in ("salary", "advance", "deduction"):
            raise ValueError
    except (TypeError, ValueError):
        return redirect("/payroll")
    conn = get_connection(); cur = conn.cursor()
    try:
        cur.execute("SELECT full_name FROM users WHERE user_id=%s AND business_id=%s AND role IN ('manager','staff','cashier')", (user_id,business_id))
        staff_row = cur.fetchone()
        if not staff_row:
            conn.rollback(); return redirect("/payroll")
        period = request.form.get("period_month") or None
        method = request.form.get("payment_method", "cash").strip().lower()
        notes = request.form.get("notes", "").strip()
        cur.execute("""
            INSERT INTO staff_payroll_transactions
                (business_id,user_id,transaction_type,amount,period_month,payment_method,notes)
            VALUES (%s,%s,%s,%s,%s::date,%s,%s)
        """, (business_id,user_id,transaction_type,amount,period,method,notes))
        if transaction_type in ("salary", "advance"):
            category = "Staff Salary" if transaction_type == "salary" else "Staff Advance"
            cur.execute("""
                INSERT INTO expenses (business_id,category,description,amount,expense_date)
                VALUES (%s,%s,%s,%s,CURRENT_DATE)
            """, (business_id,category,staff_row[0] + (" - " + notes if notes else ""),amount))
        conn.commit()
    except Exception:
        conn.rollback(); log.exception("Payroll transaction error")
    finally:
        cur.close(); conn.close()
    return redirect("/payroll")
