"""Business flow, data-integrity and security tests against a real database."""
import io
import zipfile

import psycopg2
import pytest
from conftest import csrf_from, signup_and_login, unique
from werkzeug.security import generate_password_hash

from smartbiz.db import get_connection

PASSWORD = "Str0ng!Passw0rd"


def query(sql, params=()):
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        rows = cur.fetchall() if cur.description else None
        conn.commit()
        return rows
    finally:
        cur.close()
        conn.close()


def business_of(username):
    return query("SELECT business_id FROM users WHERE username=%s", (username,))[0][0]


def add_product(client, token, name="Soap", price="100", cost="60", stock="10", **extra):
    data = {"product_name": name, "sku": extra.get("sku", unique("SKU")), "category": "General",
            "barcode": "", "purchase_price": cost, "sale_price": price, "stock_quantity": stock,
            "minimum_stock_level": "2", "csrf_token": token}
    r = client.post("/products/add", data=data)
    assert r.status_code == 302
    rows = query("SELECT product_id FROM products WHERE product_name=%s ORDER BY product_id DESC LIMIT 1", (name,))
    return rows[0][0] if rows else None


def make_sale(client, token, items, paid, customer=None):
    payload = {"items": items, "paid_amount": paid, "payment_method": "cash"}
    payload.update(customer or {})
    return client.post("/api/sales/create", json=payload, headers={"X-CSRF-Token": token})


# ---------------------------------------------------------------- sales flow

def test_full_sales_purchase_refund_flow(client):
    signup_and_login(client)
    token = csrf_from(client)
    pid = add_product(client, token, name=unique("Rice"), price="250", stock="20")

    # Product + manual item, partial payment -> customer auto-created, due recorded
    r = make_sale(client, token, [
        {"product_id": pid, "quantity": 4, "discount_percent": 0},
        {"product_name": "Delivery charge", "unit_price": 50, "quantity": 1},
    ], paid=600, customer={"customer_name": "Ali", "customer_phone": "03001112222"})
    assert r.status_code == 200, r.get_json()
    sale = r.get_json()
    assert sale["grand_total"] == 1050 and sale["due_amount"] == 450
    sale_id = sale["sale_id"]

    assert query("SELECT stock_quantity FROM products WHERE product_id=%s", (pid,))[0][0] == 16
    items = query("SELECT product_name, quantity FROM sale_items WHERE sale_id=%s ORDER BY sale_item_id", (sale_id,))
    assert [i[0] for i in items] == [items[0][0], "Delivery charge"], "manual item must be stored"

    for path in (f"/sales/details/{sale_id}", f"/sales/receipt/{sale_id}", "/ledger",
                 "/ledger/customer?phone=03001112222", f"/refund?sale_id={sale_id}"):
        assert client.get(path).status_code == 200, path
    assert "Delivery charge" in client.get(f"/sales/receipt/{sale_id}").get_data(as_text=True)

    # Receive the remaining due
    r = client.post("/ledger/receive-payment", data={"sale_id": sale_id, "amount": "450",
                                                     "payment_method": "cash", "csrf_token": token})
    assert r.status_code == 302
    assert query("SELECT due_amount, payment_status FROM sales WHERE sale_id=%s", (sale_id,))[0] == (0, "paid")

    # Refund 2 units, then an over-refund must be rejected without changes
    item_id = query("SELECT sale_item_id FROM sale_items WHERE sale_id=%s AND product_id=%s", (sale_id, pid))[0][0]
    r = client.post("/refund/create", data={"sale_id": sale_id, f"return_qty_{item_id}": "2",
                                            "reason": "damaged", "csrf_token": token})
    assert r.status_code == 302
    assert query("SELECT stock_quantity FROM products WHERE product_id=%s", (pid,))[0][0] == 18
    r = client.post("/refund/create", data={"sale_id": sale_id, f"return_qty_{item_id}": "5",
                                            "csrf_token": token})
    assert r.status_code == 302
    assert query("SELECT COUNT(*) FROM refunds WHERE sale_id=%s", (sale_id,))[0][0] == 1

    # Purchase increases stock
    r = client.post("/purchases/add", data={"supplier_name": "Wholesaler", "supplier_phone": "0300",
                                            "product_id": pid, "quantity": "5", "unit_price": "200",
                                            "paid_amount": "500", "payment_method": "cash", "csrf_token": token})
    assert r.status_code == 302
    assert query("SELECT stock_quantity FROM products WHERE product_id=%s", (pid,))[0][0] == 23
    purchase_id = query("SELECT purchase_id FROM purchases WHERE business_id=(SELECT business_id FROM products WHERE product_id=%s)", (pid,))[0][0]
    assert client.get(f"/purchases/details/{purchase_id}").status_code == 200
    assert client.get("/supplier-ledger/detail?phone=0300").status_code == 200

    # Expense
    r = client.post("/expenses", data={"category": "Rent", "description": "Shop rent", "amount": "1000",
                                       "expense_date": "2026-12-01", "csrf_token": token})
    assert r.status_code in (200, 302)
    for path in ("/reports", "/profit-loss", "/daily-summary", "/dashboard", "/stock-alert"):
        assert client.get(path).status_code == 200, path


def test_invalid_amounts_are_rejected(client):
    signup_and_login(client)
    token = csrf_from(client)
    pid = add_product(client, token, name=unique("Tea"), price="10", stock="5")
    for bad in (-50, "nan", "inf", "abc"):
        r = make_sale(client, token, [{"product_name": "X", "unit_price": bad, "quantity": 1}], paid=0)
        assert r.status_code == 400, bad
    r = make_sale(client, token, [{"product_id": pid, "quantity": 99}], paid=0)
    assert r.status_code == 400 and "stock" in r.get_json()["message"].lower()
    r = make_sale(client, token, [{"product_id": pid, "quantity": 1}], paid="-5")
    assert r.status_code == 400
    # Negative product price is refused
    name = unique("Neg")
    add_product(client, token, name=name, price="-10")
    assert not query("SELECT 1 FROM products WHERE product_name=%s", (name,))


def test_product_with_history_is_deactivated_not_deleted(client):
    signup_and_login(client)
    token = csrf_from(client)
    pid = add_product(client, token, name=unique("Milk"), price="5", stock="5")
    assert make_sale(client, token, [{"product_id": pid, "quantity": 1}], paid=5).status_code == 200
    client.post(f"/products/delete/{pid}", data={"csrf_token": token})
    assert query("SELECT status FROM products WHERE product_id=%s", (pid,))[0][0] == "inactive"


def test_duplicate_sku_is_rejected(client):
    signup_and_login(client)
    token = csrf_from(client)
    sku = unique("DUP")
    add_product(client, token, name=unique("A"), sku=sku)
    name_b = unique("B")
    add_product(client, token, name=name_b, sku=sku)
    assert not query("SELECT 1 FROM products WHERE product_name=%s", (name_b,))


# ---------------------------------------------------------------- tenants

def test_tenant_isolation(app):
    a, b = app.test_client(), app.test_client()
    signup_and_login(a)
    signup_and_login(b)
    ta, tb = csrf_from(a), csrf_from(b)
    pid = add_product(a, ta, name=unique("Secret"), price="10", stock="5")
    sale_id = make_sale(a, ta, [{"product_id": pid, "quantity": 1}], paid=10).get_json()["sale_id"]

    for path in (f"/sales/details/{sale_id}", f"/sales/receipt/{sale_id}", f"/products/details/{pid}",
                 f"/products/edit/{pid}"):
        r = b.get(path)
        assert r.status_code in (302, 404) or "Secret" not in r.get_data(as_text=True), path
    # B cannot sell, edit or delete A's product
    assert make_sale(b, tb, [{"product_id": pid, "quantity": 1}], paid=10).status_code == 404
    b.post(f"/products/delete/{pid}", data={"csrf_token": tb})
    b.post(f"/products/edit/{pid}", data={"product_name": "Hacked", "sale_price": "1", "purchase_price": "1",
                                          "stock_quantity": "0", "csrf_token": tb})
    assert query("SELECT product_name FROM products WHERE product_id=%s", (pid,))[0][0].startswith("Secret")
    assert "Secret" not in b.get("/api/products/search?q=Secret").get_data(as_text=True)


# ---------------------------------------------------------------- backup

def test_backup_restore_and_excel_export(client):
    signup_and_login(client)
    token = csrf_from(client)
    name = unique("Backup")
    pid = add_product(client, token, name=name, price="10", stock="7")
    make_sale(client, token, [{"product_id": pid, "quantity": 2}], paid=20)

    r = client.get("/backup/download")
    assert r.status_code == 200
    encrypted = r.data
    assert name.encode() not in encrypted, "backup must be encrypted"

    r = client.get("/backup/export-excel")
    assert r.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert "products.csv" in names and "sales.csv" in names

    # Change data, then restore -> original data is back
    query("UPDATE products SET stock_quantity=999 WHERE product_id=%s", (pid,))
    r = client.post("/backup/restore", data={
        "backup_file": (io.BytesIO(encrypted), "backup.json.enc"), "confirm_replace": "yes", "csrf_token": token,
    }, content_type="multipart/form-data")
    assert r.status_code == 302 and "restored=1" in r.headers["Location"]
    assert query("SELECT stock_quantity FROM products WHERE product_id=%s", (pid,))[0][0] == 5
    assert query("SELECT COUNT(*) FROM sale_items si JOIN sales s USING (sale_id) WHERE s.business_id="
                 "(SELECT business_id FROM products WHERE product_id=%s)", (pid,))[0][0] == 1
    # New records still get fresh ids after restore
    assert add_product(client, token, name=unique("AfterRestore")) is not None


def test_backup_of_another_business_is_refused(app):
    a, b = app.test_client(), app.test_client()
    signup_and_login(a)
    signup_and_login(b)
    data = a.get("/backup/download").data
    tb = csrf_from(b)
    r = b.post("/backup/restore", data={"backup_file": (io.BytesIO(data), "x.json.enc"),
                                        "confirm_replace": "yes", "csrf_token": tb},
               content_type="multipart/form-data")
    assert r.status_code == 302 and "restored" not in r.headers["Location"]


# ---------------------------------------------------------------- security

def test_csrf_required(client):
    signup_and_login(client)
    assert client.post("/products/add", data={"product_name": "x"}).status_code == 400
    r = client.post("/api/sales/create", json={"items": [{"product_name": "x", "unit_price": 1, "quantity": 1}]})
    assert r.status_code == 400


def test_password_policy_on_signup(client):
    name = unique("weak")
    r = client.post("/sign-up", data={"full_name": "W", "username": name, "email": name + "@x.com",
                                      "business_name": "B", "password": "short1", "confirm_password": "short1"})
    assert r.status_code == 200 and b"at least 10" in r.data
    assert not query("SELECT 1 FROM users WHERE username=%s", (name,))


def test_login_rate_limit(app):
    c = app.test_client()
    user = signup_and_login(c)
    c2 = app.test_client()
    for _ in range(5):
        assert c2.post("/login", data={"identifier": user, "password": "wrong-password1"}).status_code == 401
    r = c2.post("/login", data={"identifier": user, "password": PASSWORD})
    assert r.status_code == 429, "account must be locked after repeated failures"
    query("DELETE FROM login_attempts")


def test_unknown_user_gets_generic_error(client):
    r = client.post("/login", data={"identifier": "nobody-" + unique("x"), "password": "whatever123"})
    assert r.status_code == 401 and b"Invalid username/email or password" in r.data


def test_staff_management_and_session_revocation(app):
    owner = app.test_client()
    owner_name = signup_and_login(owner)
    token = csrf_from(owner)
    staff_name = unique("cashier")
    r = owner.post("/users/add", data={"username": staff_name, "full_name": "Cashier One", "password": "weak",
                                       "role": "cashier", "csrf_token": token})
    assert not query("SELECT 1 FROM users WHERE username=%s", (staff_name,)), "weak password must be refused"
    owner.post("/users/add", data={"username": staff_name, "full_name": "Cashier One", "password": PASSWORD + "9",
                                   "role": "admin", "csrf_token": token})
    staff_id, role = query("SELECT user_id, role FROM users WHERE username=%s", (staff_name,))[0]
    assert role == "cashier" or role == "staff", "owner cannot create another admin"

    staff = app.test_client()
    assert staff.post("/login", data={"identifier": staff_name, "password": PASSWORD + "9"}).status_code == 302
    assert staff.get("/sales").status_code == 200
    assert staff.get("/users").status_code == 403, "staff cannot manage users"
    assert staff.get("/backup").status_code == 403

    # Deactivating the staff member ends their session immediately
    owner.post(f"/users/toggle/{staff_id}", data={"csrf_token": token})
    r = staff.get("/sales")
    assert r.status_code == 302 and "/login" in r.headers["Location"]

    # Owner edits own profile: must stay admin (old bug demoted owner to staff)
    owner_id = query("SELECT user_id FROM users WHERE username=%s", (owner_name,))[0][0]
    owner.post(f"/users/edit/{owner_id}", data={"username": owner_name, "full_name": "Owner Renamed",
                                                "role": "staff", "csrf_token": token})
    assert query("SELECT role FROM users WHERE user_id=%s", (owner_id,))[0][0] == "admin"
    assert owner.get("/users").status_code == 200

    # Owner cannot delete or deactivate themselves
    owner.post(f"/users/delete/{owner_id}", data={"csrf_token": token})
    assert query("SELECT 1 FROM users WHERE user_id=%s", (owner_id,))


def test_password_change_signs_out_other_sessions(app):
    first = app.test_client()
    name = signup_and_login(first)
    second = app.test_client()
    second.post("/login", data={"identifier": name, "password": PASSWORD})
    assert second.get("/dashboard").status_code == 200
    token = csrf_from(first)
    user_id = query("SELECT user_id FROM users WHERE username=%s", (name,))[0][0]
    first.post(f"/users/edit/{user_id}", data={"username": name, "full_name": "Owner",
                                               "password": "N3wPassword!x", "csrf_token": token})
    assert first.get("/dashboard").status_code == 200, "the editor stays signed in"
    assert second.get("/dashboard").status_code == 302, "other devices are signed out"


def test_super_admin_area(app):
    name = unique("root")
    query("""INSERT INTO users (business_id, username, email, password_hash, full_name, role, status)
             VALUES (NULL, %s, %s, %s, 'Root', 'super_admin', 'active')""",
          (name, name + "@example.com", generate_password_hash(PASSWORD)))
    c = app.test_client()
    assert c.post("/login", data={"identifier": name, "password": PASSWORD}).status_code == 302
    for path in ("/dashboard", "/businesses", "/subscriptions", "/audit-log", "/backup"):
        assert c.get(path).status_code == 200, path
    assert c.get("/sales").status_code == 403, "platform admin cannot open tenant screens"
    bid = query("SELECT business_id FROM businesses ORDER BY business_id LIMIT 1")[0][0]
    assert c.get(f"/businesses/details/{bid}").status_code == 200
    assert c.get(f"/businesses/edit/{bid}").status_code == 200


def test_expired_subscription_blocks_access(client):
    name = signup_and_login(client)
    query("UPDATE subscriptions SET end_date = CURRENT_DATE - 1 WHERE business_id=%s", (business_of(name),))
    assert client.get("/sales").status_code == 402


def test_reset_token_flow(client):
    import hashlib
    from datetime import timedelta

    from smartbiz.core import utc_now
    name = signup_and_login(client)
    uid = query("SELECT user_id FROM users WHERE username=%s", (name,))[0][0]
    token = "test-reset-token-" + name
    query("INSERT INTO password_reset_tokens (user_id, token_hash, expires_at) VALUES (%s,%s,%s)",
          (uid, hashlib.sha256(token.encode()).hexdigest(), utc_now() + timedelta(minutes=30)))
    assert client.get("/reset-password/" + token).status_code == 200
    r = client.post("/reset-password/" + token, data={"password": "Brand9NewPass", "confirm_password": "Brand9NewPass"})
    assert b"updated" in r.data
    assert client.get("/dashboard").status_code == 302, "existing session ends after reset"
    assert b"invalid or has expired" in client.get("/reset-password/" + token).data


def test_unique_username_enforced_by_database():
    name = unique("dupe")
    query("INSERT INTO users (username, password_hash, role) VALUES (%s, 'x', 'staff')", (name,))
    with pytest.raises(psycopg2.errors.UniqueViolation):
        query("INSERT INTO users (username, password_hash, role) VALUES (%s, 'x', 'staff')", (name.upper(),))


def test_purchase_with_typed_product_name(client):
    signup_and_login(client)
    token = csrf_from(client)
    name = unique("Sugar")
    # New product: sale price required
    client.post("/purchases/add", data={"product_name": name, "quantity": "10", "unit_price": "100",
                                        "paid_amount": "1000", "csrf_token": token})
    assert not query("SELECT 1 FROM products WHERE product_name=%s", (name,))
    client.post("/purchases/add", data={"product_name": name, "quantity": "10", "unit_price": "100",
                                        "sale_price": "130", "category": "Grocery",
                                        "paid_amount": "600", "csrf_token": token})
    pid, stock, cost, sale = query("SELECT product_id, stock_quantity, purchase_price, sale_price "
                                   "FROM products WHERE product_name=%s", (name,))[0]
    assert (stock, float(cost), float(sale)) == (10, 100.0, 130.0)
    assert query("SELECT due_amount FROM purchases p JOIN purchase_items i USING (purchase_id) "
                 "WHERE i.product_id=%s", (pid,))[0][0] == 400
    # Same name typed again (different case) -> same product, stock increases, no duplicate
    client.post("/purchases/add", data={"product_name": name.upper(), "quantity": "5", "unit_price": "110",
                                        "paid_amount": "550", "csrf_token": token})
    assert query("SELECT COUNT(*) FROM products WHERE LOWER(product_name)=LOWER(%s)", (name,))[0][0] == 1
    stock, cost, sale = query("SELECT stock_quantity, purchase_price, sale_price FROM products WHERE product_id=%s", (pid,))[0]
    assert (stock, float(cost), float(sale)) == (15, 110.0, 130.0)
    assert name in client.get("/purchases").get_data(as_text=True)


def test_edit_invoice_add_items_and_payment(client):
    signup_and_login(client)
    token = csrf_from(client)
    a = add_product(client, token, name=unique("Oil"), price="500", stock="10")
    b = add_product(client, token, name=unique("Soap"), price="100", stock="10")
    r = make_sale(client, token, [{"product_id": a, "quantity": 2}], paid=600,
                  customer={"customer_name": "Bilal", "customer_phone": "03111111111"})
    sale_id = r.get_json()["sale_id"]
    line_id = query("SELECT sale_item_id FROM sale_items WHERE sale_id=%s", (sale_id,))[0][0]
    assert client.get(f"/sales/edit/{sale_id}").status_code == 200
    # Same customer is offered the recent invoice
    rec = client.get("/api/sales/recent?phone=03111111111").get_json()
    assert rec["invoices"][0]["id"] == sale_id and rec["can_edit"]

    # Price change after the sale must not reprice the original line
    query("UPDATE products SET sale_price=999 WHERE product_id=%s", (a,))
    r = client.post(f"/api/sales/{sale_id}/update", headers={"X-CSRF-Token": token}, json={
        "items": [{"product_id": a, "quantity": 3, "line_id": line_id}, {"product_id": b, "quantity": 2}],
        "customer_name": "Bilal", "customer_phone": "03111111111", "paid_amount": 500, "payment_method": "cash"})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["grand_total"] == 1700 and r.get_json()["due_amount"] == 600
    total, paid, due = query("SELECT total_amount, paid_amount, due_amount FROM sales WHERE sale_id=%s", (sale_id,))[0]
    assert (float(total), float(paid), float(due)) == (1700.0, 1100.0, 600.0)
    assert query("SELECT stock_quantity FROM products WHERE product_id=%s", (a,))[0][0] == 7
    assert query("SELECT stock_quantity FROM products WHERE product_id=%s", (b,))[0][0] == 8
    assert query("SELECT COALESCE(SUM(amount),0) FROM payment_history WHERE sale_id=%s", (sale_id,))[0][0] == 1100

    # Total below what was already paid is refused, nothing changes
    r = client.post(f"/api/sales/{sale_id}/update", headers={"X-CSRF-Token": token}, json={
        "items": [{"product_id": b, "quantity": 1}], "customer_name": "Bilal",
        "customer_phone": "03111111111", "paid_amount": 0})
    assert r.status_code == 400
    assert query("SELECT stock_quantity FROM products WHERE product_id=%s", (a,))[0][0] == 7

    # Over-stock is refused
    r = client.post(f"/api/sales/{sale_id}/update", headers={"X-CSRF-Token": token}, json={
        "items": [{"product_id": a, "quantity": 11, "line_id": line_id}], "customer_name": "Bilal",
        "customer_phone": "03111111111", "paid_amount": 0})
    assert r.status_code == 400 and "stock" in r.get_json()["message"].lower()


def test_cashier_cannot_edit_and_refunded_invoice_is_locked(app):
    owner = app.test_client()
    signup_and_login(owner)
    token = csrf_from(owner)
    pid = add_product(owner, token, name=unique("Tea"), price="50", stock="10")
    sale_id = make_sale(owner, token, [{"product_id": pid, "quantity": 2}], paid=100).get_json()["sale_id"]
    cashier_name = unique("cash")
    owner.post("/users/add", data={"username": cashier_name, "full_name": "C", "password": PASSWORD + "7",
                                   "role": "cashier", "csrf_token": token})
    cashier = app.test_client()
    cashier.post("/login", data={"identifier": cashier_name, "password": PASSWORD + "7"})
    assert cashier.get(f"/sales/edit/{sale_id}").status_code == 302
    ct = csrf_from(cashier)
    r = cashier.post(f"/api/sales/{sale_id}/update", headers={"X-CSRF-Token": ct},
                     json={"items": [{"product_id": pid, "quantity": 5}], "paid_amount": 0})
    assert r.status_code == 403
    item_id = query("SELECT sale_item_id FROM sale_items WHERE sale_id=%s", (sale_id,))[0][0]
    owner.post("/refund/create", data={"sale_id": sale_id, f"return_qty_{item_id}": "1", "csrf_token": token})
    r = owner.post(f"/api/sales/{sale_id}/update", headers={"X-CSRF-Token": token},
                   json={"items": [{"product_id": pid, "quantity": 3}], "paid_amount": 0})
    assert r.status_code == 409
