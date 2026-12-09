"""SmartBiz routes: authentication (login, sign-up, password reset, logout)."""
import logging
import os
import secrets
import smtplib
import threading
from datetime import timedelta
from email.message import EmailMessage

from flask import redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from smartbiz import config, security
from smartbiz.core import (
    app,
    generate_business_license,
    log_action,
    sha256_hex,
    start_user_session,
    utc_now,
)
from smartbiz.db import get_connection

log = logging.getLogger("smartbiz.auth")

# A real hash so that unknown usernames take the same time to reject as
# known ones (prevents user enumeration through response timing).
_DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(16))
_GENERIC_LOGIN_ERROR = "Invalid username/email or password."
_LOCKED_ERROR = ("Too many sign-in attempts. Please wait {minutes} minutes and try again, "
                 "or reset your password.")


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
    if request.method == "GET":
        if "user_id" in session:
            return redirect("/dashboard")
        return render_template("login.html")

    identifier = request.form.get("identifier", "").strip()[:150]
    password = request.form.get("password", "")
    if not identifier or not password:
        return render_template("login.html", error="Please enter your username or email and password.")

    buckets = security.login_buckets(identifier)
    if security.is_limited(buckets):
        return render_template(
            "login.html", error=_LOCKED_ERROR.format(minutes=config.LOGIN_WINDOW_MINUTES)), 429

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT user_id, business_id, username, password_hash,
                   full_name, role, status, session_version
            FROM users
            WHERE LOWER(username) = LOWER(%s) OR LOWER(email) = LOWER(%s)
            ORDER BY (LOWER(username) = LOWER(%s)) DESC
            LIMIT 1
        """, (identifier, identifier, identifier))
        user = cur.fetchone()
    finally:
        cur.close()
        conn.close()

    password_ok = check_password_hash(user[3] if user else _DUMMY_HASH, password)
    if not user or not password_ok:
        security.record(*(b[0] for b in buckets))
        return render_template("login.html", error=_GENERIC_LOGIN_ERROR), 401

    user_id, business_id, db_username, _hash, full_name, role, status, session_version = user
    # Only reveal "inactive" after the correct password was supplied.
    if status != "active":
        return render_template("login.html", error="Your account is inactive. Please contact the administrator."), 403

    security.clear(buckets[0][0])
    start_user_session(user_id, business_id, db_username, full_name, role, session_version)
    log_action("login", "user", user_id, "User logged in: " + db_username)
    return redirect("/dashboard")


@app.route("/sign-up", methods=["GET", "POST"])
def sign_up():
    """Register a separate tenant business and its first owner account."""
    error = None
    form = {}

    if request.method == "POST":
        form = {k: request.form.get(k, "").strip() for k in
                ("full_name", "username", "email", "business_name", "business_type", "phone")}
        form["email"] = form["email"].lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")
        ip_bucket = "signup-ip:" + security.client_ip()

        if security.is_limited([(ip_bucket, config.SIGNUP_MAX_PER_HOUR, 60)]):
            error = "Too many accounts were created from this network. Please try again in an hour."
        elif not all([form["full_name"], form["username"], form["email"], form["business_name"], password, confirm_password]):
            error = "Please complete all required fields."
        elif not (3 <= len(form["username"]) <= 40) or not form["username"].replace("_", "").replace(".", "").isalnum():
            error = "Username must be 3-40 characters (letters, numbers, dot or underscore)."
        elif "@" not in form["email"] or "." not in form["email"].rsplit("@", 1)[-1] or len(form["email"]) > 150:
            error = "Please enter a valid email address."
        elif password != confirm_password:
            error = "The passwords do not match."
        else:
            error = security.password_problem(password, form["username"], form["email"])

        if not error:
            error = _create_business_account(form, password)
            if not error:
                security.record(ip_bucket)
                return redirect(url_for("login", registered="1"))

    return render_template("sign_up.html", error=error, form=form)


def _create_business_account(form, password):
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT 1 FROM users
            WHERE LOWER(username) = LOWER(%s) OR LOWER(email) = LOWER(%s)
            LIMIT 1
        """, (form["username"], form["email"]))
        if cur.fetchone():
            return "This username or email is already registered."

        # One registration creates exactly one business and one owner account.
        cur.execute("""
            INSERT INTO businesses (business_name, owner_name, business_type, phone, email, status)
            VALUES (%s, %s, %s, %s, %s, 'active')
            RETURNING business_id
        """, (form["business_name"][:150], form["full_name"][:150], form["business_type"][:100],
              form["phone"][:40], form["email"]))
        business_id = cur.fetchone()[0]

        cur.execute("""
            INSERT INTO users (business_id, username, email, password_hash, full_name, role, status)
            VALUES (%s, %s, %s, %s, %s, 'admin', 'active')
            RETURNING user_id
        """, (business_id, form["username"], form["email"],
              generate_password_hash(password), form["full_name"][:150]))
        owner_user_id = cur.fetchone()[0]

        cur.execute("UPDATE businesses SET owner_user_id = %s WHERE business_id = %s",
                    (owner_user_id, business_id))

        # Every new tenant receives a trial and an account-bound license record.
        license_key = generate_business_license()
        cur.execute("""
            INSERT INTO subscriptions (business_id, plan, start_date, end_date, status)
            VALUES (%s, 'trial', CURRENT_DATE, CURRENT_DATE + %s, 'active')
            ON CONFLICT (business_id) DO NOTHING
        """, (business_id, config.TRIAL_DAYS))
        cur.execute("""
            INSERT INTO business_licenses
                (business_id, license_number, license_key_hash, license_key_hint, status)
            VALUES (%s, %s, %s, %s, 'active')
            ON CONFLICT (business_id) DO NOTHING
        """, (business_id, license_key, sha256_hex(license_key), license_key[-4:]))
        conn.commit()
        return None
    except Exception:
        conn.rollback()
        log.exception("Sign-up failed")
        return "We could not create your account. Please try again."
    finally:
        cur.close()
        conn.close()


# =========================================================
# PASSWORD RESET
# =========================================================

def _smtp_configured():
    return all(os.environ.get(k) for k in ("SMARTBIZ_SMTP_HOST", "SMARTBIZ_SMTP_USER", "SMARTBIZ_SMTP_PASSWORD"))


def send_password_reset_email(recipient, reset_url):
    smtp_host = os.environ.get("SMARTBIZ_SMTP_HOST")
    smtp_port = int(os.environ.get("SMARTBIZ_SMTP_PORT", "587"))
    smtp_user = os.environ.get("SMARTBIZ_SMTP_USER")
    smtp_password = os.environ.get("SMARTBIZ_SMTP_PASSWORD")
    sender = os.environ.get("SMARTBIZ_EMAIL_FROM", smtp_user or "")
    if not all([smtp_host, smtp_user, smtp_password, sender]):
        raise RuntimeError("SMTP settings are incomplete.")

    msg = EmailMessage()
    msg["Subject"] = "Reset your SmartBiz password"
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(
        "We received a request to reset your SmartBiz password.\n\n"
        f"Open this link within 30 minutes: {reset_url}\n\n"
        "If you did not request this, you can ignore this email. Your password will not change."
    )
    with smtplib.SMTP(smtp_host, smtp_port, timeout=20) as server:
        server.starttls()
        server.login(smtp_user, smtp_password)
        server.send_message(msg)


def _send_in_background(recipient, reset_url):
    def worker():
        try:
            send_password_reset_email(recipient, reset_url)
        except Exception:
            log.exception("Password reset e-mail could not be sent")
    threading.Thread(target=worker, daemon=True).start()


def _public_base_url():
    return config.BASE_URL or request.host_url.rstrip("/")


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    message = None
    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:150]
        ip_bucket = "forgot-ip:" + security.client_ip()
        if not email:
            error = "Please enter your registered email address."
        elif security.is_limited([(ip_bucket, 5, 60), ("forgot-email:" + email, 3, 60)]):
            error = "Too many reset requests. Please try again in an hour."
        elif not _smtp_configured():
            error = "Password reset by email is not enabled on this server. Please contact your administrator."
        else:
            security.record(ip_bucket, "forgot-email:" + email)
            conn = get_connection()
            cur = conn.cursor()
            try:
                cur.execute("SELECT user_id FROM users WHERE LOWER(email) = %s AND status = 'active' LIMIT 1", (email,))
                user = cur.fetchone()
                if user:
                    token = secrets.token_urlsafe(32)
                    cur.execute("UPDATE password_reset_tokens SET used_at = NOW() WHERE user_id = %s AND used_at IS NULL",
                                (user[0],))
                    cur.execute("""
                        INSERT INTO password_reset_tokens (user_id, token_hash, expires_at)
                        VALUES (%s, %s, %s)
                    """, (user[0], sha256_hex(token), utc_now() + timedelta(minutes=30)))
                    conn.commit()
                    # Sent in the background so the response time is the same
                    # whether or not the address is registered.
                    _send_in_background(email, _public_base_url() + "/reset-password/" + token)
            finally:
                cur.close()
                conn.close()
            message = "If this email is registered, a password reset link has been sent. Please check your inbox."
    return render_template("forgot_password.html", message=message, error=error)


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT t.reset_id, t.user_id, u.username, u.email
            FROM password_reset_tokens t JOIN users u ON u.user_id = t.user_id
            WHERE t.token_hash = %s AND t.used_at IS NULL AND t.expires_at > %s
            ORDER BY t.reset_id DESC LIMIT 1
        """, (sha256_hex(token[:200]), utc_now()))
        reset_row = cur.fetchone()
        if not reset_row:
            return render_template("reset_password.html", error="This reset link is invalid or has expired.", invalid=True)

        error = None
        if request.method == "POST":
            password = request.form.get("password", "")
            confirm_password = request.form.get("confirm_password", "")
            if password != confirm_password:
                error = "The passwords do not match."
            else:
                error = security.password_problem(password, reset_row[2], reset_row[3])
            if not error:
                # session_version + 1 signs the user out on every other device.
                cur.execute("""
                    UPDATE users SET password_hash = %s, session_version = session_version + 1
                    WHERE user_id = %s
                """, (generate_password_hash(password), reset_row[1]))
                cur.execute("UPDATE password_reset_tokens SET used_at = NOW() WHERE user_id = %s AND used_at IS NULL",
                            (reset_row[1],))
                conn.commit()
                security.clear("login-account:" + (reset_row[2] or "").lower())
                return render_template("reset_password.html", success="Your password has been updated. You can now sign in.")
        return render_template("reset_password.html", error=error)
    finally:
        cur.close()
        conn.close()


@app.route("/logout", methods=["GET", "POST"])
def logout():
    if session.get("user_id"):
        log_action("logout", "user", session.get("user_id"), "User logged out")
    session.clear()
    return redirect("/login")
