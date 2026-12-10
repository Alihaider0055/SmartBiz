"""SmartBiz routes: sales."""
import logging
from decimal import Decimal

from flask import flash, redirect, render_template, request, session, url_for

from smartbiz.core import app, current_business_id, log_action, login_required, to_money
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
    data = request.get_json(silent=True) or {}
    parsed = _parse_sale_payload(data)
    if isinstance(parsed, tuple) and len(parsed) == 2 and isinstance(parsed[1], int):
        return parsed
    items, customer, payment_method, paid_amount = parsed

    business_id = current_business_id()
    conn = get_connection()
    cur = conn.cursor()
    try:
        lines, subtotal, total_discount = _build_lines(cur, business_id, items)
        grand_total = _money(subtotal - total_discount)
        paid_amount = min(paid_amount, grand_total)
        due_amount = _money(grand_total - paid_amount)
        _require_customer_for_due(due_amount, customer)
        payment_status = _payment_status(paid_amount, due_amount)

        cur.execute("""
            INSERT INTO sales
            (business_id, customer_name, customer_phone, customer_email, customer_address,
             total_amount, payment_method, status, discount_amount, tax_percent,
             paid_amount, due_amount, payment_status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'completed', %s, 0, %s, %s, %s)
            RETURNING sale_id
        """, (business_id, customer["name"], customer["phone"], customer["email"], customer["address"],
              grand_total, payment_method, _money(total_discount), paid_amount, due_amount, payment_status))
        sale_id = cur.fetchone()[0]

        if due_amount > 0:
            _save_customer(cur, business_id, customer)
        if paid_amount > 0:
            cur.execute("""
                INSERT INTO payment_history
                (sale_id, business_id, customer_name, customer_phone, amount, payment_method, notes)
                VALUES (%s, %s, %s, %s, %s, %s, 'Initial payment')
            """, (sale_id, business_id, customer["name"], customer["phone"], paid_amount, payment_method))

        _insert_lines(cur, business_id, sale_id, lines)
        conn.commit()
        log.info("SALE SUCCESS: id=%s paid=%s due=%s", sale_id, paid_amount, due_amount)
        return {"status": "ok", "sale_id": sale_id,
                "grand_total": float(grand_total), "due_amount": float(due_amount)}
    except SaleError as e:
        conn.rollback()
        return {"status": "error", "message": e.message}, e.status
    except ValueError as e:
        conn.rollback()
        return {"status": "error", "message": str(e) or "Invalid value in cart."}, 400
    except Exception:
        log.exception("Sale create failed")
        conn.rollback()
        return {"status": "error", "message": "The transaction could not be saved. Nothing was charged; please try again."}, 500
    finally:
        cur.close()
        conn.close()


# =========================================================
# EDIT AN EXISTING INVOICE (add items, change quantities)
# =========================================================

EDIT_ROLES = ("admin", "business_owner", "manager")


@app.route("/sales/edit/<int:sale_id>")
def sale_edit(sale_id):
    if session.get("role") not in EDIT_ROLES:
        flash("Only the business owner or a manager can edit invoices.", "error")
        return redirect(url_for("sale_details", sale_id=sale_id))
    business_id = current_business_id()
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT sale_id, customer_name, customer_phone, customer_email, customer_address,
                   payment_method, COALESCE(paid_amount, 0), total_amount, status, created_at
            FROM sales WHERE sale_id=%s AND business_id=%s
        """, (sale_id, business_id))
        sale = cur.fetchone()
        if not sale:
            flash("Invoice not found.", "error")
            return redirect("/sales")
        problem = _edit_blocker(cur, sale_id, sale[8])
        if problem:
            flash(problem, "error")
            return redirect(url_for("sale_details", sale_id=sale_id))
        cur.execute("""
            SELECT si.sale_item_id, si.product_id, COALESCE(si.product_name, p.product_name, 'Item'),
                   COALESCE(si.sku, p.sku), si.quantity, si.unit_price, COALESCE(si.discount_amount, 0),
                   COALESCE(p.stock_quantity, 0)
            FROM sale_items si LEFT JOIN products p ON p.product_id = si.product_id
            WHERE si.sale_id=%s ORDER BY si.sale_item_id
        """, (sale_id,))
        lines = [{
            "line_id": r[0], "id": r[1], "name": r[2], "sku": r[3] or "", "qty": r[4],
            "price": float(r[5]), "discount": float(r[6]),
            # this invoice already holds r[4] units, so they count as available again
            "stock": (int(r[7]) + r[4]) if r[1] else 999999,
        } for r in cur.fetchall()]
    finally:
        cur.close()
        conn.close()

    edit_sale = {
        "sale_id": sale[0], "customer_name": sale[1] or "", "customer_phone": sale[2] or "",
        "customer_email": sale[3] or "", "customer_address": sale[4] or "",
        "payment_method": sale[5] or "cash", "already_paid": float(sale[6]),
        "original_total": float(sale[7]), "date": sale[9].strftime("%d %b %Y %I:%M %p") if sale[9] else "",
        "lines": lines,
    }
    return render_template("sales.html", business_id=business_id, edit_sale=edit_sale,
                           full_name=session.get("full_name"), role=session.get("role"))


@app.route("/api/sales/<int:sale_id>/update", methods=["POST"])
def api_sales_update(sale_id):
    if session.get("role") not in EDIT_ROLES:
        return {"status": "error", "message": "Only the business owner or a manager can edit invoices."}, 403
    data = request.get_json(silent=True) or {}
    parsed = _parse_sale_payload(data)
    if isinstance(parsed, tuple) and len(parsed) == 2 and isinstance(parsed[1], int):
        return parsed
    items, customer, payment_method, received_now = parsed

    business_id = current_business_id()
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT COALESCE(paid_amount, 0), total_amount, status
            FROM sales WHERE sale_id=%s AND business_id=%s FOR UPDATE
        """, (sale_id, business_id))
        sale = cur.fetchone()
        if not sale:
            raise SaleError("Invoice not found.", 404)
        problem = _edit_blocker(cur, sale_id, sale[2])
        if problem:
            raise SaleError(problem, 409)
        already_paid, old_total = _money(sale[0]), _money(sale[1])

        # Put the stock of the old lines back, then price the edited cart.
        cur.execute("SELECT sale_item_id, product_id, quantity, unit_price FROM sale_items WHERE sale_id=%s",
                    (sale_id,))
        old_lines = cur.fetchall()
        original = {row[0]: (row[1], row[3]) for row in old_lines}
        for _line_id, product_id, qty, _price in old_lines:
            if product_id:
                cur.execute("UPDATE products SET stock_quantity = stock_quantity + %s "
                            "WHERE product_id=%s AND business_id=%s", (qty, product_id, business_id))
        cur.execute("DELETE FROM sale_items WHERE sale_id=%s", (sale_id,))

        lines, subtotal, total_discount = _build_lines(
            cur, business_id, items, original_lines=original,
            original_products={row[1] for row in old_lines if row[1]})
        grand_total = _money(subtotal - total_discount)
        if grand_total < already_paid:
            raise SaleError(
                f"The new total ({grand_total}) is less than the amount already paid ({already_paid}). "
                "Use Refund / Return for money going back to the customer.", 400)

        received_now = min(received_now, grand_total - already_paid)
        paid_amount = already_paid + received_now
        due_amount = _money(grand_total - paid_amount)
        _require_customer_for_due(due_amount, customer)

        cur.execute("""
            UPDATE sales
            SET customer_name=%s, customer_phone=%s, customer_email=%s, customer_address=%s,
                total_amount=%s, discount_amount=%s, payment_method=%s,
                paid_amount=%s, due_amount=%s, payment_status=%s, updated_at=NOW()
            WHERE sale_id=%s AND business_id=%s
        """, (customer["name"], customer["phone"], customer["email"], customer["address"],
              grand_total, _money(total_discount), payment_method,
              paid_amount, due_amount, _payment_status(paid_amount, due_amount), sale_id, business_id))
        # Keep the payment history consistent with the (possibly new) customer.
        cur.execute("UPDATE payment_history SET customer_name=%s, customer_phone=%s WHERE sale_id=%s",
                    (customer["name"], customer["phone"], sale_id))
        if received_now > 0:
            cur.execute("""
                INSERT INTO payment_history
                (sale_id, business_id, customer_name, customer_phone, amount, payment_method, notes)
                VALUES (%s, %s, %s, %s, %s, %s, 'Payment received when invoice was updated')
            """, (sale_id, business_id, customer["name"], customer["phone"], received_now, payment_method))
        if due_amount > 0:
            _save_customer(cur, business_id, customer)

        _insert_lines(cur, business_id, sale_id, lines)
        conn.commit()
        log_action("edit_sale", "sale", sale_id,
                   f"Invoice updated: total {old_total} -> {grand_total}, received now {received_now}")
        return {"status": "ok", "sale_id": sale_id,
                "grand_total": float(grand_total), "due_amount": float(due_amount)}
    except SaleError as e:
        conn.rollback()
        return {"status": "error", "message": e.message}, e.status
    except ValueError as e:
        conn.rollback()
        return {"status": "error", "message": str(e) or "Invalid value in cart."}, 400
    except Exception:
        log.exception("Sale update failed")
        conn.rollback()
        return {"status": "error", "message": "The invoice could not be updated. Nothing was changed."}, 500
    finally:
        cur.close()
        conn.close()


@app.route("/api/sales/recent")
def api_sales_recent():
    """Recent invoices for the Sales screen (search by invoice no., name or phone)."""
    q = (request.args.get("q") or "").strip()[:60]
    phone = (request.args.get("phone") or "").strip()[:40]
    business_id = current_business_id()
    conn = get_connection()
    cur = conn.cursor()
    try:
        sql = """
            SELECT sale_id, COALESCE(customer_name, ''), COALESCE(customer_phone, ''), total_amount,
                   COALESCE(due_amount, 0), created_at
            FROM sales WHERE business_id=%s AND status='completed'
        """
        params = [business_id]
        if phone:
            sql += " AND customer_phone=%s AND created_at > NOW() - INTERVAL '2 days'"
            params.append(phone)
        elif q:
            sql += " AND (CAST(sale_id AS TEXT)=%s OR customer_name ILIKE %s OR customer_phone ILIKE %s)"
            params += [q.lstrip("#"), f"%{q}%", f"%{q}%"]
        sql += " ORDER BY sale_id DESC LIMIT 15"
        cur.execute(sql, params)
        rows = cur.fetchall()
    finally:
        cur.close()
        conn.close()
    return {"status": "ok", "can_edit": session.get("role") in EDIT_ROLES, "invoices": [{
        "id": r[0], "name": r[1], "phone": r[2], "total": float(r[3]), "due": float(r[4]),
        "date": r[5].strftime("%d %b, %I:%M %p") if r[5] else "",
    } for r in rows]}


# =========================================================
# SALE HELPERS
# =========================================================

class SaleError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _money(value):
    return Decimal(str(value)).quantize(Decimal("0.01"))


def _payment_status(paid, due):
    if due <= 0:
        return "paid"
    return "partial" if paid > 0 else "unpaid"


def _require_customer_for_due(due_amount, customer):
    if due_amount > 0 and (not customer["name"] or not customer["phone"]):
        raise SaleError("Customer name and phone are required when a sale has an outstanding due amount.")


def _parse_sale_payload(data):
    items = data.get("items")
    if not isinstance(items, list) or not items:
        return {"status": "error", "message": "Cart is empty"}, 400
    if len(items) > 500:
        return {"status": "error", "message": "Invalid cart."}, 400
    try:
        paid_amount = to_money(data.get("paid_amount") or 0)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}, 400
    payment_method = (data.get("payment_method") or "cash").strip().lower()
    if payment_method not in ("cash", "card", "bank", "online", "credit"):
        payment_method = "cash"
    customer = {
        "name": (data.get("customer_name") or "").strip()[:150],
        "phone": (data.get("customer_phone") or "").strip()[:40],
        "email": (data.get("customer_email") or "").strip()[:150],
        "address": (data.get("customer_address") or "").strip()[:500],
    }
    return items, customer, payment_method, paid_amount


def _edit_blocker(cur, sale_id, status):
    if status != "completed":
        return "Only completed invoices can be edited."
    cur.execute("SELECT 1 FROM refunds WHERE sale_id=%s LIMIT 1", (sale_id,))
    if cur.fetchone():
        return "This invoice already has a refund, so it cannot be edited. Create a new sale instead."
    return None


def _build_lines(cur, business_id, items, original_lines=None, original_products=frozenset()):
    """Validate the cart, lock products and compute every line. Raises SaleError/ValueError."""
    original_lines = original_lines or {}
    lines = []
    subtotal = Decimal("0")
    total_discount = Decimal("0")
    for item in items:
        if not isinstance(item, dict):
            raise SaleError("Invalid cart.")
        try:
            qty = int(item.get("quantity") or 0)
        except (TypeError, ValueError):
            raise SaleError("Invalid quantity")
        if qty <= 0 or qty > 1_000_000:
            raise SaleError("Invalid quantity")
        disc_pct = min(Decimal("100"), to_money(item.get("discount_percent") or 0))
        pid = item.get("product_id")
        line_id = item.get("line_id")

        if pid:
            cur.execute("""
                SELECT product_id, product_name, sku, sale_price, stock_quantity, status
                FROM products WHERE product_id = %s AND business_id = %s FOR UPDATE
            """, (pid, business_id))
            prod = cur.fetchone()
            if not prod:
                raise SaleError("Product not found", 404)
            p_id, p_name, p_sku, p_price, p_stock, p_status = prod
            if p_status != "active" and p_id not in original_products:
                raise SaleError("Product '%s' is inactive" % p_name)
            already = sum(line["qty"] for line in lines if line["id"] == p_id)
            if qty + already > int(p_stock or 0):
                raise SaleError("Not enough stock for '%s'. Available: %s" % (p_name, int(p_stock or 0) - already))
            # Lines that were already on the invoice keep their original price.
            if line_id in original_lines and original_lines[line_id][0] == p_id:
                price = _money(original_lines[line_id][1])
            else:
                price = _money(p_price or 0)
            name, sku = p_name, p_sku
        else:
            if line_id in original_lines and original_lines[line_id][0] is None:
                price = _money(original_lines[line_id][1])
            else:
                price = to_money(item.get("unit_price") or 0)
            name = (item.get("product_name") or "").strip()[:200] or "Manual Item"
            sku = (item.get("sku") or "").strip()[:80] or None
            p_id = None

        gross = price * qty
        disc = (gross * disc_pct / Decimal("100")).quantize(Decimal("0.01"))
        subtotal += gross
        total_discount += disc
        lines.append({"id": p_id, "name": name, "sku": sku, "price": price, "qty": qty,
                      "disc_pct": disc_pct, "disc_amt": disc, "total": gross - disc})
    return lines, subtotal, total_discount


def _insert_lines(cur, business_id, sale_id, lines):
    for li in lines:
        cur.execute("""
            INSERT INTO sale_items
            (sale_id, product_id, product_name, sku, quantity, unit_price, total_price,
             discount_percent, discount_amount)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (sale_id, li["id"], li["name"], li["sku"], li["qty"], li["price"],
              li["total"], li["disc_pct"], li["disc_amt"]))
        if li["id"]:
            cur.execute("""
                UPDATE products SET stock_quantity = stock_quantity - %s
                WHERE product_id = %s AND business_id = %s
            """, (li["qty"], li["id"], business_id))


def _save_customer(cur, business_id, customer):
    """Create or update the customer record for a credit sale (matched by phone)."""
    cur.execute("""
        SELECT customer_id FROM customers
        WHERE business_id = %s AND phone = %s
        ORDER BY customer_id LIMIT 1 FOR UPDATE
    """, (business_id, customer["phone"]))
    existing = cur.fetchone()
    if existing:
        cur.execute("""
            UPDATE customers
            SET customer_name = %s,
                email = COALESCE(NULLIF(%s, ''), email),
                address = COALESCE(NULLIF(%s, ''), address)
            WHERE customer_id = %s AND business_id = %s
        """, (customer["name"], customer["email"], customer["address"], existing[0], business_id))
    else:
        cur.execute("""
            INSERT INTO customers (business_id, customer_name, phone, email, address, status)
            VALUES (%s, %s, %s, %s, %s, 'active')
        """, (business_id, customer["name"], customer["phone"],
              customer["email"] or None, customer["address"] or None))
