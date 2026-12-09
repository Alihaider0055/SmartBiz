"""SmartBiz routes: reports."""
from flask import redirect, render_template, request, session

from smartbiz.core import app, login_required
from smartbiz.db import get_connection

# =========================================================
# REPORTS
# =========================================================


# =========================================================
# REPORTS
# =========================================================

@app.route("/reports")
def reports():
    if not login_required():
        return redirect("/login")

    start = request.args.get("start_date", "").strip()
    end = request.args.get("end_date", "").strip()

    conn = get_connection()
    cur = conn.cursor()

    tenant_business_id = session.get("business_id")
    sales_clause = " AND s.business_id = %s"
    purchase_clause = " AND p.business_id = %s"
    params = [tenant_business_id]
    if start:
        sales_clause += " AND s.created_at::date >= %s"
        purchase_clause += " AND p.created_at::date >= %s"
        params.append(start)
    if end:
        sales_clause += " AND s.created_at::date <= %s"
        purchase_clause += " AND p.created_at::date <= %s"
        params.append(end)

    cur.execute("""
        SELECT COALESCE(SUM(s.total_amount),0) FROM sales s
        WHERE s.status='completed'""" + sales_clause, params)
    sales_total = cur.fetchone()[0] or 0

    refund_clause = " AND r.business_id = %s"
    refund_params = [tenant_business_id]
    if start:
        refund_clause += " AND r.created_at::date >= %s"; refund_params.append(start)
    if end:
        refund_clause += " AND r.created_at::date <= %s"; refund_params.append(end)
    cur.execute("SELECT COALESCE(SUM(r.amount),0) FROM refunds r WHERE r.status='completed'" + refund_clause, refund_params)
    refund_total = cur.fetchone()[0] or 0

    cur.execute("""
        SELECT COUNT(*) FROM sales s
        WHERE s.status='completed'""" + sales_clause, params)
    sales_count = cur.fetchone()[0]

    cur.execute("""
        SELECT COALESCE(SUM(p.total_amount),0) FROM purchases p
        WHERE p.status='completed'""" + purchase_clause, params)
    purchase_total = cur.fetchone()[0] or 0

    cur.execute("""
        SELECT COUNT(*) FROM purchases p
        WHERE p.status='completed'""" + purchase_clause, params)
    purchase_count = cur.fetchone()[0]

    ex_clause = " AND business_id = %s"
    ex_params = [tenant_business_id]
    if start:
        ex_clause += " AND expense_date >= %s"
        ex_params.append(start)
    if end:
        ex_clause += " AND expense_date <= %s"
        ex_params.append(end)

    cur.execute("""
        SELECT COALESCE(SUM(amount),0) FROM expenses
        WHERE TRUE""" + ex_clause, ex_params)
    expense_total = cur.fetchone()[0] or 0

    cur.execute("""
        SELECT product_name, sku, stock_quantity, minimum_stock_level
        FROM products WHERE business_id=%s ORDER BY product_name
    """, (tenant_business_id,))
    stock_rows = cur.fetchall()

    cur.execute("""
        SELECT s.sale_id, b.business_name, s.customer_name,
               s.total_amount, s.payment_method, s.created_at
        FROM sales s
        JOIN businesses b ON b.business_id = s.business_id
        WHERE s.status='completed'""" + sales_clause + """
        ORDER BY s.sale_id DESC LIMIT 100
    """, params)
    sales_rows = cur.fetchall()

    cur.close()
    conn.close()

    return render_template("reports.html",
                           start_date=start,
                           end_date=end,
                           sales_total=sales_total,
                           refund_total=refund_total,
                           sales_count=sales_count,
                           purchase_total=purchase_total,
                           purchase_count=purchase_count,
                           expense_total=expense_total,
                           estimated_balance=float(sales_total or 0)
                           - float(purchase_total or 0)
                           - float(expense_total or 0),
                           stock_rows=stock_rows,
                           sales_rows=sales_rows,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


# =========================================================
# DAILY SUMMARY
# =========================================================

@app.route("/daily-summary")
def daily_summary():
    if not login_required():
        return redirect("/login")

    from datetime import date as date_type

    selected_date = request.args.get("date", "").strip()
    if not selected_date:
        selected_date = str(date_type.today())

    business_filter = str(session.get("business_id"))

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT business_id, business_name FROM businesses WHERE business_id=%s", (session.get("business_id"),))
    businesses_data = cur.fetchall()

    business_name = None
    if business_filter:
        cur.execute("SELECT business_name FROM businesses WHERE business_id = %s",
                    (business_filter,))
        row = cur.fetchone()
        if row:
            business_name = row[0]

    # Sales
    if business_filter:
        cur.execute("""
            SELECT COALESCE(SUM(total_amount), 0), COUNT(*)
            FROM sales WHERE status='completed'
              AND created_at::date = %s AND business_id = %s
        """, (selected_date, business_filter))
    else:
        cur.execute("""
            SELECT COALESCE(SUM(total_amount), 0), COUNT(*)
            FROM sales WHERE status='completed' AND created_at::date = %s
        """, (selected_date,))
    row = cur.fetchone()
    sales_total = row[0] or 0
    sales_count = row[1] or 0
    cur.execute("""
        SELECT COALESCE(SUM(amount),0) FROM refunds
        WHERE status='completed' AND created_at::date=%s AND business_id=%s
    """, (selected_date, business_filter))
    refund_total = cur.fetchone()[0] or 0

    # Purchases
    if business_filter:
        cur.execute("""
            SELECT COALESCE(SUM(total_amount), 0), COUNT(*)
            FROM purchases WHERE status='completed'
              AND created_at::date = %s AND business_id = %s
        """, (selected_date, business_filter))
    else:
        cur.execute("""
            SELECT COALESCE(SUM(total_amount), 0), COUNT(*)
            FROM purchases WHERE status='completed' AND created_at::date = %s
        """, (selected_date,))
    row = cur.fetchone()
    purchases_total = row[0] or 0
    purchases_count = row[1] or 0

    # Expenses
    if business_filter:
        cur.execute("""
            SELECT COALESCE(SUM(amount), 0), COUNT(*)
            FROM expenses WHERE expense_date = %s AND business_id = %s
        """, (selected_date, business_filter))
    else:
        cur.execute("""
            SELECT COALESCE(SUM(amount), 0), COUNT(*)
            FROM expenses WHERE expense_date = %s
        """, (selected_date,))
    row = cur.fetchone()
    expenses_total = row[0] or 0
    expenses_count = row[1] or 0

    # Sales list
    if business_filter:
        cur.execute("""
            SELECT s.sale_id, s.customer_name, b.business_name,
                   s.total_amount, COALESCE(s.paid_amount, 0),
                   COALESCE(s.due_amount, 0), s.payment_method, s.created_at
            FROM sales s JOIN businesses b ON s.business_id = b.business_id
            WHERE s.status='completed' AND s.created_at::date = %s
              AND s.business_id = %s
            ORDER BY s.sale_id DESC
        """, (selected_date, business_filter))
    else:
        cur.execute("""
            SELECT s.sale_id, s.customer_name, b.business_name,
                   s.total_amount, COALESCE(s.paid_amount, 0),
                   COALESCE(s.due_amount, 0), s.payment_method, s.created_at
            FROM sales s JOIN businesses b ON s.business_id = b.business_id
            WHERE s.status='completed' AND s.created_at::date = %s
            ORDER BY s.sale_id DESC
        """, (selected_date,))
    sales = cur.fetchall()

    # Purchases list
    if business_filter:
        cur.execute("""
            SELECT p.purchase_id, p.supplier_name, b.business_name,
                   p.total_amount, p.payment_method, p.created_at
            FROM purchases p JOIN businesses b ON p.business_id = b.business_id
            WHERE p.status='completed' AND p.created_at::date = %s
              AND p.business_id = %s
            ORDER BY p.purchase_id DESC
        """, (selected_date, business_filter))
    else:
        cur.execute("""
            SELECT p.purchase_id, p.supplier_name, b.business_name,
                   p.total_amount, p.payment_method, p.created_at
            FROM purchases p JOIN businesses b ON p.business_id = b.business_id
            WHERE p.status='completed' AND p.created_at::date = %s
            ORDER BY p.purchase_id DESC
        """, (selected_date,))
    purchases = cur.fetchall()

    # Expenses list
    if business_filter:
        cur.execute("""
            SELECT e.expense_id, e.category, e.description,
                   b.business_name, e.amount, e.expense_date
            FROM expenses e JOIN businesses b ON e.business_id = b.business_id
            WHERE e.expense_date = %s AND e.business_id = %s
            ORDER BY e.expense_id DESC
        """, (selected_date, business_filter))
    else:
        cur.execute("""
            SELECT e.expense_id, e.category, e.description,
                   b.business_name, e.amount, e.expense_date
            FROM expenses e JOIN businesses b ON e.business_id = b.business_id
            WHERE e.expense_date = %s
            ORDER BY e.expense_id DESC
        """, (selected_date,))
    expenses = cur.fetchall()

    cur.close()
    conn.close()

    net_profit = float(sales_total or 0) - float(purchases_total or 0) - float(expenses_total or 0)

    return render_template("daily_summary.html",
                           today=str(date_type.today()),
                           selected_date=selected_date,
                           sales_total=sales_total,
                           refund_total=refund_total,
                           sales_count=sales_count,
                           purchases_total=purchases_total,
                           purchases_count=purchases_count,
                           expenses_total=expenses_total,
                           expenses_count=expenses_count,
                           net_profit=net_profit,
                           sales=sales,
                           purchases=purchases,
                           expenses=expenses,
                           businesses=businesses_data,
                           business_filter=business_filter,
                           business_name=business_name,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


# =========================================================
# PROFIT / LOSS
# =========================================================

@app.route("/profit-loss")
def profit_loss():
    if not login_required():
        return redirect("/login")

    from datetime import date as date_type

    today = date_type.today()
    default_start = today.replace(day=1)

    start_date = request.args.get("start_date", "").strip() or str(default_start)
    end_date = request.args.get("end_date", "").strip() or str(today)
    business_filter = str(session.get("business_id"))

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT business_id, business_name FROM businesses WHERE business_id=%s", (session.get("business_id"),))
    businesses_data = cur.fetchall()

    business_name = None
    if business_filter:
        cur.execute("SELECT business_name FROM businesses WHERE business_id = %s",
                    (business_filter,))
        row = cur.fetchone()
        if row:
            business_name = row[0]

    params_sales = [start_date, end_date]
    sales_where = "s.status='completed' AND s.created_at::date BETWEEN %s AND %s"
    if business_filter:
        sales_where += " AND s.business_id = %s"
        params_sales.append(business_filter)

    cur.execute("SELECT COALESCE(SUM(s.total_amount),0) FROM sales s WHERE " + sales_where,
                params_sales)
    sales_total = cur.fetchone()[0] or 0

    refund_params = [start_date, end_date, session.get("business_id")]
    cur.execute("""
        SELECT COALESCE(SUM(r.amount),0) FROM refunds r
        WHERE r.status='completed' AND r.created_at::date BETWEEN %s AND %s
          AND r.business_id=%s
    """, refund_params)
    refund_total = cur.fetchone()[0] or 0

    cur.execute("""
        SELECT COALESCE(SUM(si.quantity * p.purchase_price), 0)
        FROM sale_items si        JOIN sales s ON si.sale_id = s.sale_id
        JOIN products p ON si.product_id = p.product_id
        WHERE """ + sales_where, params_sales)
    cogs_total = cur.fetchone()[0] or 0
    cur.execute("""
        SELECT COALESCE(SUM(ri.quantity * p.purchase_price),0)
        FROM refund_items ri
        JOIN refunds r ON r.refund_id=ri.refund_id
        JOIN products p ON p.product_id=ri.product_id
        WHERE r.status='completed' AND r.created_at::date BETWEEN %s AND %s
          AND r.business_id=%s
    """, refund_params)
    returned_cogs = cur.fetchone()[0] or 0
    cogs_total = max(0, float(cogs_total or 0) - float(returned_cogs or 0))

    params_exp = [start_date, end_date]
    exp_where = "expense_date BETWEEN %s AND %s"
    if business_filter:
        exp_where += " AND business_id = %s"
        params_exp.append(business_filter)

    cur.execute("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE " + exp_where,
                params_exp)
    expenses_total = cur.fetchone()[0] or 0

    gross_profit = float(sales_total) - float(cogs_total)
    net_profit = gross_profit - float(expenses_total)

    cur.execute("""
        SELECT p.product_name, p.sku,
               SUM(si.quantity),
               SUM(si.total_price),
               SUM(si.quantity * p.purchase_price),
               SUM(si.total_price - (si.quantity * p.purchase_price))
        FROM sale_items si
        JOIN sales s ON si.sale_id = s.sale_id
        JOIN products p ON si.product_id = p.product_id
        WHERE """ + sales_where + """
        GROUP BY p.product_name, p.sku
        ORDER BY SUM(si.total_price - (si.quantity * p.purchase_price)) DESC
        LIMIT 20
    """, params_sales)
    top_products = cur.fetchall()

    by_business = []
    cur.execute("""
        SELECT b.business_id, b.business_name,
               COALESCE(SUM(s.total_amount), 0)
        FROM sales s
        JOIN businesses b ON s.business_id = b.business_id
        WHERE s.status='completed'
          AND s.created_at::date BETWEEN %s AND %s
          AND s.business_id=%s
        GROUP BY b.business_id, b.business_name
    """, [start_date, end_date, session.get("business_id")])

    for row in cur.fetchall():
        bid, bname, sales_v = row[0], row[1], float(row[2] or 0)

        cur.execute("""
            SELECT COALESCE(SUM(si.quantity * p.purchase_price), 0)
            FROM sale_items si
            JOIN sales s ON si.sale_id = s.sale_id
            JOIN products p ON si.product_id = p.product_id
            WHERE s.business_id = %s
              AND s.status='completed'
              AND s.created_at::date BETWEEN %s AND %s
        """, (bid, start_date, end_date))
        cogs_v = float(cur.fetchone()[0] or 0)

        cur.execute("""
            SELECT COALESCE(SUM(amount), 0) FROM expenses
            WHERE business_id = %s AND expense_date BETWEEN %s AND %s
        """, (bid, start_date, end_date))
        exp_v = float(cur.fetchone()[0] or 0)

        net_v = sales_v - cogs_v - exp_v
        by_business.append((bname, sales_v, cogs_v, exp_v, net_v))

    cur.close()
    conn.close()

    return render_template("profit_loss.html",
                           start_date=start_date,
                           end_date=end_date,
                           business_filter=business_filter,
                           business_name=business_name,
                           businesses=businesses_data,
                           sales_total=sales_total,
                           refund_total=refund_total,
                           cogs_total=cogs_total,
                           expenses_total=expenses_total,
                           gross_profit=gross_profit,
                           net_profit=net_profit,
                           top_products=top_products,
                           by_business=by_business,
                           full_name=session.get("full_name"),
                           role=session.get("role"))
