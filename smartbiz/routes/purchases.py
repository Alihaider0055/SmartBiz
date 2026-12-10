"""SmartBiz routes: purchases."""
import logging
from decimal import Decimal

from flask import flash, redirect, render_template, request, session

from smartbiz.core import app, current_business_id, log_action, login_required, safe_float, to_money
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
               stock_quantity, sale_price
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


def _find_or_create_product(cur, business_id, product_id, form, unit_price):
    """Return (product_id, product_name, created) for the purchase line.

    An existing product is used when its id is given or its name matches
    (case-insensitive). Otherwise a new product is created from the form.
    Raises ValueError with a user-facing message.
    """
    name = (form.get("product_name") or "").strip()[:200]
    sale_text = (form.get("sale_price") or "").strip()
    sale_price = to_money(sale_text) if sale_text else None

    row = None
    if product_id and str(product_id).isdigit():
        cur.execute("SELECT product_id, product_name, status FROM products "
                    "WHERE product_id=%s AND business_id=%s FOR UPDATE", (product_id, business_id))
        row = cur.fetchone()
    if row is None and name:
        cur.execute("SELECT product_id, product_name, status FROM products "
                    "WHERE business_id=%s AND LOWER(TRIM(product_name))=LOWER(%s) "
                    "ORDER BY (status='active') DESC, product_id LIMIT 1 FOR UPDATE", (business_id, name))
        row = cur.fetchone()

    if row:
        pid, pname, status = row
        cur.execute("""
            UPDATE products
            SET status='active', purchase_price=%s, sale_price=COALESCE(%s, sale_price)
            WHERE product_id=%s AND business_id=%s
        """, (unit_price, sale_price, pid, business_id))
        return pid, pname, False

    if not name:
        raise ValueError("Please enter the product name.")
    if sale_price is None:
        raise ValueError("Please enter the sale price for the new product \"" + name + "\".")
    barcode = (form.get("barcode") or "").strip()[:80] or None
    if barcode:
        cur.execute("SELECT 1 FROM products WHERE business_id=%s AND (LOWER(barcode)=LOWER(%s) OR LOWER(sku)=LOWER(%s)) LIMIT 1",
                    (business_id, barcode, barcode))
        if cur.fetchone():
            raise ValueError("Another product already uses this barcode/SKU.")
    cur.execute("""
        INSERT INTO products
            (business_id, product_name, sku, barcode, category, purchase_price, sale_price,
             stock_quantity, minimum_stock_level, status)
        VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 5, 'active')
        RETURNING product_id
    """, (business_id, name, barcode, barcode, (form.get("category") or "").strip()[:100],
          unit_price, sale_price))
    return cur.fetchone()[0], name, True


@app.route("/purchases/add", methods=["POST"])
def add_purchase():
    supplier = request.form.get("supplier_name", "").strip()[:150] or "Walk-in Supplier"
    phone = request.form.get("supplier_phone", "").strip()[:40]
    product_id = request.form.get("product_id")
    payment = request.form.get("payment_method", "cash").lower()
    if payment not in ("cash", "card", "bank", "credit", "online"):
        payment = "cash"

    try:
        qty_text = (request.form.get("quantity") or "").strip()
        if not qty_text.isdigit() or int(qty_text) <= 0 or int(qty_text) > 10_000_000:
            raise ValueError("Quantity must be a whole number of at least 1.")
        qty = int(qty_text)
        price = to_money(request.form.get("unit_price"))
        paid_amount = to_money(request.form.get("paid_amount"))
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect("/purchases")

    business_id = current_business_id()
    conn = get_connection()
    cur = conn.cursor()
    try:
        prod_id, prod_name, created = _find_or_create_product(cur, business_id, product_id, request.form, price)

        total = (price * qty).quantize(Decimal("0.01"))
        paid_amount = min(paid_amount, total)
        due_amount = total - paid_amount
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
            INSERT INTO purchase_items (purchase_id, product_id, quantity, unit_price, total_price)
            VALUES (%s, %s, %s, %s, %s)
        """, (purchase_id, prod_id, qty, price, total))

        cur.execute("""
            UPDATE products SET stock_quantity = stock_quantity + %s
            WHERE product_id = %s AND business_id = %s
            RETURNING stock_quantity
        """, (qty, prod_id, business_id))
        new_stock = cur.fetchone()[0]

        if paid_amount > 0:
            cur.execute("""
                INSERT INTO supplier_payment_history
                    (purchase_id, business_id, supplier_name, supplier_phone, amount, payment_method, notes)
                VALUES (%s, %s, %s, %s, %s, %s, 'Initial purchase payment')
            """, (purchase_id, business_id, supplier, phone, paid_amount, payment))

        conn.commit()
        log.info("PURCHASE SUCCESS: id=%s", purchase_id)
        log_action("create_purchase", "purchase", purchase_id,
                   f"Purchased {qty} x {prod_name}" + (" (new product)" if created else ""))
        message = f"Purchase saved: {qty} x {prod_name}. Stock is now {new_stock}."
        if created:
            message += " The product was added to Products."
        if due_amount > 0:
            message += f" Due to supplier: {due_amount}."
        flash(message, "success")
    except ValueError as exc:
        conn.rollback()
        flash(str(exc), "error")
    except Exception:
        conn.rollback()
        log.exception("Purchase error")
        flash("The purchase could not be saved. Nothing was changed; please try again.", "error")
    finally:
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
