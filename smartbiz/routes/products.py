"""SmartBiz routes: products."""
import logging

import psycopg2
from flask import flash, redirect, render_template, request, session, url_for

from smartbiz.core import app, current_business_id, log_action, login_required, to_money
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.products")


# =========================================================
# PRODUCTS
# =========================================================

@app.route("/products")
def products():
    if not login_required():
        return redirect("/login")

    search = request.args.get("search", "").strip()
    conn = get_connection()
    cur = conn.cursor()
    business_id = current_business_id(cur)

    if search:
        cur.execute("""
            SELECT p.product_id, p.product_name, p.sku, p.category,
                   b.business_name, p.purchase_price, p.sale_price,
                   p.stock_quantity, p.minimum_stock_level, p.status,
                   p.barcode
            FROM products p
            JOIN businesses b ON p.business_id = b.business_id
            WHERE p.business_id = %s AND (
                  p.product_name ILIKE %s
               OR COALESCE(p.sku, '') ILIKE %s
               OR COALESCE(p.category, '') ILIKE %s
               OR COALESCE(p.barcode, '') ILIKE %s)
            ORDER BY p.product_id DESC
        """, (business_id, f"%{search}%", f"%{search}%", f"%{search}%", f"%{search}%"))
    else:
        cur.execute("""
            SELECT p.product_id, p.product_name, p.sku, p.category,
                   b.business_name, p.purchase_price, p.sale_price,
                   p.stock_quantity, p.minimum_stock_level, p.status,
                   p.barcode
            FROM products p
            JOIN businesses b ON p.business_id = b.business_id
            WHERE p.business_id = %s
            ORDER BY p.product_id DESC
        """, (business_id,))

    products_data = cur.fetchall()

    cur.execute("SELECT business_id, business_name FROM businesses WHERE business_id = %s", (business_id,))
    businesses_data = cur.fetchall()

    cur.close()
    conn.close()

    return render_template("products.html",
                           products=products_data,
                           businesses=businesses_data,
                           search=search,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


def _product_form():
    """Validate product form fields. Raises ValueError with a friendly message."""
    name = request.form.get("product_name", "").strip()[:200]
    if not name:
        raise ValueError("Product name is required.")
    data = {
        "product_name": name,
        "sku": request.form.get("sku", "").strip()[:80] or None,
        "category": request.form.get("category", "").strip()[:100],
        "barcode": request.form.get("barcode", "").strip()[:80] or None,
        "purchase_price": to_money(request.form.get("purchase_price")),
        "sale_price": to_money(request.form.get("sale_price")),
        "stock_quantity": _whole_number(request.form.get("stock_quantity"), "Stock quantity"),
        "minimum_stock_level": _whole_number(request.form.get("minimum_stock_level"), "Minimum stock", default=5),
    }
    return data


def _whole_number(value, label, default=0):
    text = "" if value is None else str(value).strip()
    if text == "":
        return default
    try:
        number = int(text)
    except ValueError:
        raise ValueError(label + " must be a whole number.")
    if number < 0 or number > 10_000_000:
        raise ValueError(label + " must be between 0 and 10,000,000.")
    return number


def _duplicate_code(cur, business_id, data, exclude_id=None):
    for field in ("sku", "barcode"):
        if data[field]:
            cur.execute(f"SELECT 1 FROM products WHERE business_id=%s AND LOWER({field})=LOWER(%s) "
                        "AND (%s IS NULL OR product_id<>%s) LIMIT 1",
                        (business_id, data[field], exclude_id, exclude_id))
            if cur.fetchone():
                return f"Another product already uses this {field.upper()}."
    return None


@app.route("/products/add", methods=["POST"])
def add_product():
    business_id = current_business_id()
    try:
        data = _product_form()
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect("/products")

    conn = get_connection()
    cur = conn.cursor()
    try:
        problem = _duplicate_code(cur, business_id, data)
        if problem:
            flash(problem, "error")
            return redirect("/products")
        cur.execute("""
            INSERT INTO products
            (business_id, product_name, sku, category, barcode,
             purchase_price, sale_price, stock_quantity, minimum_stock_level, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'active')
            RETURNING product_id
        """, (business_id, data["product_name"], data["sku"], data["category"], data["barcode"],
              data["purchase_price"], data["sale_price"], data["stock_quantity"], data["minimum_stock_level"]))
        product_id = cur.fetchone()[0]
        conn.commit()
        log_action("create_product", "product", product_id, "Product added: " + data["product_name"], conn)
        flash("Product added: " + data["product_name"], "success")
    except Exception:
        conn.rollback()
        log.exception("Add product failed")
        flash("The product could not be saved. Please check the details.", "error")
    finally:
        cur.close()
        conn.close()
    return redirect("/products")


@app.route("/products/add-stock", methods=["POST"])
def add_stock():
    business_id = current_business_id()
    product_id = request.form.get("product_id")
    try:
        qty = _whole_number(request.form.get("quantity"), "Quantity")
        if qty <= 0:
            raise ValueError("Quantity must be at least 1.")
        pp_text = request.form.get("purchase_price", "").strip()
        sp_text = request.form.get("sale_price", "").strip()
        new_purchase_price = to_money(pp_text) if pp_text else None
        new_sale_price = to_money(sp_text) if sp_text else None
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect("/products")
    if not product_id or not str(product_id).isdigit():
        return redirect("/products")

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            UPDATE products
            SET stock_quantity = stock_quantity + %s,
                purchase_price = COALESCE(%s, purchase_price),
                sale_price = COALESCE(%s, sale_price)
            WHERE product_id = %s AND business_id = %s
            RETURNING product_name, stock_quantity
        """, (qty, new_purchase_price, new_sale_price, product_id, business_id))
        row = cur.fetchone()
        conn.commit()
        if row:
            log_action("add_stock", "product", int(product_id), f"Added {qty} units to {row[0]}", conn)
            flash(f"Stock updated: {row[0]} now has {row[1]} units.", "success")
    except Exception:
        conn.rollback()
        log.exception("Add stock failed")
        flash("Stock could not be updated.", "error")
    finally:
        cur.close()
        conn.close()
    return redirect("/products")


@app.route("/stock")
def stock_view():
    if not login_required():
        return redirect("/login")

    search = request.args.get("search", "").strip()

    conn = get_connection()
    cur = conn.cursor()
    business_id = current_business_id(cur)

    if search:
        cur.execute("""
            SELECT product_name, stock_quantity, sale_price,
                   minimum_stock_level, barcode, sku
            FROM products
            WHERE business_id = %s AND status = 'active'
              AND (product_name ILIKE %s OR COALESCE(barcode, '') ILIKE %s)
            ORDER BY product_name
        """, (business_id, f"%{search}%", f"%{search}%"))
    else:
        cur.execute("""
            SELECT product_name, stock_quantity, sale_price,
                   minimum_stock_level, barcode, sku
            FROM products
            WHERE business_id = %s AND status = 'active'
            ORDER BY product_name
        """, (business_id,))

    rows = cur.fetchall()

    total_value = 0
    low_count = 0
    out_count = 0
    for r in rows:
        stock = r[1] or 0
        price = float(r[2] or 0)
        total_value += stock * price
        if stock <= 0:
            out_count += 1
        elif stock <= (r[3] or 0):
            low_count += 1

    cur.close()
    conn.close()

    return render_template("stock.html",
                           products=rows,
                           search=search,
                           total_value=total_value,
                           low_count=low_count,
                           out_count=out_count,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/api/products/search")
def api_products_search():
    if not login_required():
        return {"error": "not logged in"}, 401

    q = request.args.get("q", "").strip()
    if not q:
        return []

    conn = get_connection()
    cur = conn.cursor()
    business_id = current_business_id(cur)
    cur.execute("""
        SELECT product_id, product_name, sku, barcode,
               stock_quantity, minimum_stock_level, sale_price, purchase_price
        FROM products
        WHERE business_id = %s AND status = 'active'
          AND (product_name ILIKE %s
               OR COALESCE(sku, '') ILIKE %s
               OR barcode = %s
               OR COALESCE(barcode, '') ILIKE %s)
        ORDER BY product_name
        LIMIT 15
    """, (business_id, f"%{q}%", f"%{q}%", q, f"%{q}%"))
    rows = cur.fetchall()
    cur.close()
    conn.close()

    return [{
        "id": r[0], "name": r[1], "sku": r[2], "barcode": r[3],
        "stock": r[4], "min_stock": r[5],
        "sale_price": float(r[6] or 0),
        "price": float(r[6] or 0),
        "purchase_price": float(r[7] or 0)
    } for r in rows]


@app.route("/api/products/top")
def api_products_top():
    if not login_required():
        return {"error": "not logged in"}, 401

    try:
        limit = int(request.args.get("limit", "5"))
        if limit < 1 or limit > 20:
            limit = 5
    except ValueError:
        limit = 5

    conn = get_connection()
    cur = conn.cursor()
    business_id = current_business_id(cur)
    cur.execute("""
        SELECT product_id, product_name, sku, barcode,
               stock_quantity, minimum_stock_level, sale_price
        FROM products
        WHERE business_id = %s AND status = 'active'
        ORDER BY product_name
        LIMIT %s
    """, (business_id, limit))
    rows = cur.fetchall()
    cur.close()
    conn.close()

    return [{
        "id": r[0], "name": r[1], "sku": r[2], "barcode": r[3],
        "stock": r[4], "min_stock": r[5],
        "sale_price": float(r[6] or 0),
        "price": float(r[6] or 0)
    } for r in rows]


@app.route("/products/details/<int:product_id>")
def product_details(product_id):
    if not login_required():
        return redirect("/products")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT p.product_id, p.product_name, p.sku, p.category,
               b.business_name, p.purchase_price, p.sale_price,
               p.stock_quantity, p.minimum_stock_level, p.status,
               p.created_at, p.barcode
        FROM products p
        JOIN businesses b ON p.business_id = b.business_id
        WHERE p.product_id = %s AND p.business_id = %s
    """, (product_id, current_business_id(cur)))
    product = cur.fetchone()
    cur.close()
    conn.close()

    if product is None:
        return redirect("/products")

    return render_template("product_details.html",
                           product=product,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/products/edit/<int:product_id>", methods=["GET", "POST"])
def edit_product(product_id):
    if not login_required():
        return redirect("/products")

    conn = get_connection()
    cur = conn.cursor()

    if request.method == "POST":
        business_id = current_business_id()
        try:
            data = _product_form()
            problem = _duplicate_code(cur, business_id, data, exclude_id=product_id)
            if problem:
                raise ValueError(problem)
            cur.execute("""
                UPDATE products
                SET product_name=%s, sku=%s, category=%s, purchase_price=%s, sale_price=%s,
                    stock_quantity=%s, minimum_stock_level=%s, barcode=%s
                WHERE product_id=%s AND business_id=%s
            """, (data["product_name"], data["sku"], data["category"], data["purchase_price"],
                  data["sale_price"], data["stock_quantity"], data["minimum_stock_level"],
                  data["barcode"], product_id, business_id))
            conn.commit()
            log_action("edit_product", "product", product_id, "Product updated: " + data["product_name"], conn)
            flash("Product saved.", "success")
        except ValueError as exc:
            conn.rollback()
            flash(str(exc), "error")
            cur.close()
            conn.close()
            return redirect(url_for("edit_product", product_id=product_id))
        cur.close()
        conn.close()
        return redirect("/products")

    cur.execute("""
        SELECT product_id, business_id, product_name, sku, category,
               purchase_price, sale_price, stock_quantity,
               minimum_stock_level, status, barcode
        FROM products WHERE product_id = %s AND business_id = %s
    """, (product_id, current_business_id(cur)))
    product = cur.fetchone()

    cur.execute("SELECT business_id, business_name FROM businesses WHERE business_id = %s", (current_business_id(cur),))
    businesses_data = cur.fetchall()
    cur.close()
    conn.close()

    if product is None:
        return redirect("/products")

    return render_template("edit_product.html",
                           product=product,
                           businesses=businesses_data,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/products/toggle/<int:product_id>", methods=["POST"])
def toggle_product(product_id):
    if not login_required():
        return redirect("/products")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        UPDATE products
        SET status = CASE WHEN status='active' THEN 'inactive' ELSE 'active' END
        WHERE product_id = %s AND business_id = %s
    """, (product_id, current_business_id(cur)))
    conn.commit()
    cur.close()
    conn.close()
    return redirect("/products")


@app.route("/products/delete/<int:product_id>", methods=["POST"])
def delete_product(product_id):
    if not login_required():
        return redirect("/products")

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM products WHERE product_id = %s AND business_id = %s",
                    (product_id, current_business_id(cur)))
        conn.commit()
        if cur.rowcount:
            log_action("delete_product", "product", product_id, "Product deleted", conn)
            flash("Product deleted.", "success")
    except psycopg2.errors.ForeignKeyViolation:
        # Product appears in sales/purchases history: keep the history intact
        # and deactivate the product instead of deleting it.
        conn.rollback()
        cur.execute("UPDATE products SET status='inactive' WHERE product_id=%s AND business_id=%s",
                    (product_id, current_business_id(cur)))
        conn.commit()
        flash("This product has sales or purchase history, so it was deactivated instead of deleted.", "warning")
    except Exception:
        conn.rollback()
        log.exception("Delete product failed")
        flash("The product could not be deleted.", "error")
    finally:
        cur.close()
        conn.close()
    return redirect("/products")


# =========================================================
# STOCK ALERTS
# =========================================================

@app.route("/stock-alert")
def stock_alert():
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()
    business_id = current_business_id(cur)

    cur.execute("""
        SELECT product_id, product_name, sku, barcode,
               stock_quantity, minimum_stock_level
        FROM products
        WHERE business_id = %s AND status = 'active' AND stock_quantity <= 0
        ORDER BY product_name
    """, (business_id,))
    out_of_stock = cur.fetchall()

    cur.execute("""
        SELECT product_id, product_name, sku, barcode,
               stock_quantity, minimum_stock_level
        FROM products
        WHERE business_id = %s AND status = 'active'
          AND stock_quantity > 0
          AND stock_quantity <= minimum_stock_level
        ORDER BY stock_quantity ASC
    """, (business_id,))
    low_stock = cur.fetchall()

    cur.execute("SELECT COUNT(*) FROM products WHERE business_id = %s AND status = 'active'", (business_id,))
    total_products = cur.fetchone()[0]

    cur.close()
    conn.close()

    out_count = len(out_of_stock)
    low_count = len(low_stock)
    healthy_count = total_products - out_count - low_count

    return render_template("stock_alert.html",
                           out_of_stock=out_of_stock,
                           low_stock=low_stock,
                           out_count=out_count,
                           low_count=low_count,
                           total_products=total_products,
                           healthy_count=healthy_count,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


# =========================================================
# BARCODE LABELS
# =========================================================

@app.route("/barcode-print")
def barcode_print():
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()

    business_filter = current_business_id(cur)
    businesses_data = []
    category_filter = request.args.get("category", "").strip()

    try:
        copies = int(request.args.get("copies", "1"))
        if copies < 1 or copies > 50:
            copies = 1
    except ValueError:
        copies = 1

    conditions = ["p.status = 'active'"]
    params = []

    conditions.append("p.business_id = %s")
    params.append(business_filter)

    if category_filter:
        conditions.append("p.category ILIKE %s")
        params.append(f"%{category_filter}%")

    where_clause = " AND ".join(conditions)

    cur.execute("""
        SELECT p.product_id, p.product_name, p.sku, p.barcode,
               p.stock_quantity, p.sale_price, b.business_name
        FROM products p
        JOIN businesses b ON p.business_id = b.business_id
        WHERE """ + where_clause + """
        ORDER BY p.product_name
        LIMIT 500
    """, params)

    products = cur.fetchall()
    cur.close()
    conn.close()

    return render_template("barcode_print.html",
                           businesses=businesses_data,
                           products=products,
                           copies=copies,
                           business_filter=business_filter,
                           category_filter=category_filter,
                           full_name=session.get("full_name"),
                           role=session.get("role"))
