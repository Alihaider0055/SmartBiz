"""SmartBiz routes: refunds."""
import logging

from flask import flash, redirect, render_template, request, session

from smartbiz.core import app, current_business_id, login_required
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.refunds")


# =========================================================
# REFUND / RETURN
# =========================================================

@app.route("/refund")
def refund():
    if not login_required():
        return redirect("/login")

    sale_id = request.args.get("sale_id", "").strip()
    sale = None
    items = []

    if sale_id:
        conn = get_connection()
        cur = conn.cursor()

        cur.execute("""
            SELECT s.sale_id, b.business_name, s.customer_name,
                   s.customer_phone, s.total_amount, s.payment_method,
                   s.status, s.created_at
            FROM sales s
            JOIN businesses b ON s.business_id = b.business_id
            WHERE s.sale_id = %s AND s.business_id = %s
        """, (sale_id, current_business_id(cur)))
        sale = cur.fetchone()

        if sale:
            cur.execute("""
                SELECT COALESCE(si.product_name, p.product_name, 'Item'), COALESCE(si.sku, p.sku), si.quantity,
                       si.unit_price, si.total_price, si.sale_item_id
                FROM sale_items si
                LEFT JOIN products p ON si.product_id = p.product_id
                JOIN sales s ON s.sale_id = si.sale_id
                WHERE si.sale_id = %s AND s.business_id = %s
                ORDER BY si.sale_item_id
            """, (sale_id, current_business_id(cur)))
            items = cur.fetchall()

        cur.close()
        conn.close()

    return render_template("refund.html",
                           sale=sale,
                           items=items,
                           sale_id=sale_id,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/refund/search")
def refund_search():
    if not login_required():
        return redirect("/login")

    phone = request.args.get("phone", "").strip()
    if not phone:
        return redirect("/refund")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT sale_id FROM sales
        WHERE customer_phone = %s AND business_id = %s
        ORDER BY sale_id DESC LIMIT 1
    """, (phone, current_business_id(cur)))
    row = cur.fetchone()
    cur.close()
    conn.close()

    if row:
        return redirect("/refund?sale_id=" + str(row[0]))
    return redirect("/refund")


@app.route("/refund/create", methods=["POST"])
def refund_create():
    if not login_required():
        return redirect("/refund")

    sale_id = request.form.get("sale_id")
    if not sale_id:
        return redirect("/refund")

    conn = get_connection()
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT business_id, customer_name, customer_phone
            FROM sales WHERE sale_id = %s AND business_id = %s
            FOR UPDATE
        """, (sale_id, current_business_id(cur)))
        sale = cur.fetchone()

        if not sale:
            cur.close()
            conn.close()
            return redirect("/refund")

        business_id, cname, cphone = sale

        cur.execute("""
            SELECT si.sale_item_id, si.product_id, si.quantity,
                   CASE WHEN si.quantity > 0 THEN si.total_price / si.quantity ELSE si.unit_price END,
                   COALESCE(si.product_name, p.product_name),
                   COALESCE((SELECT SUM(ri.quantity)
                             FROM refund_items ri
                             JOIN refunds r ON r.refund_id = ri.refund_id
                             WHERE r.sale_id = si.sale_id
                               AND (ri.sale_item_id = si.sale_item_id OR
                                    (ri.sale_item_id IS NULL
                                     AND ri.product_id IS NOT DISTINCT FROM si.product_id
                                     AND ri.product_name = COALESCE(si.product_name, p.product_name, 'Unknown')))), 0) AS returned_qty
            FROM sale_items si
            LEFT JOIN products p ON si.product_id = p.product_id
            JOIN sales s ON s.sale_id = si.sale_id
            WHERE si.sale_id = %s AND s.business_id = %s
        """, (sale_id, current_business_id(cur)))
        sale_items_list = cur.fetchall()

        refund_total = 0
        refund_item_list = []

        for si in sale_items_list:
            item_id = si[0]
            qty_return_text = request.form.get("return_qty_" + str(item_id), "0")
            try:
                qty_return = int(qty_return_text)
                if qty_return < 0:
                    qty_return = 0
            except ValueError:
                qty_return = 0

            remaining_qty = max(0, int(si[2] or 0) - int(si[5] or 0))
            if qty_return > remaining_qty:
                raise ValueError("Return quantity exceeds the remaining quantity for " + str(si[4] or "this item"))
            if qty_return > 0:
                unit_price = float(si[3] or 0)
                line_total = unit_price * qty_return
                refund_total += line_total
                refund_item_list.append({
                    "sale_item_id": si[0],
                    "product_id": si[1],
                    "product_name": si[4] or "Unknown",
                    "quantity": qty_return,
                    "unit_price": unit_price,
                    "total_price": line_total
                })

        if refund_total <= 0:
            cur.close()
            conn.close()
            return redirect("/refund?sale_id=" + sale_id)

        cur.execute("""
            INSERT INTO refunds
            (sale_id, business_id, customer_name, customer_phone,
             amount, reason, refund_method, status)
            VALUES (%s, %s, %s, %s, %s, %s, 'cash', 'completed')
            RETURNING refund_id
        """, (sale_id, business_id, cname, cphone, refund_total,
              request.form.get("reason", "")[:500]))
        refund_id = cur.fetchone()[0]

        for ri in refund_item_list:
            cur.execute("""
                INSERT INTO refund_items
                (refund_id, sale_item_id, product_id, product_name, quantity,
                 unit_price, total_price)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (refund_id, ri["sale_item_id"], ri["product_id"], ri["product_name"],
                  ri["quantity"], ri["unit_price"], ri["total_price"]))

            if ri["product_id"]:
                cur.execute("""
                    UPDATE products
                    SET stock_quantity = stock_quantity + %s
                    WHERE product_id = %s AND business_id = %s
                """, (ri["quantity"], ri["product_id"], business_id))

        # Reduce the outstanding receivable first. Only the amount beyond the
        # remaining due is treated as cash returned to the customer.
        cur.execute("""
            SELECT total_amount, COALESCE(paid_amount,0), COALESCE(due_amount,0)
            FROM sales WHERE sale_id=%s AND business_id=%s FOR UPDATE
        """, (sale_id, business_id))
        sale_amounts = cur.fetchone()
        old_total, old_paid, old_due = [float(v or 0) for v in sale_amounts]
        new_total = max(0.0, old_total - refund_total)
        due_reduction = min(old_due, refund_total)
        cash_refund = max(0.0, refund_total - due_reduction)
        new_paid = max(0.0, old_paid - cash_refund)
        new_due = max(0.0, new_total - new_paid)
        new_status = "paid" if new_due <= 0 else ("partial" if new_paid > 0 else "unpaid")
        cur.execute("""
            UPDATE sales SET total_amount=%s, paid_amount=%s,
                due_amount=%s, payment_status=%s
            WHERE sale_id=%s AND business_id=%s
        """, (new_total, new_paid, new_due, new_status, sale_id, business_id))
        if cash_refund > 0:
            cur.execute("""
                INSERT INTO payment_history
                    (sale_id, business_id, customer_name, customer_phone,
                     amount, payment_method, notes)
                VALUES (%s, %s, %s, %s, %s, 'cash', 'Cash refund issued')
            """, (sale_id, business_id, cname, cphone, -cash_refund))

        conn.commit()
        log.info("REFUND SUCCESS: id=%s amount=%.2f" % (refund_id, refund_total))
        flash("Refund saved successfully.", "success")

    except ValueError as e:
        conn.rollback()
        cur.close()
        conn.close()
        flash(str(e), "error")
        return redirect("/refund?sale_id=" + str(sale_id))
    except Exception:
        log.exception("Refund error")
        conn.rollback()
        cur.close()
        conn.close()
        flash("The refund could not be processed. No changes were saved.", "error")
        return redirect("/refund?sale_id=" + str(sale_id))

    cur.close()
    conn.close()
    return redirect("/sales")
