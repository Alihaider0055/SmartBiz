"""SmartBiz routes: purchases."""
import logging

from flask import redirect, render_template, request, session

from smartbiz.core import app, current_business_id, login_required, safe_float
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.purchases")


# =========================================================
# PURCHASES
# =========================================================

@app.route("/purchases")
def purchases():
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()

    business_id = current_business_id(cur)
    businesses_data = []

    cur.execute("""
        SELECT product_id, product_name, business_id, purchase_price,
               stock_quantity
        FROM products WHERE business_id = %s AND status = 'active' ORDER BY product_name
    """, (business_id,))
    products_data = cur.fetchall()

    search = request.args.get("search", "").strip()
    if search:
        cur.execute("""
            SELECT p.purchase_id, b.business_name, p.supplier_name,
                   p.supplier_phone, p.total_amount, p.payment_method,
                   p.status, p.created_at
            FROM purchases p
            JOIN businesses b ON b.business_id = p.business_id
            WHERE p.business_id = %s AND (p.supplier_name ILIKE %s OR p.supplier_phone ILIKE %s)
            ORDER BY p.purchase_id DESC
        """, (business_id, f"%{search}%", f"%{search}%"))
    else:
        cur.execute("""
            SELECT p.purchase_id, b.business_name, p.supplier_name,
                   p.supplier_phone, p.total_amount, p.payment_method,
                   p.status, p.created_at
            FROM purchases p
            JOIN businesses b ON b.business_id = p.business_id
            WHERE p.business_id = %s
            ORDER BY p.purchase_id DESC
        """, (business_id,))
    rows = cur.fetchall()
    cur.close()
    conn.close()

    return render_template("purchases.html",
                           businesses=businesses_data,
                           products=products_data,
                           purchases=rows,
                           search=search,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/purchases/add", methods=["POST"])
def add_purchase():
    if not login_required():
        return redirect("/purchases")

    supplier = request.form.get("supplier_name", "").strip() or "Walk-in Supplier"
    phone = request.form.get("supplier_phone", "").strip()
    product_id = request.form.get("product_id")

    try:
        qty = int(request.form.get("quantity", "0"))
        price = safe_float(request.form.get("unit_price", "0"))
        if not product_id or qty <= 0 or price < 0:
            raise ValueError
    except (ValueError, TypeError):
        return redirect("/purchases")

    payment = request.form.get("payment_method", "cash").lower()
    if payment not in ("cash", "card", "bank", "credit", "online"):
        payment = "cash"

    conn = get_connection()
    cur = conn.cursor()
    business_id = current_business_id(cur)

    if not business_id:
        cur.close()
        conn.close()
        return redirect("/purchases")

    try:
        cur.execute("""
            SELECT product_id, business_id, status
            FROM products WHERE product_id = %s AND business_id = %s FOR UPDATE
        """, (product_id, business_id))
        prod = cur.fetchone()

        if not prod:
            conn.rollback()
            cur.close()
            conn.close()
            return redirect("/purchases")

        prod_db_id = prod[0]
        prod_status = prod[2]

        if prod_status != "active":
            conn.rollback()
            cur.close()
            conn.close()
            return redirect("/purchases")

        total = round(qty * price, 2)
        paid_amount = safe_float(request.form.get("paid_amount") or 0)
        if paid_amount < 0:
            raise ValueError("Paid amount cannot be negative")
        paid_amount = min(paid_amount, total)
        due_amount = round(total - paid_amount, 2)
        payment_status = "paid" if due_amount == 0 else ("partial" if paid_amount > 0 else "unpaid")

        cur.execute("""
            INSERT INTO purchases
            (business_id, supplier_name, supplier_phone,
             total_amount, payment_method, status, paid_amount, due_amount, payment_status)
            VALUES (%s, %s, %s, %s, %s, 'completed', %s, %s, %s)
            RETURNING purchase_id
        """, (business_id, supplier, phone, total, payment, paid_amount, due_amount, payment_status))
        purchase_id = cur.fetchone()[0]

        cur.execute("""
            INSERT INTO purchase_items
            (purchase_id, product_id, quantity, unit_price, total_price)
            VALUES (%s, %s, %s, %s, %s)
        """, (purchase_id, prod_db_id, qty, price, total))

        cur.execute("""
            UPDATE products
            SET stock_quantity = stock_quantity + %s,
                purchase_price = %s
            WHERE product_id = %s
        """, (qty, price, prod_db_id))

        if paid_amount > 0:
            cur.execute("""
                INSERT INTO supplier_payment_history
                    (purchase_id, business_id, supplier_name, supplier_phone, amount, payment_method, notes)
                VALUES (%s, %s, %s, %s, %s, %s, 'Initial purchase payment')
            """, (purchase_id, business_id, supplier, phone, paid_amount, payment))

        conn.commit()
        log.info("PURCHASE SUCCESS: id=%s" % purchase_id)

    except Exception:
        log.exception("Purchase error")
        conn.rollback()

    cur.close()
    conn.close()
    return redirect("/purchases")


@app.route("/api/purchases/create", methods=["POST"])
def api_purchases_create():
    if not login_required():
        return {"status": "error", "message": "Not logged in"}, 401

    data = request.get_json() or {}
    items = data.get("items", [])
    supplier = (data.get("supplier_name") or "").strip() or "Walk-in Supplier"
    phone = (data.get("supplier_phone") or "").strip()
    payment_method = (data.get("payment_method") or "cash").strip().lower()
    try:
        paid_amount = safe_float(data.get("paid_amount") or 0)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}, 400
    if not isinstance(data.get("items", []), list) or len(data.get("items", [])) > 500:
        return {"status": "error", "message": "Invalid cart."}, 400

    if not items:
        return {"status": "error", "message": "Cart is empty"}, 400

    if payment_method not in ("cash", "card", "bank", "credit", "online"):
        payment_method = "cash"

    conn = get_connection()
    cur = conn.cursor()

    business_id = current_business_id(cur)

    if not business_id:
        cur.close()
        conn.close()
        return {"status": "error", "message": "No business found"}, 400

    try:
        total = 0.0
        locked_items = []

        for item in items:
            pid = item.get("product_id")
            qty = int(item.get("quantity") or 0)
            price = safe_float(item.get("unit_price") or 0)

            if qty <= 0:
                conn.rollback()
                cur.close()
                conn.close()
                return {"status": "error", "message": "Invalid quantity"}, 400

            if pid:
                cur.execute("""
                    SELECT product_id, product_name, status
                    FROM products WHERE product_id = %s AND business_id = %s FOR UPDATE
                """, (pid, business_id))
                prod = cur.fetchone()

                if not prod:
                    conn.rollback()
                    cur.close()
                    conn.close()
                    return {"status": "error",
                            "message": "Product not found"}, 404

                if prod[2] != "active":
                    conn.rollback()
                    cur.close()
                    conn.close()
                    return {"status": "error",
                            "message": "Product '%s' is inactive" % prod[1]}, 400

                locked_items.append({
                    "id": prod[0], "qty": qty, "price": price,
                    "total": qty * price
                })
                total += qty * price

        if paid_amount < 0:
            paid_amount = 0
        if paid_amount > total:
            paid_amount = total

        due_amount = total - paid_amount

        if due_amount <= 0:
            payment_status = "paid"
            due_amount = 0
            paid_amount = total
        elif paid_amount > 0:
            payment_status = "partial"
        else:
            payment_status = "unpaid"

        cur.execute("""
            INSERT INTO purchases
            (business_id, supplier_name, supplier_phone,
             total_amount, payment_method, status,
             paid_amount, due_amount, payment_status)
            VALUES (%s, %s, %s, %s, %s, 'completed', %s, %s, %s)
            RETURNING purchase_id
        """, (business_id, supplier, phone, total, payment_method,
              paid_amount, due_amount, payment_status))
        purchase_id = cur.fetchone()[0]

        for li in locked_items:
            cur.execute("""
                INSERT INTO purchase_items
                (purchase_id, product_id, quantity, unit_price, total_price)
                VALUES (%s, %s, %s, %s, %s)
            """, (purchase_id, li["id"], li["qty"], li["price"], li["total"]))

            cur.execute("""
                UPDATE products
                SET stock_quantity = stock_quantity + %s,
                    purchase_price = %s
                WHERE product_id = %s
            """, (li["qty"], li["price"], li["id"]))

        if paid_amount > 0:
            cur.execute("""INSERT INTO supplier_payment_history
                (purchase_id,business_id,supplier_name,supplier_phone,amount,payment_method,notes)
                VALUES (%s,%s,%s,%s,%s,%s,'Initial purchase payment')""",
                (purchase_id,business_id,supplier,phone,paid_amount,payment_method))

        conn.commit()
        cur.close()
        conn.close()

        log.info("PURCHASE SUCCESS: id=%s" % purchase_id)
        return {"status": "ok", "purchase_id": purchase_id}

    except ValueError as e:
        conn.rollback()
        cur.close()
        conn.close()
        return {"status": "error", "message": str(e) or "Invalid value in cart."}, 400
    except Exception:
        log.exception("Api Purchase Error failed")
        conn.rollback()
        cur.close()
        conn.close()
        return {"status": "error", "message": "The transaction could not be saved. Nothing was charged; please try again."}, 500


@app.route("/purchases/details/<int:purchase_id>")
def purchase_details(purchase_id):
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT p.purchase_id, b.business_name, p.supplier_name,
               p.supplier_phone, p.total_amount, p.payment_method,
               p.status, p.created_at, COALESCE(p.paid_amount,0),
               COALESCE(p.due_amount,0), COALESCE(p.payment_status,'paid')
        FROM purchases p
        JOIN businesses b ON b.business_id = p.business_id
        WHERE p.purchase_id = %s AND p.business_id = %s
    """, (purchase_id, current_business_id(cur)))
    purchase = cur.fetchone()

    cur.execute("""
        SELECT pr.product_name, pr.sku, pi.quantity,
               pi.unit_price, pi.total_price
        FROM purchase_items pi
        JOIN products pr ON pr.product_id = pi.product_id
        JOIN purchases pu ON pu.purchase_id = pi.purchase_id
        WHERE pi.purchase_id = %s AND pu.business_id = %s
        ORDER BY pi.purchase_item_id
    """, (purchase_id, current_business_id(cur)))
    items = cur.fetchall()
    cur.close()
    conn.close()

    if purchase is None:
        return redirect("/purchases")

    return render_template("purchase_details.html",
                           purchase=purchase,
                           items=items,
                           full_name=session.get("full_name"),
                           role=session.get("role"))
