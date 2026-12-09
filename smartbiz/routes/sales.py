"""SmartBiz routes: sales."""
import logging

from flask import redirect, render_template, request, session

from smartbiz.core import app, current_business_id, login_required, safe_float
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.sales")


# =========================================================
# SALES
# =========================================================

@app.route("/sales")
def sales():
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()

    business_id = current_business_id(cur)
    businesses_data = []

    cur.close()
    conn.close()

    return render_template("sales.html",
                           businesses=businesses_data,
                           business_id=business_id,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/sales/details/<int:sale_id>")
def sale_details(sale_id):
    if not login_required():
        return redirect("/sales")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT
            s.sale_id, b.business_name, s.customer_name,
            s.customer_phone, s.total_amount, s.payment_method,
            s.status, s.created_at, s.business_id,
            COALESCE(s.discount_amount, 0),
            COALESCE(s.tax_percent, 0),
            COALESCE(s.paid_amount, 0),
            COALESCE(s.due_amount, 0)
        FROM sales s
        JOIN businesses b ON s.business_id = b.business_id
        WHERE s.sale_id = %s AND s.business_id = %s
    """, (sale_id, current_business_id(cur)))
    sale = cur.fetchone()

    if sale is None:
        cur.close()
        conn.close()
        return redirect("/sales")

    cur.execute("""
        SELECT COALESCE(si.product_name, p.product_name, 'Item'), COALESCE(si.sku, p.sku), si.quantity, si.unit_price,
               si.total_price,
               COALESCE(si.discount_percent, 0),
               COALESCE(si.discount_amount, 0)
        FROM sale_items si
        LEFT JOIN products p ON si.product_id = p.product_id
        JOIN sales s ON s.sale_id = si.sale_id
        WHERE si.sale_id = %s AND s.business_id = %s
        ORDER BY si.sale_item_id
    """, (sale_id, current_business_id(cur)))
    items = cur.fetchall()

    cur.close()
    conn.close()

    return render_template("sale_details.html",
                           sale=sale,
                           items=items,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/sales/receipt/<int:sale_id>")
def sale_receipt(sale_id):
    if not login_required():
        return redirect("/sales")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT
            s.sale_id, b.business_name, s.customer_name,
            s.customer_phone, s.total_amount, s.payment_method,
            s.status, s.created_at, s.business_id,
            COALESCE(s.discount_amount, 0),
            COALESCE(s.tax_percent, 0),
            COALESCE(s.paid_amount, 0),
            COALESCE(s.due_amount, 0)
        FROM sales s
        JOIN businesses b ON s.business_id = b.business_id
        WHERE s.sale_id = %s AND s.business_id = %s
    """, (sale_id, current_business_id(cur)))
    sale = cur.fetchone()

    if sale is None:
        cur.close()
        conn.close()
        return redirect("/sales")

    cur.execute("""
        SELECT
            business_name, address, phone, email,
            footer_message, currency, tax_percent, logo_url
        FROM business_settings
        WHERE business_id = %s
    """, (sale[8],))
    settings = cur.fetchone()

    cur.execute("""
        SELECT COALESCE(si.product_name, p.product_name, 'Item'), COALESCE(si.sku, p.sku), si.quantity, si.unit_price,
               si.total_price,
               COALESCE(si.discount_percent, 0),
               COALESCE(si.discount_amount, 0)
        FROM sale_items si
        LEFT JOIN products p ON si.product_id = p.product_id
        JOIN sales s ON s.sale_id = si.sale_id
        WHERE si.sale_id = %s AND s.business_id = %s
        ORDER BY si.sale_item_id
    """, (sale_id, current_business_id(cur)))
    items = cur.fetchall()

    cur.close()
    conn.close()

    return render_template("sale_receipt.html",
                           sale=sale,
                           items=items,
                           settings=settings,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


# =========================================================
# API — CREATE SALE
# =========================================================

@app.route("/api/sales/create", methods=["POST"])
def api_sales_create():
    if not login_required():
        return {"status": "error", "message": "Not logged in"}, 401

    data = request.get_json() or {}
    items = data.get("items", [])
    customer_name = (data.get("customer_name") or "").strip()
    customer_phone = (data.get("customer_phone") or "").strip()
    customer_email = (data.get("customer_email") or "").strip()
    customer_address = (data.get("customer_address") or "").strip()
    payment_method = (data.get("payment_method") or "cash").strip().lower()
    try:
        paid_amount = safe_float(data.get("paid_amount") or 0)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}, 400
    if not isinstance(data.get("items", []), list) or len(data.get("items", [])) > 500:
        return {"status": "error", "message": "Invalid cart."}, 400

    if not items:
        return {"status": "error", "message": "Cart is empty"}, 400

    if payment_method not in ("cash", "card", "bank", "online", "credit"):
        payment_method = "cash"

    conn = get_connection()
    cur = conn.cursor()

    business_id = current_business_id(cur)

    if not business_id:
        cur.close()
        conn.close()
        return {"status": "error",
                "message": "No business found. Please add a business first."}, 400

    try:
        subtotal = 0.0
        total_discount = 0.0
        locked_items = []

        for item in items:
            pid = item.get("product_id")
            qty = int(item.get("quantity") or 0)
            disc_pct = safe_float(item.get("discount_percent") or 0)

            if qty <= 0:
                conn.rollback()
                cur.close()
                conn.close()
                return {"status": "error", "message": "Invalid quantity"}, 400

            if disc_pct < 0:
                disc_pct = 0
            if disc_pct > 100:
                disc_pct = 100

            if pid:
                cur.execute("""
                    SELECT product_id, product_name, sku, barcode,
                           sale_price, stock_quantity, status
                    FROM products WHERE product_id = %s AND business_id = %s FOR UPDATE
                """, (pid, business_id))
                prod = cur.fetchone()

                if not prod:
                    conn.rollback()
                    cur.close()
                    conn.close()
                    return {"status": "error", "message": "Product not found"}, 404

                (p_id, p_name, p_sku, p_barcode, p_price,
                 p_stock, p_status) = prod

                p_price = float(p_price) if p_price else 0.0
                p_stock = int(p_stock) if p_stock else 0

                if p_status != "active":
                    conn.rollback()
                    cur.close()
                    conn.close()
                    return {"status": "error",
                            "message": "Product '%s' is inactive" % p_name}, 400

                if qty > p_stock:
                    conn.rollback()
                    cur.close()
                    conn.close()
                    return {"status": "error",
                            "message": "Not enough stock for '%s'. Available: %s"
                            % (p_name, p_stock)}, 400

                line_sub = p_price * qty
                line_disc = line_sub * (disc_pct / 100.0)
                line_total = line_sub - line_disc

                subtotal += line_sub
                total_discount += line_disc

                locked_items.append({
                    "id": p_id, "name": p_name, "sku": p_sku,
                    "barcode": p_barcode, "price": p_price,
                    "qty": qty, "disc_pct": disc_pct,
                    "disc_amt": line_disc, "total": line_total
                })
            else:
                p_name = (item.get("product_name") or "").strip() or "Manual Item"
                p_sku = (item.get("sku") or "").strip() or None
                p_price = safe_float(item.get("unit_price") or 0)

                line_sub = p_price * qty
                line_disc = line_sub * (disc_pct / 100.0)
                line_total = line_sub - line_disc

                subtotal += line_sub
                total_discount += line_disc

                locked_items.append({
                    "id": None, "name": p_name, "sku": p_sku,
                    "barcode": None, "price": p_price,
                    "qty": qty, "disc_pct": disc_pct,
                    "disc_amt": line_disc, "total": line_total
                })

        grand_total = subtotal - total_discount

        # PARTIAL PAYMENT
        if paid_amount < 0:
            paid_amount = 0
        if paid_amount > grand_total:
            paid_amount = grand_total

        due_amount = grand_total - paid_amount

        # Credit sales must always be linked to a customer record.
        if due_amount > 0 and (not customer_name or not customer_phone):
            conn.rollback()
            cur.close()
            conn.close()
            return {
                "status": "error",
                "message": "Customer name and phone are required when a sale has an outstanding due amount."
            }, 400

        if due_amount <= 0:
            payment_status = "paid"
            due_amount = 0
            paid_amount = grand_total
        elif paid_amount > 0:
            payment_status = "partial"
        else:
            payment_status = "unpaid"

        cur.execute("""
            INSERT INTO sales
            (business_id, customer_name, customer_phone, customer_email, customer_address,
             total_amount, payment_method, status, discount_amount, tax_percent,
             paid_amount, due_amount, payment_status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'completed', %s, 0, %s, %s, %s)
            RETURNING sale_id
        """, (business_id, customer_name, customer_phone, customer_email,
              customer_address, grand_total, payment_method, total_discount,
              paid_amount, due_amount, payment_status))
        sale_id = cur.fetchone()[0]

        # Automatically save the customer against a credit sale.
        # Match by phone within this business to avoid duplicate customer records.
        if due_amount > 0:
            cur.execute("""
                SELECT customer_id
                FROM customers
                WHERE business_id = %s AND phone = %s
                ORDER BY customer_id
                LIMIT 1
                FOR UPDATE
            """, (business_id, customer_phone))
            existing_customer = cur.fetchone()

            if existing_customer:
                cur.execute("""
                    UPDATE customers
                    SET customer_name = %s,
                        email = COALESCE(NULLIF(%s, ''), email),
                        address = COALESCE(NULLIF(%s, ''), address)
                    WHERE customer_id = %s AND business_id = %s
                """, (customer_name, customer_email, customer_address,
                      existing_customer[0], business_id))
            else:
                cur.execute("""
                    INSERT INTO customers
                        (business_id, customer_name, phone, email, address, status)
                    VALUES (%s, %s, %s, %s, %s, 'active')
                """, (business_id, customer_name, customer_phone,
                      customer_email or None, customer_address or None))

        if paid_amount > 0:
            cur.execute("""
                INSERT INTO payment_history
                (sale_id, business_id, customer_name, customer_phone,
                 amount, payment_method, notes)
                VALUES (%s, %s, %s, %s, %s, %s, 'Initial payment')
            """, (sale_id, business_id, customer_name, customer_phone,
                  paid_amount, payment_method))

        for li in locked_items:
            cur.execute("""
                INSERT INTO sale_items
                (sale_id, product_id, product_name, sku, quantity, unit_price, total_price,
                 discount_percent, discount_amount)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (sale_id, li["id"], li["name"][:200], li["sku"], li["qty"], li["price"],
                  round(li["total"], 2), li["disc_pct"], round(li["disc_amt"], 2)))
            if li["id"]:
                cur.execute("""
                    UPDATE products SET stock_quantity = stock_quantity - %s
                    WHERE product_id = %s AND business_id = %s
                """, (li["qty"], li["id"], business_id))

        conn.commit()
        cur.close()
        conn.close()

        log.info("SALE SUCCESS: id=%s paid=%.2f due=%.2f" % (
            sale_id, paid_amount, due_amount))

        return {"status": "ok", "sale_id": sale_id,
                "grand_total": grand_total, "due_amount": due_amount}

    except ValueError as e:
        conn.rollback()
        cur.close()
        conn.close()
        return {"status": "error", "message": str(e) or "Invalid value in cart."}, 400
    except Exception:
        log.exception("Api Sale Error failed")
        conn.rollback()
        cur.close()
        conn.close()
        return {"status": "error", "message": "The transaction could not be saved. Nothing was charged; please try again."}, 500
