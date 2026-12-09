"""SmartBiz routes: dashboard."""
from flask import redirect, render_template, session

from smartbiz.core import app, login_required
from smartbiz.db import get_connection

# =========================================================
# DASHBOARD
# =========================================================

@app.route("/dashboard")
def dashboard():
    """Role-based dashboards for platform administration and tenant operations."""
    if not login_required():
        return redirect("/login")

    role = session.get("role")
    conn = get_connection()
    cur = conn.cursor()

    try:
        if role == "super_admin":
            # Platform overview only. Daily stock/sales operations belong to tenants.
            cur.execute("SELECT COUNT(*) FROM businesses")
            total_businesses = cur.fetchone()[0] or 0
            cur.execute("SELECT COUNT(*) FROM users WHERE status='active'")
            active_users = cur.fetchone()[0] or 0
            cur.execute("SELECT COUNT(*) FROM users")
            total_users = cur.fetchone()[0] or 0
            cur.execute("SELECT COUNT(*) FROM subscriptions WHERE status='active' AND (end_date IS NULL OR end_date >= CURRENT_DATE)")
            active_subscriptions = cur.fetchone()[0] or 0
            cur.execute("SELECT COUNT(*) FROM subscriptions WHERE status <> 'active' OR (end_date IS NOT NULL AND end_date < CURRENT_DATE)")
            inactive_subscriptions = cur.fetchone()[0] or 0
            cur.execute("""
                SELECT b.business_name, b.owner_name, b.email, b.status,
                       COALESCE(s.plan, 'none'), COALESCE(s.status, 'missing'), s.end_date
                FROM businesses b LEFT JOIN subscriptions s ON s.business_id=b.business_id
                ORDER BY b.business_id DESC LIMIT 10
            """)
            businesses = cur.fetchall()
            cur.execute("""
                SELECT username, action, details, created_at
                FROM audit_log ORDER BY created_at DESC LIMIT 7
            """)
            recent_activity = cur.fetchall()

            return render_template(
                "super_admin_dashboard.html",
                businesses=businesses,
                total_businesses=total_businesses,
                total_users=total_users,
                active_users=active_users,
                active_subscriptions=active_subscriptions,
                inactive_subscriptions=inactive_subscriptions,
                recent_activity=recent_activity,
                full_name=session.get("full_name"),
                role=role
            )

        # Every non-super-admin account is bound to exactly one tenant business.
        business_id = session.get("business_id")
        if not business_id:
            cur.close()
            conn.close()
            session.clear()
            return redirect("/login")

        cur.execute("""
            SELECT business_name, business_type
            FROM businesses
            WHERE business_id = %s
            LIMIT 1
        """, (business_id,))
        business = cur.fetchone()
        if not business:
            cur.close()
            conn.close()
            return "Business profile not found. Please contact the administrator.", 404

        cur.execute("SELECT COUNT(*) FROM products WHERE business_id = %s", (business_id,))
        total_products = cur.fetchone()[0] or 0
        cur.execute("""
            SELECT COUNT(*) FROM products
            WHERE business_id = %s AND status = 'active'
        """, (business_id,))
        active_products = cur.fetchone()[0] or 0
        cur.execute("""
            SELECT COUNT(*) FROM products
            WHERE business_id = %s AND status = 'active'
              AND stock_quantity <= minimum_stock_level
        """, (business_id,))
        low_stock_count = cur.fetchone()[0] or 0
        cur.execute("SELECT COUNT(*) FROM customers WHERE business_id = %s", (business_id,))
        total_customers = cur.fetchone()[0] or 0
        cur.execute("SELECT COUNT(*) FROM users WHERE business_id = %s", (business_id,))
        total_staff = cur.fetchone()[0] or 0

        cur.execute("""
            SELECT COUNT(*), COALESCE(SUM(total_amount), 0)
            FROM sales
            WHERE business_id = %s AND status = 'completed'
              AND created_at::date = CURRENT_DATE
        """, (business_id,))
        today_sales, today_sales_amount = cur.fetchone()
        cur.execute("""
            SELECT COUNT(*), COALESCE(SUM(total_amount), 0)
            FROM sales
            WHERE business_id = %s AND status = 'completed'
              AND date_trunc('month', created_at) = date_trunc('month', CURRENT_DATE)
        """, (business_id,))
        month_sales, month_sales_amount = cur.fetchone()
        cur.execute("""
            SELECT COALESCE(SUM(due_amount), 0)
            FROM sales WHERE business_id = %s AND due_amount > 0
        """, (business_id,))
        total_due = cur.fetchone()[0] or 0
        cur.execute("""
            SELECT COALESCE(SUM(stock_quantity * sale_price), 0)
            FROM products WHERE business_id = %s AND status = 'active'
        """, (business_id,))
        stock_value = cur.fetchone()[0] or 0
        cur.execute("""
            SELECT COALESCE(SUM(total_amount), 0)
            FROM sales WHERE business_id = %s AND status = 'completed'
              AND date_trunc('month', created_at) = date_trunc('month', CURRENT_DATE)
        """, (business_id,))
        month_revenue = float(cur.fetchone()[0] or 0)
        cur.execute("""
            SELECT COALESCE(SUM(amount), 0)
            FROM expenses WHERE business_id = %s
              AND date_trunc('month', expense_date::timestamp) = date_trunc('month', CURRENT_DATE)
        """, (business_id,))
        month_expenses = float(cur.fetchone()[0] or 0)
        # This is an operating estimate (revenue less recorded expenses),
        # not a full accounting profit calculation including cost of goods.
        net_profit_estimate = month_revenue - month_expenses

        from datetime import date, timedelta
        last_7_days = []
        max_amount = 1.0
        for offset in range(6, -1, -1):
            day = date.today() - timedelta(days=offset)
            cur.execute("""
                SELECT COALESCE(SUM(total_amount), 0)
                FROM sales
                WHERE business_id = %s AND status = 'completed'
                  AND created_at::date = %s
            """, (business_id, day))
            amount = float(cur.fetchone()[0] or 0)
            max_amount = max(max_amount, amount)
            last_7_days.append({"label": day.strftime("%d %b"), "amount": amount})
        for day in last_7_days:
            day["percent"] = max(5, int(day["amount"] / max_amount * 100))

        cur.execute("""
            SELECT p.product_name, COALESCE(SUM(si.quantity), 0),
                   COALESCE(SUM(si.total_price), 0)
            FROM sale_items si
            JOIN sales s ON s.sale_id = si.sale_id
            JOIN products p ON p.product_id = si.product_id
            WHERE s.business_id = %s AND s.status = 'completed'
            GROUP BY p.product_id, p.product_name
            ORDER BY SUM(si.quantity) DESC
            LIMIT 5
        """, (business_id,))
        top_products = cur.fetchall()
        cur.execute("""
            SELECT sale_id, customer_name, total_amount, payment_status
            FROM sales
            WHERE business_id = %s AND status = 'completed'
            ORDER BY created_at DESC
            LIMIT 6
        """, (business_id,))
        recent_sales = cur.fetchall()
        cur.execute("""
            SELECT username, action, details, created_at
            FROM audit_log
            WHERE user_id IN (SELECT user_id FROM users WHERE business_id = %s)
            ORDER BY created_at DESC
            LIMIT 6
        """, (business_id,))
        recent_activity = cur.fetchall()

        return render_template(
            "dashboard.html", business=business,
            total_products=total_products, active_products=active_products,
            low_stock_count=low_stock_count, total_customers=total_customers,
            total_staff=total_staff, today_sales=today_sales or 0,
            today_sales_amount=today_sales_amount or 0,
            month_sales=month_sales or 0, month_sales_amount=month_sales_amount or 0,
            total_due=total_due, stock_value=stock_value,
            net_profit_estimate=net_profit_estimate,
            last_7_days=last_7_days, top_products=top_products,
            recent_sales=recent_sales, recent_activity=recent_activity,
            full_name=session.get("full_name"), role=role
        )
    finally:
        try:
            cur.close()
            conn.close()
        except Exception:
            pass
