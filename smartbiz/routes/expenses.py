"""SmartBiz routes: expenses."""
import logging

from flask import redirect, render_template, request, session

from smartbiz.core import app, login_required, safe_float
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.expenses")


# =========================================================
# EXPENSES
# =========================================================

@app.route("/expenses", methods=["GET", "POST"])
def expenses():
    if not login_required():
        return redirect("/login")

    from datetime import date as date_type

    conn = get_connection()
    cur = conn.cursor()

    if request.method == "POST":
        try:
            business_id = session.get("business_id")
            category = request.form.get("category", "").strip()
            description = request.form.get("description", "").strip()
            amount = safe_float(request.form.get("amount", "0"))
            expense_date = request.form.get("expense_date") or None

            if not business_id or not category or amount <= 0:
                raise ValueError

            cur.execute("""
                INSERT INTO expenses
                (business_id, category, description, amount, expense_date)
                VALUES (%s, %s, %s, %s, COALESCE(%s::date, CURRENT_DATE))
            """, (business_id, category, description, amount, expense_date))
            conn.commit()
        except (ValueError, TypeError):
            conn.rollback()
        except Exception:
            log.exception("Expense error")
            conn.rollback()
        cur.close()
        conn.close()
        return redirect("/expenses")

    cur.execute("SELECT business_id, business_name FROM businesses WHERE business_id=%s AND status='active'",
                (session.get("business_id"),))
    businesses_data = cur.fetchall()

    # Filters
    search = request.args.get("search", "").strip()
    year_filter = request.args.get("year", "").strip()
    month_filter = request.args.get("month", "").strip()

    conditions = []
    params = []

    if search:
        conditions.append("""(
            e.category ILIKE %s
            OR COALESCE(e.description, '') ILIKE %s
            OR b.business_name ILIKE %s
        )""")
        params.extend([f"%{search}%"] * 3)

    if year_filter:
        conditions.append("EXTRACT(YEAR FROM e.expense_date) = %s")
        params.append(year_filter)

    if month_filter:
        conditions.append("EXTRACT(MONTH FROM e.expense_date) = %s")
        params.append(month_filter)

    conditions.append("e.business_id = %s")
    params.append(session.get("business_id"))
    where_clause = "WHERE " + " AND ".join(conditions)

    cur.execute("""
        SELECT e.expense_id, b.business_name, e.category, e.description,
               e.amount, e.expense_date, e.created_at
        FROM expenses e JOIN businesses b ON b.business_id = e.business_id
        """ + where_clause + " ORDER BY e.expense_id DESC", params)
    rows = cur.fetchall()

    # Available years
    cur.execute("""
        SELECT DISTINCT EXTRACT(YEAR FROM expense_date)::int AS y
        FROM expenses WHERE business_id=%s ORDER BY y DESC
    """, (session.get("business_id"),))
    available_years = [r[0] for r in cur.fetchall()]

    # Stats
    cur.execute("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE business_id=%s", (session.get("business_id"),))
    total_expenses = cur.fetchone()[0]

    cur.execute("""
        SELECT COALESCE(SUM(amount),0) FROM expenses
        WHERE expense_date = CURRENT_DATE AND business_id=%s
    """, (session.get("business_id"),))
    today_expenses = cur.fetchone()[0]

    cur.execute("""
        SELECT COALESCE(SUM(amount),0) FROM expenses
        WHERE EXTRACT(YEAR FROM expense_date) = EXTRACT(YEAR FROM CURRENT_DATE)
        AND EXTRACT(MONTH FROM expense_date) = EXTRACT(MONTH FROM CURRENT_DATE)
        AND business_id=%s
    """, (session.get("business_id"),))
    month_expenses = cur.fetchone()[0]

    cur.execute("""
        SELECT COALESCE(SUM(amount),0) FROM expenses
        WHERE EXTRACT(YEAR FROM expense_date) = EXTRACT(YEAR FROM CURRENT_DATE)
          AND business_id=%s
    """, (session.get("business_id"),))
    year_expenses = cur.fetchone()[0]

    filtered_total = sum(float(r[4] or 0) for r in rows)

    cur.close()
    conn.close()

    return render_template("expenses.html",
                           businesses=businesses_data,
                           expenses=rows,
                           search=search,
                           today=str(date_type.today()),
                           year_filter=year_filter,
                           month_filter=month_filter,
                           available_years=available_years,
                           total_expenses=total_expenses,
                           today_expenses=today_expenses,
                           month_expenses=month_expenses,
                           year_expenses=year_expenses,
                           filtered_total=filtered_total,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/expenses/delete/<int:expense_id>", methods=["POST"])
def delete_expense(expense_id):
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM expenses WHERE expense_id=%s AND business_id=%s",
                (expense_id, session.get("business_id")))
    conn.commit()
    cur.close()
    conn.close()
    return redirect("/expenses")
