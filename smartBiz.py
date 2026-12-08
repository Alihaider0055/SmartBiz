from flask import Flask, request, redirect, session, render_template, render_template_string, url_for, send_file, flash
from db import get_connection
from werkzeug.security import generate_password_hash, check_password_hash
import os
import uuid
import hashlib
import platform
import urllib.request
import json
import secrets
import smtplib
import io
import subprocess
import tempfile
from pathlib import Path
from email.message import EmailMessage
from datetime import datetime, timedelta


# =========================================================
# ACCOUNT-BASED LICENSING
# =========================================================
# Licenses are attached to a business account, never to a machine ID.
# Subscription state is authoritative in PostgreSQL. No localhost license
# server or per-device license file is required.


def generate_business_license():
    """Create a readable, high-entropy license identifier."""
    return "SB-" + "-".join(secrets.token_hex(2).upper() for _ in range(3))


# =========================================================
# FLASK APP
# =========================================================

app = Flask(__name__)
app.secret_key = os.getenv("SMARTBIZ_SECRET_KEY", "dev-only-change-this-secret-before-deployment")
if os.getenv("SMARTBIZ_ENV", "development").lower() == "production":
    if not os.getenv("SMARTBIZ_SECRET_KEY") or app.secret_key == "dev-only-change-this-secret-before-deployment":
        raise RuntimeError("Set a strong SMARTBIZ_SECRET_KEY before production startup.")
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("SMARTBIZ_HTTPS", "0") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    MAX_CONTENT_LENGTH=int(os.getenv("SMARTBIZ_MAX_UPLOAD_MB", "200")) * 1024 * 1024,
)

# Public endpoints that do not require an authenticated business session.
PUBLIC_ENDPOINTS = {"home", "login", "sign_up", "forgot_password", "reset_password", "static"}
SUPER_ADMIN_ENDPOINTS = {
    # Platform administration only. Staff/user administration belongs to each
    # Business Owner account and is deliberately not exposed to Super Admin.
    "businesses", "add_business", "business_details", "edit_business",
    "toggle_business", "delete_business", "subscriptions", "toggle_subscription",
    "backup", "backup_download", "backup_restore", "audit_log",
}
BUSINESS_ADMIN_ENDPOINTS = {"users", "add_user", "user_details", "edit_user", "toggle_user", "delete_user", "backup", "backup_download", "backup_restore", "audit_log", "settings", "payroll", "payroll_save", "payroll_transaction"}


def _subscription_is_active(cur, business_id):
    cur.execute("""
        SELECT status, end_date FROM subscriptions WHERE business_id = %s
    """, (business_id,))
    row = cur.fetchone()
    if not row:
        return False
    status, end_date = row
    if status != "active":
        return False
    return end_date is None or end_date >= datetime.now().date()


def _business_license_exists(cur, business_id):
    cur.execute("SELECT status FROM business_licenses WHERE business_id=%s", (business_id,))
    row = cur.fetchone()
    return bool(row and row[0] == "active")



# =========================================================
# DATABASE
# =========================================================

# Database connection is centralized in db.py so all modules use the same
# environment-based PostgreSQL configuration.



def login_required():
    return "user_id" in session


def super_admin_required():
    return login_required() and session.get("role") == "super_admin"


def _csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


@app.before_request
def validate_csrf_token():
    # Public authentication forms are excluded. All authenticated POST actions
    # must carry the session token, including JSON/fetch API calls.
    if request.method != "POST" or request.endpoint in {"login", "sign_up", "forgot_password", "reset_password"}:
        return None
    if not login_required():
        return None
    supplied = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    expected = session.get("_csrf_token")
    if not expected or not supplied or not secrets.compare_digest(str(expected), str(supplied)):
        return "Invalid or missing security token. Refresh the page and try again.", 400
    return None


@app.after_request
def inject_csrf_protection(response):
    # Add tokens to the existing templates without redesigning their forms.
    if response.mimetype == "text/html" and login_required():
        token = _csrf_token()
        html = response.get_data(as_text=True)
        injection = (
            '<meta name="csrf-token" content="' + token + '">' 
            '<script>(function(){var t=document.querySelector("meta[name=csrf-token]").content;'
            'document.addEventListener("submit",function(e){var f=e.target;if(f&&f.tagName==="FORM"&&'
            'String(f.method).toLowerCase()==="post"&&!f.querySelector("input[name=csrf_token]")){'
            'var i=document.createElement("input");i.type="hidden";i.name="csrf_token";i.value=t;f.appendChild(i);}},true);'
            'var old=window.fetch;if(old){window.fetch=function(input,init){init=init||{};var h=new Headers(init.headers||{});'
            'h.set("X-CSRF-Token",t);init.headers=h;return old(input,init);};}'
            'document.addEventListener("keydown",function(e){if(e.key!=="Enter"||e.defaultPrevented)return;'
            'var el=e.target;if(!el||!el.form||!el.matches("input,select")||el.readOnly||el.disabled)return;'
            'if(["submit","button","checkbox","radio","file"].includes((el.type||"").toLowerCase()))return;'
            'var f=el.form;var a=Array.from(f.querySelectorAll("input:not([type=hidden]):not([disabled]),select:not([disabled]),button:not([disabled])"))'
            '.filter(function(x){return x.offsetParent!==null&&x.type!=="hidden";});var i=a.indexOf(el);e.preventDefault();'
            'if(i>=0&&i<a.length-1){a[i+1].focus();if(a[i+1].select&&a[i+1].tagName==="INPUT")a[i+1].select();}'
            'else if(f.requestSubmit)f.requestSubmit();else f.submit();},true);})();</script>'
        )
        if "</head>" in html:
            html = html.replace("</head>", injection + "</head>", 1)
            response.set_data(html)
    return response


from customers import customers_bp
app.register_blueprint(customers_bp)


def current_business_id(cur=None):
    """Return only the business bound to the authenticated account."""
    return session.get("business_id")


# =========================================================
# AUDIT LOG HELPER
# =========================================================

def log_action(action, target_type=None, target_id=None,
               details=None, conn=None):
    try:
        own_conn = False
        if conn is None:
            conn = get_connection()
            own_conn = True

        cur = conn.cursor()
        cur.execute("""
            INSERT INTO audit_log
            (user_id, username, action, target_type, target_id,
             details, ip_address)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (
            session.get("user_id"),
            session.get("username"),
            action,
            target_type,
            target_id,
            details,
            request.remote_addr if request else None
        ))
        conn.commit()
        cur.close()

        if own_conn:
            conn.close()
    except Exception as e:
        print("AUDIT LOG ERROR:", e)


# =========================================================
# HOME / LOGIN / LOGOUT
# =========================================================

@app.route("/")
def home():
    if "user_id" in session:
        return redirect("/dashboard")
    return redirect("/login")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        password = request.form.get("password", "")

        if not identifier or not password:
            return render_template("login.html", error="Please enter your username or email and password.")

        conn = get_connection()
        cur = conn.cursor()
        cur.execute("""
            SELECT user_id, business_id, username, password_hash,
                   full_name, role, status
            FROM users
            WHERE LOWER(username) = LOWER(%s)
               OR LOWER(email) = LOWER(%s)
            LIMIT 1
        """, (identifier, identifier))
        user = cur.fetchone()
        cur.close()
        conn.close()

        if user is None:
            return render_template("login.html", error="Invalid username/email or password.")

        user_id, business_id, db_username, password_hash, full_name, role, status = user

        if status != "active":
            return render_template("login.html", error="Your account is inactive. Please contact the administrator.")

        if not check_password_hash(password_hash, password):
            return render_template("login.html", error="Invalid username/email or password.")

        session.clear()
        session.permanent = True
        session["user_id"] = user_id
        session["business_id"] = business_id
        session["username"] = db_username
        session["full_name"] = full_name
        session["role"] = role

        try:
            log_action("login", "user", user_id, "User logged in: " + db_username)
        except Exception:
            pass

        return redirect("/dashboard")

    return render_template("login.html")


@app.route("/sign-up", methods=["GET", "POST"])
def sign_up():
    """Register a separate tenant business and its first owner account."""
    error = None

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        business_name = request.form.get("business_name", "").strip()
        business_type = request.form.get("business_type", "").strip()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not all([full_name, username, email, business_name, password, confirm_password]):
            error = "Please complete all required fields."
        elif len(password) < 8:
            error = "Password must contain at least 8 characters."
        elif password != confirm_password:
            error = "The passwords do not match."
        elif "@" not in email or "." not in email.rsplit("@", 1)[-1]:
            error = "Please enter a valid email address."
        else:
            conn = get_connection()
            cur = conn.cursor()
            try:
                cur.execute("""
                    SELECT 1 FROM users
                    WHERE LOWER(username) = LOWER(%s)
                       OR LOWER(email) = LOWER(%s)
                    LIMIT 1
                """, (username, email))
                if cur.fetchone():
                    error = "This username or email is already registered."
                else:
                    # One new customer registration creates exactly one business
                    # and one owner/admin account. Staff accounts are added later
                    # from inside that business by its owner.
                    cur.execute("""
                        INSERT INTO businesses
                        (business_name, owner_name, business_type, phone, email, status)
                        VALUES (%s, %s, %s, %s, %s, 'active')
                        RETURNING business_id
                    """, (business_name, full_name, business_type, phone, email))
                    business_id = cur.fetchone()[0]

                    cur.execute("""
                        INSERT INTO users
                        (business_id, username, email, password_hash,
                         full_name, role, status)
                        VALUES (%s, %s, %s, %s, %s, 'admin', 'active')
                        RETURNING user_id
                    """, (business_id, username, email,
                          generate_password_hash(password), full_name))
                    owner_user_id = cur.fetchone()[0]

                    # Ownership link prevents one owner account from owning
                    # multiple businesses. It does not restrict staff accounts.
                    cur.execute("""
                        UPDATE businesses
                        SET owner_user_id = %s
                        WHERE business_id = %s
                    """, (owner_user_id, business_id))

                    # Every new tenant receives a 14-day trial and an account-bound
                    # license record. A paid plan is activated by Super Admin after
                    # payment verification; no fake payment gateway is assumed.
                    license_key = generate_business_license()
                    cur.execute("""
                        INSERT INTO subscriptions
                            (business_id, plan, start_date, end_date, status)
                        VALUES (%s, 'trial', CURRENT_DATE, CURRENT_DATE + 14, 'active')
                        ON CONFLICT (business_id) DO NOTHING
                    """, (business_id,))
                    cur.execute("""
                        INSERT INTO business_licenses
                            (business_id, license_number, license_key_hash, license_key_hint, status)
                        VALUES (%s, %s, %s, %s, 'active')
                        ON CONFLICT (business_id) DO NOTHING
                    """, (business_id, license_key, hashlib.sha256(license_key.encode()).hexdigest(), license_key[-4:]))

                    conn.commit()
                    cur.close()
                    conn.close()
                    return redirect(url_for("login", registered="1"))
            except Exception as exc:
                conn.rollback()
                print("SIGN UP ERROR:", exc)
                error = "We could not create your account. Please try again."
            finally:
                try:
                    cur.close()
                    conn.close()
                except Exception:
                    pass

    return render_template("sign_up.html", error=error)


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    message = None
    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        if not email:
            error = "Please enter your registered email address."
        else:
            conn = get_connection()
            cur = conn.cursor()
            cur.execute("SELECT user_id FROM users WHERE LOWER(email) = %s AND status = 'active' LIMIT 1", (email,))
            user = cur.fetchone()
            if user:
                token = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(token.encode()).hexdigest()
                cur.execute("""
                    INSERT INTO password_reset_tokens (user_id, token_hash, expires_at)
                    VALUES (%s, %s, %s)
                """, (user[0], token_hash, datetime.utcnow() + timedelta(minutes=30)))
                conn.commit()
                reset_url = request.host_url.rstrip('/') + '/reset-password/' + token
                try:
                    send_password_reset_email(email, reset_url)
                except Exception as exc:
                    print("PASSWORD RESET EMAIL ERROR:", exc)
                    error = "Email could not be sent. Please check the mail settings or contact your administrator."
            cur.close()
            conn.close()
            if not error:
                message = "If this email is registered, a password reset link has been sent. Please check your inbox."
    return render_template("forgot_password.html", message=message, error=error)


def send_password_reset_email(recipient, reset_url):
    smtp_host = os.environ.get("SMARTBIZ_SMTP_HOST")
    smtp_port = int(os.environ.get("SMARTBIZ_SMTP_PORT", "587"))
    smtp_user = os.environ.get("SMARTBIZ_SMTP_USER")
    smtp_password = os.environ.get("SMARTBIZ_SMTP_PASSWORD")
    sender = os.environ.get("SMARTBIZ_EMAIL_FROM", smtp_user or "")
    if not all([smtp_host, smtp_user, smtp_password, sender]):
        raise RuntimeError("Set SMARTBIZ_SMTP_HOST, SMARTBIZ_SMTP_PORT, SMARTBIZ_SMTP_USER, SMARTBIZ_SMTP_PASSWORD and SMARTBIZ_EMAIL_FROM.")

    msg = EmailMessage()
    msg["Subject"] = "Reset your SmartBiz password"
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(f"We received a request to reset your SmartBiz password.\n\nOpen this link within 30 minutes: {reset_url}\n\nIf you did not request this, you can ignore this email.")
    with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
        server.starttls()
        server.login(smtp_user, smtp_password)
        server.send_message(msg)


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT reset_id, user_id FROM password_reset_tokens
        WHERE token_hash = %s AND used_at IS NULL AND expires_at > NOW()
        ORDER BY reset_id DESC LIMIT 1
    """, (token_hash,))
    reset_row = cur.fetchone()

    if not reset_row:
        cur.close()
        conn.close()
        return render_template("reset_password.html", error="This reset link is invalid or has expired.", invalid=True)

    error = None
    if request.method == "POST":
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        if len(password) < 8:
            error = "Password must contain at least 8 characters."
        elif password != confirm_password:
            error = "The passwords do not match."
        else:
            cur.execute("UPDATE users SET password_hash = %s WHERE user_id = %s", (generate_password_hash(password), reset_row[1]))
            cur.execute("UPDATE password_reset_tokens SET used_at = NOW() WHERE user_id = %s AND used_at IS NULL", (reset_row[1],))
            conn.commit()
            cur.close()
            conn.close()
            return render_template("reset_password.html", success="Your password has been updated. You can now sign in.")

    cur.close()
    conn.close()
    return render_template("reset_password.html", error=error)


@app.route("/logout")
def logout():
    try:
        log_action("logout", "user", session.get("user_id"),
                   "User logged out")
    except Exception:
        pass
    session.clear()
    return redirect("/login")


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


# =========================================================
# BUSINESSES
# =========================================================

@app.route("/businesses")
def businesses():
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    search = request.args.get("search", "").strip()
    conn = get_connection()
    cur = conn.cursor()
    business_id = current_business_id(cur)

    if search:
        cur.execute("""
            SELECT business_id, business_name, owner_name, business_type,
                   phone, email, status
            FROM businesses
            WHERE business_name ILIKE %s OR owner_name ILIKE %s
               OR business_type ILIKE %s
            ORDER BY business_id DESC
        """, (f"%{search}%", f"%{search}%", f"%{search}%"))
    else:
        cur.execute("""
            SELECT business_id, business_name, owner_name, business_type,
                   phone, email, status
            FROM businesses ORDER BY business_id DESC
        """)

    businesses_data = cur.fetchall()
    cur.close()
    conn.close()

    return render_template("business.html",
                           businesses=businesses_data,
                           search=search,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/businesses/add", methods=["POST"])
def add_business():
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    business_name = request.form.get("business_name", "").strip()
    owner_name = request.form.get("owner_name", "").strip()
    business_type = request.form.get("business_type", "").strip()
    phone = request.form.get("phone", "").strip()
    email = request.form.get("email", "").strip()

    if not business_name or not owner_name:
        return redirect("/businesses")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO businesses
        (business_name, owner_name, business_type, phone, email, status)
        VALUES (%s, %s, %s, %s, %s, 'active')
        RETURNING business_id
    """, (business_name, owner_name, business_type, phone, email))
    business_id = cur.fetchone()[0]
    license_number = generate_business_license()
    cur.execute("""
        INSERT INTO subscriptions (business_id, plan, start_date, end_date, status)
        VALUES (%s, 'trial', CURRENT_DATE, CURRENT_DATE + 14, 'active')
        ON CONFLICT (business_id) DO NOTHING
    """, (business_id,))
    cur.execute("""
        INSERT INTO business_licenses (business_id, license_number, license_key_hash, license_key_hint, status)
        VALUES (%s, %s, %s, %s, 'active')
        ON CONFLICT (business_id) DO NOTHING
    """, (business_id, license_number, hashlib.sha256(license_number.encode()).hexdigest(), license_number[-4:]))
    conn.commit()
    cur.close()
    conn.close()
    return redirect("/businesses")


@app.route("/businesses/details/<int:business_id>")
def business_details(business_id):
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT business_id, business_name, owner_name, business_type,
               phone, email, status
        FROM businesses WHERE business_id = %s
    """, (business_id,))
    business = cur.fetchone()
    cur.close()
    conn.close()

    if business is None:
        return redirect("/businesses")

    return render_template("business_details.html",
                           business=business,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/businesses/edit/<int:business_id>", methods=["GET", "POST"])
def edit_business(business_id):
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()

    if request.method == "POST":
        business_name = request.form.get("business_name", "").strip()
        owner_name = request.form.get("owner_name", "").strip()
        business_type = request.form.get("business_type", "").strip()
        phone = request.form.get("phone", "").strip()
        email = request.form.get("email", "").strip()

        cur.execute("""
            UPDATE businesses
            SET business_name=%s, owner_name=%s, business_type=%s,
                phone=%s, email=%s
            WHERE business_id=%s
        """, (business_name, owner_name, business_type, phone, email, business_id))
        conn.commit()
        cur.close()
        conn.close()
        return redirect("/businesses")

    cur.execute("""
        SELECT business_id, business_name, owner_name, business_type,
               phone, email, status
        FROM businesses WHERE business_id = %s
    """, (business_id,))
    business = cur.fetchone()
    cur.close()
    conn.close()

    if business is None:
        return redirect("/businesses")

    return render_template("edit_business.html",
                           business=business,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/businesses/toggle/<int:business_id>", methods=["POST"])
def toggle_business(business_id):
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        UPDATE businesses
        SET status = CASE WHEN status='active' THEN 'inactive' ELSE 'active' END
        WHERE business_id = %s RETURNING status
    """, (business_id,))
    changed = cur.fetchone()
    if changed:
        cur.execute("UPDATE business_licenses SET status=%s, updated_at=CURRENT_TIMESTAMP WHERE business_id=%s",
                    ("active" if changed[0] == "active" else "inactive", business_id))
    conn.commit()
    cur.close()
    conn.close()
    return redirect("/businesses")


@app.route("/businesses/delete/<int:business_id>", methods=["POST"])
def delete_business(business_id):
    if not login_required():
        return redirect("/login")
    if not super_admin_required():
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM businesses WHERE business_id = %s", (business_id,))
        conn.commit()
    except Exception:
        conn.rollback()
    cur.close()
    conn.close()
    return redirect("/businesses")


# =========================================================
# USERS
# =========================================================


@app.route("/users")
def users():
    if not login_required():
        return redirect("/login")

    search = request.args.get("search", "").strip()
    conn = get_connection()
    cur = conn.cursor()

    if session.get("role") == "super_admin":
        scope_sql, scope_params = "", []
    else:
        scope_sql, scope_params = " AND u.business_id=%s", [
            session.get("business_id")
        ]

    if search:
        cur.execute("""
            SELECT u.user_id, u.business_id, b.business_name, u.username,
                   u.full_name, u.role, u.status, u.created_at
            FROM users u
            LEFT JOIN businesses b ON u.business_id = b.business_id
            WHERE (u.username ILIKE %s OR u.full_name ILIKE %s
               OR u.role ILIKE %s OR b.business_name ILIKE %s)
        """ + scope_sql + " ORDER BY u.user_id DESC",
            [f"%{search}%", f"%{search}%", f"%{search}%", f"%{search}%"] + scope_params
        )
    else:
        cur.execute("""
            SELECT u.user_id, u.business_id, b.business_name, u.username,
                   u.full_name, u.role, u.status, u.created_at
            FROM users u
            LEFT JOIN businesses b ON u.business_id = b.business_id
            WHERE 1=1
        """ + scope_sql + " ORDER BY u.user_id DESC", scope_params)

    users_data = cur.fetchall()

    if session.get("role") == "super_admin":
        cur.execute("""
            SELECT business_id, business_name, status
            FROM businesses ORDER BY business_name
        """)
    else:
        cur.execute("""
            SELECT business_id, business_name, status
            FROM businesses WHERE business_id=%s
        """, (session.get("business_id"),))

    businesses_data = cur.fetchall()

    admin_count = 0
    manager_count = 0
    staff_count = 0

    for role_name in ("admin", "manager", "staff"):
        cur.execute(
            "SELECT COUNT(*) FROM users u WHERE u.role=%s" + scope_sql,
            [role_name] + scope_params
        )
        count = cur.fetchone()[0]

        if role_name == "admin":
            admin_count = count
        elif role_name == "manager":
            manager_count = count
        else:
            staff_count = count

    cur.close()
    conn.close()

    return render_template(
        "users.html",
        users=users_data,
        businesses=businesses_data,
        search=search,
        admin_count=admin_count,
        manager_count=manager_count,
        staff_count=staff_count,
        full_name=session.get("full_name"),
        role=session.get("role")
    )




@app.route("/users/add", methods=["POST"])
def add_user():
    if not login_required():
        return redirect("/users")

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    full_name = request.form.get("full_name", "").strip()
    phone = request.form.get("phone", "").strip() or None
    address = request.form.get("address", "").strip() or None
    designation = request.form.get("designation", "").strip() or None
    joining_date = request.form.get("joining_date") or None
    role = request.form.get("role", "staff").strip()
    business_id = request.form.get("business_id") if session.get("role") == "super_admin" else session.get("business_id")

    if session.get("role") != "super_admin" and role not in ["manager", "staff", "cashier"]:
        role = "staff"
    if role not in ["admin", "manager", "staff", "cashier"]:
        role = "staff"

    if not username or not password or not full_name or not business_id:
        return redirect("/users")

    password_hash = generate_password_hash(password)

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO users
            (business_id, username, password_hash, full_name, role, status,
             phone, address, designation, joining_date)
            VALUES (%s, %s, %s, %s, %s, 'active', %s, %s, %s, %s)
        """, (business_id, username, password_hash, full_name, role,
              phone, address, designation, joining_date))
        conn.commit()
    except Exception:
        conn.rollback()
    cur.close()
    conn.close()
    return redirect("/users")


@app.route("/users/details/<int:user_id>")
def user_details(user_id):
    if not login_required():
        return redirect("/users")

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT u.user_id, u.business_id, b.business_name, u.username,
               u.full_name, u.role, u.status, u.created_at,
               u.phone, u.address, u.designation, u.joining_date
        FROM users u LEFT JOIN businesses b ON u.business_id = b.business_id
        WHERE u.user_id = %s
    """, (user_id,))
    user = cur.fetchone()
    cur.close()
    conn.close()

    if user is None or (session.get("role") != "super_admin" and user[1] != session.get("business_id")):
        return redirect("/users")

    return render_template("user_details.html",
                           user=user,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/users/edit/<int:user_id>", methods=["GET", "POST"])
def edit_user(user_id):
    if not login_required():
        return redirect("/users")

    conn = get_connection()
    cur = conn.cursor()

    if session.get("role") == "super_admin":
        cur.execute("""SELECT user_id, business_id, username, full_name, role, status,
                              phone, address, designation, joining_date
                       FROM users WHERE user_id=%s""", (user_id,))
    else:
        cur.execute("""SELECT user_id, business_id, username, full_name, role, status,
                              phone, address, designation, joining_date
                       FROM users WHERE user_id=%s AND business_id=%s""", (user_id, session.get("business_id")))
    user = cur.fetchone()

    if user is None:
        cur.close()
        conn.close()
        return redirect("/users")

    if user[4] == "super_admin":
        cur.close()
        conn.close()
        return redirect("/users")

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        full_name = request.form.get("full_name", "").strip()
        phone = request.form.get("phone", "").strip() or None
        address = request.form.get("address", "").strip() or None
        designation = request.form.get("designation", "").strip() or None
        joining_date = request.form.get("joining_date") or None
        role = request.form.get("role", "staff").strip()
        business_id = request.form.get("business_id") if session.get("role") == "super_admin" else session.get("business_id")
        if session.get("role") != "super_admin" and role not in ["manager", "staff", "cashier"]:
            role = "staff"
        password = request.form.get("password", "")

        if role not in ["admin", "manager", "staff", "cashier"]:
            role = "staff"

        if password:
            password_hash = generate_password_hash(password)
            cur.execute("""
                UPDATE users
                SET business_id=%s, username=%s, full_name=%s,
                    role=%s, password_hash=%s, phone=%s, address=%s,
                    designation=%s, joining_date=%s
                WHERE user_id=%s
            """, (business_id, username, full_name, role, password_hash,
                  phone, address, designation, joining_date, user_id))
        else:
            cur.execute("""
                UPDATE users
                SET business_id=%s, username=%s, full_name=%s, role=%s,
                    phone=%s, address=%s, designation=%s, joining_date=%s
                WHERE user_id=%s
            """, (business_id, username, full_name, role, phone, address,
                  designation, joining_date, user_id))

        conn.commit()
        cur.close()
        conn.close()
        return redirect("/users")

    cur.execute("SELECT business_id, business_name, status FROM businesses ORDER BY business_name")
    businesses_data = cur.fetchall()
    cur.close()
    conn.close()

    return render_template("edit_user.html",
                           user=user,
                           businesses=businesses_data,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/users/toggle/<int:user_id>", methods=["POST"])
def toggle_user(user_id):
    if not login_required():
        return redirect("/users")

    if user_id == session.get("user_id"):
        return redirect("/users")

    conn = get_connection()
    cur = conn.cursor()
    if session.get("role") == "super_admin":
        cur.execute("SELECT role FROM users WHERE user_id=%s", (user_id,))
    else:
        cur.execute("SELECT role FROM users WHERE user_id=%s AND business_id=%s", (user_id, session.get("business_id")))
    user = cur.fetchone()

    if user and user[0] == "super_admin":
        cur.close()
        conn.close()
        return redirect("/users")

    cur.execute("""
        UPDATE users
        SET status = CASE WHEN status='active' THEN 'inactive' ELSE 'active' END
        WHERE user_id = %s AND (%s = 'super_admin' OR business_id = %s)
    """, (user_id, session.get("role"), session.get("business_id")))
    conn.commit()
    cur.close()
    conn.close()
    return redirect("/users")


@app.route("/users/delete/<int:user_id>", methods=["POST"])
def delete_user(user_id):
    if not login_required():
        return redirect("/users")

    if user_id == session.get("user_id"):
        return redirect("/users")

    conn = get_connection()
    cur = conn.cursor()
    if session.get("role") == "super_admin":
        cur.execute("SELECT role FROM users WHERE user_id=%s", (user_id,))
    else:
        cur.execute("SELECT role FROM users WHERE user_id=%s AND business_id=%s", (user_id, session.get("business_id")))
    user = cur.fetchone()

    if user and user[0] == "super_admin":
        cur.close()
        conn.close()
        return redirect("/users")

    try:
        if session.get("role") == "super_admin":
            cur.execute("DELETE FROM users WHERE user_id=%s", (user_id,))
        else:
            cur.execute("DELETE FROM users WHERE user_id=%s AND business_id=%s", (user_id, session.get("business_id")))
        conn.commit()
    except Exception:
        conn.rollback()
    cur.close()
    conn.close()
    return redirect("/users")


# =========================================================
# STAFF PAYROLL
# =========================================================

@app.route("/payroll")
def payroll():
    if not login_required():
        return redirect("/login")
    business_id = current_business_id()
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT u.user_id, u.full_name, u.username, u.role, u.phone,
                   COALESCE(p.monthly_salary, 0), p.effective_from, p.status
            FROM users u
            LEFT JOIN staff_payroll p ON p.user_id=u.user_id AND p.business_id=u.business_id
            WHERE u.business_id=%s AND u.role IN ('manager','staff','cashier')
            ORDER BY u.full_name
        """, (business_id,))
        staff_rows = cur.fetchall()
        cur.execute("""
            SELECT t.transaction_id, u.full_name, t.transaction_type, t.amount,
                   t.period_month, t.payment_date, t.payment_method, t.notes
            FROM staff_payroll_transactions t
            JOIN users u ON u.user_id=t.user_id AND u.business_id=t.business_id
            WHERE t.business_id=%s ORDER BY t.transaction_id DESC LIMIT 100
        """, (business_id,))
        transactions = cur.fetchall()
        cur.execute("""
            SELECT COALESCE(SUM(CASE WHEN transaction_type='salary' THEN amount ELSE 0 END),0),
                   COALESCE(SUM(CASE WHEN transaction_type='advance' THEN amount ELSE 0 END),0)
            FROM staff_payroll_transactions WHERE business_id=%s
              AND date_trunc('month', payment_date::timestamp)=date_trunc('month', CURRENT_DATE)
        """, (business_id,))
        salary_total, advance_total = cur.fetchone()
    finally:
        cur.close(); conn.close()
    return render_template("payroll.html", staff=staff_rows, transactions=transactions,
                           salary_total=salary_total, advance_total=advance_total,
                           full_name=session.get("full_name"), role=session.get("role"))


@app.route("/payroll/save", methods=["POST"])
def payroll_save():
    if not login_required():
        return redirect("/login")
    business_id = current_business_id()
    try:
        user_id = int(request.form.get("user_id"))
        salary = float(request.form.get("monthly_salary") or 0)
        if salary < 0: raise ValueError
    except (TypeError, ValueError):
        return redirect("/payroll")
    conn = get_connection(); cur = conn.cursor()
    try:
        cur.execute("SELECT 1 FROM users WHERE user_id=%s AND business_id=%s AND role IN ('manager','staff','cashier')", (user_id, business_id))
        if not cur.fetchone():
            conn.rollback(); return redirect("/payroll")
        cur.execute("""
            INSERT INTO staff_payroll (business_id,user_id,monthly_salary,effective_from,status)
            VALUES (%s,%s,%s,COALESCE(%s::date,CURRENT_DATE),'active')
            ON CONFLICT (business_id,user_id) DO UPDATE
            SET monthly_salary=EXCLUDED.monthly_salary,effective_from=EXCLUDED.effective_from,status='active'
        """, (business_id,user_id,salary,request.form.get("effective_from") or None))
        conn.commit()
    except Exception as exc:
        conn.rollback(); print("PAYROLL SAVE ERROR:", exc)
    finally:
        cur.close(); conn.close()
    return redirect("/payroll")


@app.route("/payroll/transaction", methods=["POST"])
def payroll_transaction():
    if not login_required():
        return redirect("/login")
    business_id = current_business_id()
    try:
        user_id = int(request.form.get("user_id"))
        amount = float(request.form.get("amount") or 0)
        transaction_type = request.form.get("transaction_type", "").strip().lower()
        if amount <= 0 or transaction_type not in ("salary", "advance", "deduction"):
            raise ValueError
    except (TypeError, ValueError):
        return redirect("/payroll")
    conn = get_connection(); cur = conn.cursor()
    try:
        cur.execute("SELECT full_name FROM users WHERE user_id=%s AND business_id=%s AND role IN ('manager','staff','cashier')", (user_id,business_id))
        staff_row = cur.fetchone()
        if not staff_row:
            conn.rollback(); return redirect("/payroll")
        period = request.form.get("period_month") or None
        method = request.form.get("payment_method", "cash").strip().lower()
        notes = request.form.get("notes", "").strip()
        cur.execute("""
            INSERT INTO staff_payroll_transactions
                (business_id,user_id,transaction_type,amount,period_month,payment_method,notes)
            VALUES (%s,%s,%s,%s,%s::date,%s,%s)
        """, (business_id,user_id,transaction_type,amount,period,method,notes))
        if transaction_type in ("salary", "advance"):
            category = "Staff Salary" if transaction_type == "salary" else "Staff Advance"
            cur.execute("""
                INSERT INTO expenses (business_id,category,description,amount,expense_date)
                VALUES (%s,%s,%s,%s,CURRENT_DATE)
            """, (business_id,category,staff_row[0] + (" - " + notes if notes else ""),amount))
        conn.commit()
    except Exception as exc:
        conn.rollback(); print("PAYROLL TRANSACTION ERROR:", exc)
    finally:
        cur.close(); conn.close()
    return redirect("/payroll")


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


@app.route("/products/add", methods=["POST"])
def add_product():
    if not login_required():
        return redirect("/products")

    product_name = request.form.get("product_name", "").strip()
    sku = request.form.get("sku", "").strip() or None
    category = request.form.get("category", "").strip()
    barcode = request.form.get("barcode", "").strip() or None
    purchase_price = request.form.get("purchase_price", 0)
    sale_price = request.form.get("sale_price", 0)
    stock_quantity = request.form.get("stock_quantity", 0)
    minimum_stock_level = request.form.get("minimum_stock_level", 5)

    conn = get_connection()
    cur = conn.cursor()
    business_id = current_business_id(cur)

    if not business_id:
        cur.execute("SELECT business_id FROM businesses ORDER BY business_id LIMIT 1")
        row = cur.fetchone()
        if row:
            business_id = row[0]

    if not product_name or not business_id:
        cur.close()
        conn.close()
        return redirect("/products")

    try:
        cur.execute("""
            INSERT INTO products
            (business_id, product_name, sku, category, barcode,
             purchase_price, sale_price, stock_quantity,
             minimum_stock_level, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'active')
        """, (business_id, product_name, sku, category, barcode,
              purchase_price, sale_price, stock_quantity,
              minimum_stock_level))
        conn.commit()
        print("ADD PRODUCT SUCCESS: %s" % product_name)
    except Exception as e:
        print("ADD PRODUCT ERROR:", e)
        conn.rollback()

    cur.close()
    conn.close()
    return redirect("/products")


@app.route("/products/add-stock", methods=["POST"])
def add_stock():
    if not login_required():
        return redirect("/products")

    product_id = request.form.get("product_id")
    quantity = request.form.get("quantity", "0")
    new_purchase_price = request.form.get("purchase_price", "").strip()
    new_sale_price = request.form.get("sale_price", "").strip()

    if not product_id:
        return redirect("/products")

    try:
        qty = int(quantity)
        if qty <= 0:
            raise ValueError
    except (ValueError, TypeError):
        return redirect("/products")

    conn = get_connection()
    cur = conn.cursor()
    business_id = current_business_id(cur)
    try:
        cur.execute("SELECT product_id FROM products WHERE product_id = %s AND business_id = %s FOR UPDATE",
                    (product_id, business_id))
        if not cur.fetchone():
            conn.rollback()
            cur.close()
            conn.close()
            return redirect("/products")

        if new_purchase_price and new_sale_price:
            cur.execute("""
                UPDATE products
                SET stock_quantity = stock_quantity + %s,
                    purchase_price = %s, sale_price = %s
                WHERE product_id = %s AND business_id = %s
            """, (qty, new_purchase_price, new_sale_price, product_id, business_id))
        elif new_purchase_price:
            cur.execute("""
                UPDATE products
                SET stock_quantity = stock_quantity + %s, purchase_price = %s
                WHERE product_id = %s AND business_id = %s
            """, (qty, new_purchase_price, product_id, business_id))
        elif new_sale_price:
            cur.execute("""
                UPDATE products
                SET stock_quantity = stock_quantity + %s, sale_price = %s
                WHERE product_id = %s AND business_id = %s
            """, (qty, new_sale_price, product_id, business_id))
        else:
            cur.execute("""
                UPDATE products
                SET stock_quantity = stock_quantity + %s
                WHERE product_id = %s AND business_id = %s
            """, (qty, product_id, business_id))

        conn.commit()
    except Exception as e:
        print("ADD STOCK ERROR:", e)
        conn.rollback()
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
        product_name = request.form.get("product_name", "").strip()
        sku = request.form.get("sku", "").strip() or None
        category = request.form.get("category", "").strip()
        barcode = request.form.get("barcode", "").strip() or None
        business_id = current_business_id(cur)
        purchase_price = request.form.get("purchase_price", 0)
        sale_price = request.form.get("sale_price", 0)
        stock_quantity = request.form.get("stock_quantity", 0)
        minimum_stock_level = request.form.get("minimum_stock_level", 5)

        cur.execute("""
            UPDATE products
            SET business_id=%s, product_name=%s, sku=%s, category=%s,
                purchase_price=%s, sale_price=%s, stock_quantity=%s,
                minimum_stock_level=%s, barcode=%s
            WHERE product_id=%s AND business_id=%s
        """, (business_id, product_name, sku, category, purchase_price,
              sale_price, stock_quantity, minimum_stock_level,
              barcode, product_id, business_id))
        conn.commit()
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
    except Exception:
        conn.rollback()
    cur.close()
    conn.close()
    return redirect("/products")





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
        SELECT p.product_name, p.sku, si.quantity, si.unit_price,
               si.total_price,
               COALESCE(si.discount_percent, 0),
               COALESCE(si.discount_amount, 0)
        FROM sale_items si
        JOIN products p ON si.product_id = p.product_id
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
        SELECT p.product_name, p.sku, si.quantity, si.unit_price,
               si.total_price,
               COALESCE(si.discount_percent, 0),
               COALESCE(si.discount_amount, 0)
        FROM sale_items si
        JOIN products p ON si.product_id = p.product_id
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
    paid_amount = float(data.get("paid_amount") or 0)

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
            disc_pct = float(item.get("discount_percent") or 0)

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
                p_price = float(item.get("unit_price") or 0)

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
            if li["id"]:
                cur.execute("""
                    INSERT INTO sale_items
                    (sale_id, product_id, quantity, unit_price, total_price,
                     discount_percent, discount_amount)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                """, (sale_id, li["id"], li["qty"], li["price"], li["total"],
                      li["disc_pct"], li["disc_amt"]))

                cur.execute("""
                    UPDATE products SET stock_quantity = stock_quantity - %s
                    WHERE product_id = %s
                """, (li["qty"], li["id"]))

        conn.commit()
        cur.close()
        conn.close()

        print("SALE SUCCESS: id=%s paid=%.2f due=%.2f" % (
            sale_id, paid_amount, due_amount))

        return {"status": "ok", "sale_id": sale_id,
                "grand_total": grand_total, "due_amount": due_amount}

    except Exception as e:
        print("API SALE ERROR:", e)
        conn.rollback()
        cur.close()
        conn.close()
        return {"status": "error", "message": str(e)}, 500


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
        price = float(request.form.get("unit_price", "0"))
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
        paid_amount = float(request.form.get("paid_amount") or 0)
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
        print("PURCHASE SUCCESS: id=%s" % purchase_id)

    except Exception as e:
        print("PURCHASE ERROR:", e)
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
    paid_amount = float(data.get("paid_amount") or 0)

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
            price = float(item.get("unit_price") or 0)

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

        print("PURCHASE SUCCESS: id=%s" % purchase_id)
        return {"status": "ok", "purchase_id": purchase_id}

    except Exception as e:
        print("API PURCHASE ERROR:", e)
        conn.rollback()
        cur.close()
        conn.close()
        return {"status": "error", "message": str(e)}, 500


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
            amount = float(request.form.get("amount", "0"))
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
        except Exception as e:
            print("EXPENSE ERROR:", e)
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
# CUSTOMER LEDGER
# =========================================================

@app.route("/ledger")
def ledger():
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT business_id, business_name FROM businesses WHERE business_id=%s",
                (session.get("business_id"),))
    businesses_data = cur.fetchall()

    business_filter = str(session.get("business_id"))

    if business_filter:
        cur.execute("""
            SELECT MAX(s.customer_name), s.customer_phone,
                   SUM(s.total_amount),
                   SUM(COALESCE(s.paid_amount, 0)),
                   SUM(COALESCE(s.due_amount, 0)),
                   COUNT(*)
            FROM sales s
            WHERE s.business_id = %s
              AND s.customer_phone IS NOT NULL
              AND s.customer_phone != ''
            GROUP BY s.customer_phone
            HAVING SUM(COALESCE(s.due_amount, 0)) > 0
            ORDER BY SUM(COALESCE(s.due_amount, 0)) DESC
        """, (business_filter,))
    else:
        cur.execute("""
            SELECT MAX(s.customer_name), s.customer_phone,
                   SUM(s.total_amount),
                   SUM(COALESCE(s.paid_amount, 0)),
                   SUM(COALESCE(s.due_amount, 0)),
                   COUNT(*)
            FROM sales s
            WHERE s.customer_phone IS NOT NULL
              AND s.customer_phone != ''
            GROUP BY s.customer_phone
            HAVING SUM(COALESCE(s.due_amount, 0)) > 0
            ORDER BY SUM(COALESCE(s.due_amount, 0)) DESC
        """)

    customers = cur.fetchall()

    cur.execute("SELECT COALESCE(SUM(due_amount),0) FROM sales WHERE due_amount>0 AND business_id=%s",
                (session.get("business_id"),))
    total_due = cur.fetchone()[0]

    cur.close()
    conn.close()

    return render_template("ledger.html",
                           businesses=businesses_data,
                           customers=customers,
                           total_due=total_due,
                           business_filter=business_filter,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/ledger/customer")
def ledger_customer():
    if not login_required():
        return redirect("/login")

    phone = request.args.get("phone", "").strip()
    if not phone:
        return redirect("/ledger")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT MAX(s.customer_name), s.customer_phone,
               SUM(s.total_amount), SUM(COALESCE(s.paid_amount, 0)),
               SUM(COALESCE(s.due_amount, 0))
        FROM sales s
        WHERE s.customer_phone = %s AND s.business_id=%s
        GROUP BY s.customer_phone
    """, (phone, session.get("business_id")))
    customer = cur.fetchone()

    if customer is None:
        cur.close()
        conn.close()
        return redirect("/ledger")

    cur.execute("""
        SELECT s.sale_id, b.business_name, s.total_amount,
               COALESCE(s.paid_amount, 0), COALESCE(s.due_amount, 0),
               COALESCE(s.payment_status, 'paid'), s.created_at
        FROM sales s
        JOIN businesses b ON s.business_id = b.business_id
        WHERE s.customer_phone = %s AND s.business_id=%s
        ORDER BY s.sale_id DESC
    """, (phone, session.get("business_id")))
    sales = cur.fetchall()

    cur.execute("""
        SELECT payment_id, amount, payment_method, notes, created_at
        FROM payment_history
        WHERE customer_phone = %s AND business_id=%s
        ORDER BY payment_id DESC
    """, (phone, session.get("business_id")))
    payments = cur.fetchall()

    cur.close()
    conn.close()

    return render_template("ledger_customer.html",
                           customer=customer,
                           sales=sales,
                           payments=payments,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/ledger/receive-payment", methods=["POST"])
def receive_payment():
    if not login_required():
        return redirect("/ledger")

    sale_id = request.form.get("sale_id")
    amount_text = request.form.get("amount", "0")
    method = request.form.get("payment_method", "cash").lower()

    try:
        amount = float(amount_text)
        if amount <= 0 or not sale_id:
            raise ValueError
    except (ValueError, TypeError):
        return redirect("/ledger")

    conn = get_connection()
    cur = conn.cursor()
    customer_phone = None

    try:
        cur.execute("""
            SELECT business_id, customer_name, customer_phone,
                   total_amount, COALESCE(paid_amount, 0),
                   COALESCE(due_amount, 0)
            FROM sales WHERE sale_id=%s AND business_id=%s FOR UPDATE
        """, (sale_id, session.get("business_id")))
        sale = cur.fetchone()

        if not sale:
            conn.rollback()
            cur.close()
            conn.close()
            return redirect("/ledger")

        business_id, cname, cphone, total, paid, due = sale
        total = float(total or 0)
        paid = float(paid or 0)
        due = float(due or 0)
        customer_phone = cphone

        if amount > due:
            amount = due

        new_paid = paid + amount
        new_due = total - new_paid

        if new_due <= 0:
            new_due = 0
            new_paid = total
            new_status = "paid"
        else:
            new_status = "partial"

        cur.execute("""
            UPDATE sales
            SET paid_amount = %s, due_amount = %s, payment_status = %s
            WHERE sale_id=%s AND business_id=%s
        """, (new_paid, new_due, new_status, sale_id, session.get("business_id")))

        cur.execute("""
            INSERT INTO payment_history
            (sale_id, business_id, customer_name, customer_phone,
             amount, payment_method, notes)
            VALUES (%s, %s, %s, %s, %s, %s, 'Payment received')
        """, (sale_id, business_id, cname, cphone, amount, method))

        conn.commit()
        print("PAYMENT RECEIVED: sale=%s amount=%.2f" % (sale_id, amount))

    except Exception as e:
        print("PAYMENT ERROR:", e)
        conn.rollback()

    cur.close()
    conn.close()

    if customer_phone:
        return redirect("/ledger/customer?phone=" + customer_phone)
    return redirect("/ledger")


# =========================================================
# SUPPLIER LEDGER
# =========================================================

@app.route("/supplier-ledger")
def supplier_ledger():
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("SELECT business_id, business_name FROM businesses WHERE business_id=%s",
                (session.get("business_id"),))
    businesses_data = cur.fetchall()

    business_filter = str(session.get("business_id"))

    if business_filter:
        cur.execute("""
            SELECT supplier_name, supplier_phone,
                   SUM(total_amount),
                   SUM(COALESCE(paid_amount, 0)),
                   SUM(COALESCE(due_amount, 0)),
                   COUNT(*)
            FROM purchases
            WHERE business_id = %s
              AND supplier_phone IS NOT NULL
              AND supplier_phone != ''
            GROUP BY supplier_name, supplier_phone
            HAVING SUM(COALESCE(due_amount, 0)) > 0
            ORDER BY SUM(COALESCE(due_amount, 0)) DESC
        """, (business_filter,))
    else:
        cur.execute("""
            SELECT supplier_name, supplier_phone,
                   SUM(total_amount),
                   SUM(COALESCE(paid_amount, 0)),
                   SUM(COALESCE(due_amount, 0)),
                   COUNT(*)
            FROM purchases
            WHERE supplier_phone IS NOT NULL
              AND supplier_phone != ''
            GROUP BY supplier_name, supplier_phone
            HAVING SUM(COALESCE(due_amount, 0)) > 0
            ORDER BY SUM(COALESCE(due_amount, 0)) DESC
        """)

    suppliers = cur.fetchall()

    cur.execute("SELECT COALESCE(SUM(due_amount),0) FROM purchases WHERE due_amount>0 AND business_id=%s",
                (session.get("business_id"),))
    total_payable = cur.fetchone()[0]

    cur.execute("SELECT COALESCE(SUM(total_amount),0) FROM purchases WHERE status='completed' AND business_id=%s",
                (session.get("business_id"),))
    total_purchases = cur.fetchone()[0]

    cur.close()
    conn.close()

    return render_template("supplier_ledger.html",
                           businesses=businesses_data,
                           suppliers=suppliers,
                           total_payable=total_payable,
                           total_purchases=total_purchases,
                           business_filter=business_filter,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/supplier-ledger/detail")
def supplier_ledger_detail():
    if not login_required():
        return redirect("/login")

    phone = request.args.get("phone", "").strip()
    if not phone:
        return redirect("/supplier-ledger")

    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT p.purchase_id, b.business_name, p.supplier_name,
               p.supplier_phone, p.total_amount,
               COALESCE(p.paid_amount, 0),
               COALESCE(p.due_amount, 0),
               p.status, p.created_at
        FROM purchases p
        JOIN businesses b ON p.business_id = b.business_id
        WHERE p.supplier_phone = %s AND p.business_id=%s
        ORDER BY p.purchase_id DESC
    """, (phone, session.get("business_id")))
    purchases = cur.fetchall()

    cur.close()
    conn.close()

    return render_template("supplier_ledger_detail.html",
                           phone=phone,
                           purchases=purchases,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/supplier-ledger/receive-payment", methods=["POST"])
def supplier_receive_payment():
    if not login_required():
        return redirect("/login")
    try:
        purchase_id = int(request.form.get("purchase_id"))
        amount = float(request.form.get("amount") or 0)
        method = request.form.get("payment_method", "cash").strip().lower()
        if amount <= 0 or method not in ("cash", "bank", "card", "online"):
            raise ValueError
    except (TypeError, ValueError):
        return redirect("/supplier-ledger")
    conn = get_connection(); cur = conn.cursor()
    try:
        cur.execute("""
            SELECT supplier_name,supplier_phone,total_amount,COALESCE(paid_amount,0),COALESCE(due_amount,0)
            FROM purchases WHERE purchase_id=%s AND business_id=%s FOR UPDATE
        """, (purchase_id, current_business_id(cur)))
        purchase = cur.fetchone()
        if not purchase:
            conn.rollback(); return redirect("/supplier-ledger")
        supplier_name,supplier_phone,total,paid,due = purchase
        amount = min(amount, float(due or 0))
        if amount <= 0:
            conn.rollback(); return redirect("/supplier-ledger")
        new_paid = float(paid or 0) + amount
        new_due = max(0.0, float(total or 0) - new_paid)
        status = "paid" if new_due == 0 else "partial"
        cur.execute("""UPDATE purchases SET paid_amount=%s,due_amount=%s,payment_status=%s
                       WHERE purchase_id=%s AND business_id=%s""",
                    (new_paid,new_due,status,purchase_id,current_business_id(cur)))
        cur.execute("""INSERT INTO supplier_payment_history
            (purchase_id,business_id,supplier_name,supplier_phone,amount,payment_method,notes)
            VALUES (%s,%s,%s,%s,%s,%s,'Outstanding supplier payment')""",
            (purchase_id,current_business_id(cur),supplier_name,supplier_phone,amount,method))
        conn.commit()
    except Exception as exc:
        conn.rollback(); print("SUPPLIER PAYMENT ERROR:", exc)
    finally:
        cur.close(); conn.close()
    return redirect("/supplier-ledger/detail?phone=" + (request.form.get("phone") or ""))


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
# AUDIT LOG
# =========================================================

@app.route("/audit-log")
def audit_log():
    if not login_required():
        return redirect("/login")

    conn = get_connection()
    cur = conn.cursor()

    search = request.args.get("search", "").strip()
    action_filter = request.args.get("action_filter", "").strip()

    conditions = []
    params = []

    if search:
        conditions.append("""(
            username ILIKE %s
            OR action ILIKE %s
            OR COALESCE(target_type, '') ILIKE %s
            OR COALESCE(details, '') ILIKE %s
        )""")
        params.extend([f"%{search}%"] * 4)

    if action_filter:
        conditions.append("action = %s")
        params.append(action_filter)

    if session.get("role") != "super_admin":
        conditions.append("user_id IN (SELECT user_id FROM users WHERE business_id=%s)")
        params.append(session.get("business_id"))
    where_clause = ""
    if conditions:
        where_clause = "WHERE " + " AND ".join(conditions)

    cur.execute("""
        SELECT log_id, username, action, target_type, target_id,
               details, created_at
        FROM audit_log
        """ + where_clause + """
        ORDER BY log_id DESC LIMIT 500
    """, params)
    logs = cur.fetchall()

    scope = "" if session.get("role") == "super_admin" else " AND user_id IN (SELECT user_id FROM users WHERE business_id=%s)"
    scope_params = [] if session.get("role") == "super_admin" else [session.get("business_id")]
    cur.execute("SELECT COUNT(*) FROM audit_log WHERE action='create'" + scope, scope_params)
    create_count = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM audit_log WHERE action='update'" + scope, scope_params)
    update_count = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM audit_log WHERE action='delete'" + scope, scope_params)
    delete_count = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM audit_log WHERE 1=1" + scope, scope_params)
    total_logs = cur.fetchone()[0]

    cur.close()
    conn.close()

    return render_template("audit_log.html",
                           logs=logs,
                           create_count=create_count,
                           update_count=update_count,
                           delete_count=delete_count,
                           total_logs=total_logs,
                           search=search,
                           action_filter=action_filter,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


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
                SELECT p.product_name, p.sku, si.quantity,
                       si.unit_price, si.total_price, si.sale_item_id
                FROM sale_items si
                JOIN products p ON si.product_id = p.product_id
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
                   p.product_name,
                   COALESCE((SELECT SUM(ri.quantity)
                             FROM refund_items ri
                             JOIN refunds r ON r.refund_id = ri.refund_id
                             WHERE r.sale_id = si.sale_id
                               AND (ri.sale_item_id = si.sale_item_id OR
                                    (ri.sale_item_id IS NULL
                                     AND ri.product_id IS NOT DISTINCT FROM si.product_id
                                     AND ri.product_name = COALESCE(p.product_name, 'Unknown')))), 0) AS returned_qty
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
                    WHERE product_id = %s
                """, (ri["quantity"], ri["product_id"]))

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
        print("REFUND SUCCESS: id=%s amount=%.2f" % (refund_id, refund_total))

    except Exception as e:
        print("REFUND ERROR:", e)
        conn.rollback()
        cur.close()
        conn.close()
        return ("Refund could not be processed: " + str(e)[:250], 400)

    cur.close()
    conn.close()
    return redirect("/sales")


# =========================================================
# BACKUP / RESTORE
# =========================================================

BACKUP_TABLES = [
    "businesses", "users", "subscriptions", "business_licenses", "business_settings",
    "products", "sales", "sale_items", "purchases", "purchase_items", "expenses",
    "customers", "payment_history", "refunds", "refund_items", "supplier_payment_history",
    "staff_payroll", "staff_payroll_transactions", "audit_log",
]
TENANT_DIRECT_TABLES = [
    "business_settings", "products", "sales", "purchases", "expenses",
    "customers", "payment_history", "refunds", "supplier_payment_history",
    "staff_payroll", "staff_payroll_transactions",
]
TENANT_CHILD_TABLES = {
    "sale_items": ("sale_id", "sales"),
    "purchase_items": ("purchase_id", "purchases"),
    "refund_items": ("refund_id", "refunds"),
}



def _backup_fernet():
    """Return the configured backup encryption cipher or fail closed."""
    from cryptography.fernet import Fernet
    key = os.getenv("SMARTBIZ_BACKUP_ENCRYPTION_KEY", "").strip()
    if not key:
        raise RuntimeError("SMARTBIZ_BACKUP_ENCRYPTION_KEY is not configured")
    return Fernet(key.encode("ascii"))

def _json_value(value):
    from decimal import Decimal
    from datetime import date, datetime
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    return value


def _tenant_backup_payload(cur, business_id):
    payload = {"format": "smartbiz-tenant-backup", "version": 2,
               "created_at": datetime.utcnow().isoformat() + "Z", "business_id": business_id,
               "tables": {}}
    for table in TENANT_DIRECT_TABLES:
        cur.execute(f"SELECT * FROM {table} WHERE business_id=%s", (business_id,))
        columns = [d[0] for d in cur.description]
        payload["tables"][table] = {"columns": columns,
            "rows": [[_json_value(v) for v in row] for row in cur.fetchall()]}
    for table, (fk, parent) in TENANT_CHILD_TABLES.items():
        cur.execute(f"SELECT c.* FROM {table} c JOIN {parent} p ON p.{fk}=c.{fk} WHERE p.business_id=%s", (business_id,))
        columns = [d[0] for d in cur.description]
        payload["tables"][table] = {"columns": columns,
            "rows": [[_json_value(v) for v in row] for row in cur.fetchall()]}
    return payload


@app.route("/backup")
def backup():
    if not login_required():
        return redirect("/login")
    last_backup = None
    if session.get("role") == "super_admin":
        conn = get_connection(); cur = conn.cursor()
        cur.execute("SELECT created_at FROM audit_log WHERE action='backup' ORDER BY log_id DESC LIMIT 1")
        row = cur.fetchone(); last_backup = row[0] if row else None
        cur.close(); conn.close()
        return render_template("backup.html", last_backup=last_backup,
                               full_name=session.get("full_name"), role="super_admin")
    if not session.get("business_id"):
        return "Business account required.", 403
    return render_template("backup.html", last_backup=None,
                           full_name=session.get("full_name"), role="business_owner")


@app.route("/backup/download")
def backup_download():
    if not login_required():
        return redirect("/login")
    from flask import send_file
    conn = get_connection(); cur = conn.cursor()
    try:
        if session.get("role") == "super_admin":
            # Full platform backup is a native PostgreSQL custom-format dump.
            # pg_dump must be installed on the application host. Credentials
            # are passed through PGPASSWORD, not exposed in command arguments.
            dbname = os.getenv("SMARTBIZ_DB_NAME", "smartBiz")
            dbuser = os.getenv("SMARTBIZ_DB_USER", "postgres")
            dbhost = os.getenv("SMARTBIZ_DB_HOST", "localhost")
            dbport = os.getenv("SMARTBIZ_DB_PORT", "5432")
            dbpass = os.getenv("SMARTBIZ_DB_PASSWORD", "")
            if not dbpass:
                return "Set SMARTBIZ_DB_PASSWORD before creating a platform backup.", 503
            with tempfile.NamedTemporaryFile(suffix=".dump", delete=False) as tmp:
                dump_path = tmp.name
            env = os.environ.copy(); env["PGPASSWORD"] = dbpass
            command = ["pg_dump", "-Fc", "-h", dbhost, "-p", dbport, "-U", dbuser, "-d", dbname, "-f", dump_path]
            try:
                result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=600)
                if result.returncode != 0:
                    return "PostgreSQL backup failed. Check pg_dump installation and database permissions. " + result.stderr[:500], 500
                cur.execute("INSERT INTO audit_log (user_id, username, action, details) VALUES (%s,%s,'backup','Full PostgreSQL platform backup downloaded')",
                            (session.get("user_id"), session.get("username")))
                conn.commit()
                try:
                    dump_bytes = _backup_fernet().encrypt(Path(dump_path).read_bytes())
                except Exception as exc:
                    return str(exc), 503
                return send_file(io.BytesIO(dump_bytes), mimetype="application/octet-stream", as_attachment=True,
                                 download_name="smartbiz_platform_" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".dump.enc",
                                 etag=False, max_age=0)
            finally:
                Path(dump_path).unlink(missing_ok=True)
        business_id = session.get("business_id")
        if not business_id or session.get("role") == "super_admin":
            return "Business account required.", 403
        payload = _tenant_backup_payload(cur, business_id)
        cur.execute("INSERT INTO audit_log (user_id, username, action, target_type, target_id, details) VALUES (%s,%s,'backup','business',%s,'Business data export downloaded')",
                    (session.get("user_id"), session.get("username"), business_id))
        conn.commit()
        try:
            data = _backup_fernet().encrypt(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
        except Exception as exc:
            return str(exc), 503
        return send_file(io.BytesIO(data), mimetype="application/octet-stream", as_attachment=True,
                         download_name=f"smartbiz_business_{business_id}_backup_{datetime.now():%Y%m%d_%H%M%S}.json.enc")
    finally:
        cur.close(); conn.close()


@app.route("/backup/restore", methods=["POST"])
def backup_restore():
    if not login_required():
        return redirect("/login")
    if session.get("role") == "super_admin" or not session.get("business_id"):
        return "Business Owner restore only. Full platform recovery must be performed by the database administrator.", 403
    upload = request.files.get("backup_file")
    if not upload or not upload.filename.lower().endswith(".json.enc"):
        return "Please choose an encrypted SmartBiz business backup (.json.enc).", 400
    if request.form.get("confirm_replace") != "yes":
        return "Restore requires explicit confirmation because it replaces the current business records.", 400
    try:
        payload_bytes = _backup_fernet().decrypt(upload.read())
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        return "The backup could not be decrypted or is invalid. Verify the backup encryption key and file.", 400
    business_id = int(session["business_id"])
    if not isinstance(payload, dict):
        return "Unsupported or invalid SmartBiz backup format.", 400
    if payload.get("format") != "smartbiz-tenant-backup" or payload.get("version") not in (1, 2):
        return "Unsupported or invalid SmartBiz backup format.", 400
    try:
        backup_business_id = int(payload.get("business_id", -1))
    except (TypeError, ValueError):
        return "The backup does not contain a valid business identifier.", 400
    if backup_business_id != business_id:
        return "This backup belongs to a different business account.", 403

    # Allowlisted tables and dependency-safe restore order. Never accept SQL/table names from upload.
    restore_order = ["business_settings", "products", "customers", "sales", "purchases",
                     "expenses", "payment_history", "refunds", "supplier_payment_history",
                     "staff_payroll", "staff_payroll_transactions", "sale_items", "purchase_items", "refund_items"]
    child_tables = {"sale_items", "purchase_items", "refund_items"}
    conn = get_connection(); cur = conn.cursor()
    try:
        # Validate payload table set and column names against this database schema.
        tables = payload.get("tables", {})
        legacy_direct_tables = [
            "business_settings", "products", "sales", "purchases", "expenses",
            "customers", "payment_history", "refunds",
        ]
        if payload.get("version") == 1:
            if set(tables) != set(legacy_direct_tables + list(TENANT_CHILD_TABLES)):
                raise ValueError("Legacy backup table set is invalid.")
            for optional_table in ("supplier_payment_history", "staff_payroll", "staff_payroll_transactions"):
                tables[optional_table] = {"columns": [], "rows": []}
        elif set(tables) != set(TENANT_DIRECT_TABLES + list(TENANT_CHILD_TABLES)):
            raise ValueError("Backup table set does not match the supported SmartBiz format.")
        allowed_columns = {}
        for table in restore_order:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position", (table,))
            allowed_columns[table] = [r[0] for r in cur.fetchall()]
            block = tables[table]
            if not isinstance(block.get("columns"), list) or not isinstance(block.get("rows"), list):
                raise ValueError("Malformed backup table: " + table)
            if any(c not in allowed_columns[table] for c in block["columns"]):
                raise ValueError("Backup contains unknown columns in " + table)
        # Delete only this tenant's rows, in dependency order.
        for table in ["sale_items", "purchase_items", "refund_items"]:
            fk, parent = TENANT_CHILD_TABLES[table]
            cur.execute(f"DELETE FROM {table} c USING {parent} p WHERE c.{fk}=p.{fk} AND p.business_id=%s", (business_id,))
        for table in ["staff_payroll_transactions", "staff_payroll", "supplier_payment_history", "refunds", "payment_history", "sales", "purchases", "expenses", "customers", "products", "business_settings"]:
            cur.execute(f"DELETE FROM {table} WHERE business_id=%s", (business_id,))
        # Insert parent records before child records, forcing this tenant ID on direct tables.
        for table in restore_order:
            block = tables[table]
            columns = block["columns"]
            if not columns:
                continue
            for raw_row in block["rows"]:
                if len(raw_row) != len(columns):
                    raise ValueError("Invalid row width in " + table)
                row = list(raw_row)
                if table not in child_tables:
                    if "business_id" not in columns:
                        raise ValueError("Missing tenant scope in " + table)
                    row[columns.index("business_id")] = business_id
                placeholders = ",".join(["%s"] * len(columns))
                col_sql = ",".join('"' + c.replace('"', '') + '"' for c in columns)
                cur.execute(f'INSERT INTO "{table}" ({col_sql}) OVERRIDING SYSTEM VALUE VALUES ({placeholders})', row)
        sequence_keys = {
            "products":"product_id", "sales":"sale_id", "purchases":"purchase_id",
            "expenses":"expense_id", "customers":"customer_id", "payment_history":"payment_id",
            "refunds":"refund_id", "sale_items":"sale_item_id",
            "purchase_items":"purchase_item_id", "refund_items":"refund_item_id",
            "supplier_payment_history":"supplier_payment_id",
            "staff_payroll":"payroll_id", "staff_payroll_transactions":"transaction_id",
        }
        for table, pk in sequence_keys.items():
            cur.execute("SELECT pg_get_serial_sequence(%s,%s)", (table, pk)); seq = cur.fetchone()[0]
            if seq:
                cur.execute(f"SELECT setval(%s, COALESCE((SELECT MAX({pk}) FROM {table}),1), true)", (seq,))
        cur.execute("INSERT INTO audit_log (user_id, username, action, target_type, target_id, details) VALUES (%s,%s,'restore','business',%s,'Business backup restored')",
                    (session.get("user_id"), session.get("username"), business_id))
        conn.commit()
        return redirect("/backup?restored=1")
    except Exception as exc:
        conn.rollback()
        print("BUSINESS RESTORE ERROR:", exc)
        return "Restore failed. No partial changes were committed. Check that the backup matches this SmartBiz version. " + str(exc)[:250], 400
    finally:
        cur.close(); conn.close()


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


# =========================================================
# SUBSCRIPTIONS
# =========================================================

@app.route("/subscriptions", methods=["GET", "POST"])
def subscriptions():
    if not login_required():
        return redirect("/login")

    if session.get("role") != "super_admin":
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()

    if request.method == "POST":
        try:
            business_id = int(request.form.get("business_id"))
            plan = request.form.get("plan", "monthly").strip().lower()
            end_date = request.form.get("end_date") or None

            if plan not in ("trial", "monthly", "yearly", "lifetime"):
                raise ValueError("Invalid subscription plan")
            if plan == "lifetime":
                end_date = None
            elif not end_date:
                duration_days = {"trial": 14, "monthly": 30, "yearly": 365}[plan]
                end_date = (datetime.now().date() + timedelta(days=duration_days)).isoformat()
            elif datetime.fromisoformat(end_date).date() < datetime.now().date():
                raise ValueError("Subscription end date cannot be in the past.")

            cur.execute("""
                INSERT INTO subscriptions
                (business_id, plan, start_date, end_date, status)
                VALUES (%s, %s, CURRENT_DATE, %s, 'active')
                ON CONFLICT (business_id) DO UPDATE
                SET plan=EXCLUDED.plan,
                    start_date=CURRENT_DATE,
                    end_date=EXCLUDED.end_date,
                    status='active'
            """, (business_id, plan, end_date))
            cur.execute("UPDATE businesses SET status='active' WHERE business_id=%s", (business_id,))
            cur.execute("""
                INSERT INTO business_licenses
                    (business_id, license_number, license_key_hash, license_key_hint, status)
                VALUES (%s, %s, %s, %s, 'active')
                ON CONFLICT (business_id) DO UPDATE
                SET status='active', updated_at=CURRENT_TIMESTAMP
            """, (business_id, generate_business_license(),
                  hashlib.sha256(secrets.token_urlsafe(32).encode()).hexdigest(), "AUTO"))
            conn.commit()
        except Exception as e:
            print("SUBSCRIPTION ERROR:", e)
            conn.rollback()
        cur.close()
        conn.close()
        return redirect("/subscriptions")

    cur.execute("SELECT business_id, business_name, status FROM businesses ORDER BY business_name")
    businesses_data = cur.fetchall()

    cur.execute("""
        SELECT s.subscription_id, b.business_name, s.plan,
               s.start_date, s.end_date,
               CASE WHEN s.end_date IS NOT NULL AND s.end_date < CURRENT_DATE
                    THEN 'expired' ELSE s.status END,
               l.license_number
        FROM subscriptions s
        JOIN businesses b ON b.business_id = s.business_id
        LEFT JOIN business_licenses l ON l.business_id=s.business_id
        ORDER BY s.subscription_id DESC
    """)
    rows = cur.fetchall()

    cur.execute("SELECT COUNT(*) FROM subscriptions WHERE status='active' AND (end_date IS NULL OR end_date >= CURRENT_DATE)")
    active_count = cur.fetchone()[0]

    cur.execute("SELECT COUNT(*) FROM subscriptions WHERE plan='trial'")
    trial_count = cur.fetchone()[0]

    cur.execute("SELECT COUNT(*) FROM subscriptions WHERE status='expired' OR (end_date IS NOT NULL AND end_date < CURRENT_DATE)")
    expired_count = cur.fetchone()[0]

    cur.close()
    conn.close()

    return render_template("subscriptions.html",
                           businesses=businesses_data,
                           subscriptions=rows,
                           active_count=active_count,
                           trial_count=trial_count,
                           expired_count=expired_count,
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.route("/subscriptions/toggle/<int:subscription_id>", methods=["POST"])
def toggle_subscription(subscription_id):
    if not login_required():
        return redirect("/login")

    if session.get("role") != "super_admin":
        return "Access denied: Super Admin only.", 403

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT business_id, status, end_date
        FROM subscriptions WHERE subscription_id=%s FOR UPDATE
    """, (subscription_id,))
    current = cur.fetchone()
    if current and current[1] != "active" and current[2] is not None and current[2] < datetime.now().date():
        cur.close()
        conn.close()
        return "This subscription has expired. Assign/renew a plan with a new end date before activating it.", 409
    changed = None
    if current:
        new_status = "inactive" if current[1] == "active" else "active"
        cur.execute("UPDATE subscriptions SET status=%s WHERE subscription_id=%s RETURNING business_id, status",
                    (new_status, subscription_id))
        changed = cur.fetchone()
    if changed:
        business_id, new_status = changed
        cur.execute("UPDATE businesses SET status=%s WHERE business_id=%s",
                    ("active" if new_status == "active" else "inactive", business_id))
        cur.execute("UPDATE business_licenses SET status=%s, updated_at=CURRENT_TIMESTAMP WHERE business_id=%s",
                    ("active" if new_status == "active" else "inactive", business_id))
    conn.commit()
    cur.close()
    conn.close()
    return redirect("/subscriptions")


# =========================================================
# BUSINESS SETTINGS
# =========================================================

@app.route("/settings", methods=["GET", "POST"])
def settings():
    if not login_required():
        return redirect("/login")

    if session.get("role") == "super_admin" or not session.get("business_id"):
        return "Business account access required.", 403

    conn = get_connection()
    cur = conn.cursor()

    if request.method == "POST":
        try:
            business_id = int(session.get("business_id"))
            business_name = request.form.get("business_name", "").strip()
            address = request.form.get("address", "").strip()
            phone = request.form.get("phone", "").strip()
            email = request.form.get("email", "").strip()
            footer_message = request.form.get("footer_message", "").strip()
            currency = request.form.get("currency", "PKR").strip().upper()
            tax = float(request.form.get("tax_percent", "0"))
            prefix = request.form.get("invoice_prefix", "SB-").strip()
            logo_url = request.form.get("logo_url", "").strip()

            if tax < 0 or tax > 100:
                raise ValueError

            cur.execute("""
                INSERT INTO business_settings
                (business_id, business_name, address, phone, email,
                 footer_message, currency, tax_percent, invoice_prefix,
                 logo_url)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (business_id) DO UPDATE
                SET business_name = EXCLUDED.business_name,
                    address = EXCLUDED.address,
                    phone = EXCLUDED.phone,
                    email = EXCLUDED.email,
                    footer_message = EXCLUDED.footer_message,
                    currency = EXCLUDED.currency,
                    tax_percent = EXCLUDED.tax_percent,
                    invoice_prefix = EXCLUDED.invoice_prefix,
                    logo_url = EXCLUDED.logo_url,
                    updated_at = CURRENT_TIMESTAMP
            """, (business_id, business_name, address, phone, email,
                  footer_message, currency, tax, prefix, logo_url))
            conn.commit()
        except Exception as e:
            print("SETTINGS ERROR:", e)
            conn.rollback()
        cur.close()
        conn.close()
        return redirect("/settings")

    cur.execute("SELECT business_id, business_name FROM businesses WHERE business_id=%s", (session.get("business_id"),))
    businesses_data = cur.fetchall()

    cur.execute("""
        SELECT bs.business_id, b.business_name,
               bs.business_name, bs.address, bs.phone, bs.email,
               bs.footer_message, bs.currency, bs.tax_percent,
               bs.invoice_prefix, bs.updated_at
        FROM business_settings bs
        JOIN businesses b ON b.business_id = bs.business_id
        WHERE bs.business_id = %s
        ORDER BY b.business_name
    """, (session.get("business_id"),))
    rows = cur.fetchall()
    cur.close()
    conn.close()

    return render_template("settings.html",
                           businesses=businesses_data,
                           settings_rows=rows,
                           session_business_id=session.get("business_id"),
                           full_name=session.get("full_name"),
                           role=session.get("role"))


@app.before_request
def enforce_account_access():
    """Central backend authorization and account-level subscription checks."""
    if request.endpoint in PUBLIC_ENDPOINTS or request.endpoint is None or request.endpoint == "static":
        return None
    if not login_required():
        if request.path.startswith("/api/"):
            return {"error": "Authentication required"}, 401
        return redirect("/login")

    role = session.get("role")
    endpoint = request.endpoint
    if role == "super_admin":
        # Platform operator cannot use operational tenant screens.
        allowed = SUPER_ADMIN_ENDPOINTS | {"dashboard", "logout", "activate"}
        if endpoint not in allowed:
            return "Access denied: this module belongs to a Business Owner account.", 403
        return None

    if endpoint in SUPER_ADMIN_ENDPOINTS and endpoint not in BUSINESS_ADMIN_ENDPOINTS:
        return "Access denied: Super Admin only.", 403

    business_id = session.get("business_id")
    if not business_id:
        session.clear()
        return redirect("/login")

    # Business staff may use day-to-day modules. Only owner/admin can manage staff.
    if endpoint in BUSINESS_ADMIN_ENDPOINTS and role not in ("admin", "business_owner"):
        return "Access denied: Business Owner permission required.", 403

    try:
        conn = get_connection(); cur = conn.cursor()
        cur.execute("SELECT status FROM businesses WHERE business_id=%s", (business_id,))
        business = cur.fetchone()
        if not business or business[0] != "active":
            cur.close(); conn.close()
            return "This business account is inactive. Please contact SmartBiz support.", 403
        if not _subscription_is_active(cur, business_id):
            cur.close(); conn.close()
            return "Your SmartBiz subscription has expired or is inactive. Please contact the Super Admin.", 402
        if not _business_license_exists(cur, business_id):
            cur.close(); conn.close()
            return "Your SmartBiz business license is inactive. Please contact the Super Admin.", 403
        cur.close(); conn.close()
    except Exception as exc:
        print("ACCOUNT ACCESS CHECK ERROR:", exc)
        return "SmartBiz could not verify your account status. Please try again shortly.", 503
    return None


# =========================================================
# RUN
# =========================================================

if __name__ == "__main__":
    app.run(host=os.getenv("SMARTBIZ_HOST", "0.0.0.0"), port=int(os.getenv("SMARTBIZ_PORT", "5000")), debug=os.getenv("SMARTBIZ_DEBUG", "0") == "1")