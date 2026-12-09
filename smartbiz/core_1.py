"""Flask application object, shared helpers and global request hooks.

Route modules in `smartbiz/routes/` import `app` and the helpers from here.
"""
import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from flask import (
    Flask,
    get_flashed_messages,
    redirect,
    render_template,
    request,
    session,
)
from markupsafe import escape
from werkzeug.middleware.proxy_fix import ProxyFix

from . import config
from .db import get_connection, release_request_connections

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("smartbiz")

config.validate()

# =========================================================
# FLASK APP
# =========================================================

app = Flask(
    "smartbiz",
    root_path=str(config.PROJECT_ROOT),
    template_folder="templates",
    static_folder="static",
)
app.secret_key = config.SECRET_KEY
app.config.update(
    SESSION_COOKIE_NAME="smartbiz_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=config.HTTPS,
    PERMANENT_SESSION_LIFETIME=timedelta(hours=config.SESSION_HOURS),
    MAX_CONTENT_LENGTH=config.MAX_UPLOAD_MB * 1024 * 1024,
    SEND_FILE_MAX_AGE_DEFAULT=timedelta(days=7),
)
if config.TRUST_PROXY:
    # Render / Railway / Fly put exactly one proxy in front of the app.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

app.teardown_appcontext(release_request_connections)


# =========================================================
# ACCOUNT-BASED LICENSING
# =========================================================

def generate_business_license():
    """Create a readable, high-entropy license identifier."""
    return "SB-" + "-".join(secrets.token_hex(2).upper() for _ in range(3))


# Public endpoints that do not require an authenticated business session.
PUBLIC_ENDPOINTS = {
    "home", "login", "sign_up", "forgot_password", "reset_password",
    "static", "service_worker", "health", "offline", "assetlinks", "favicon",
}
SUPER_ADMIN_ENDPOINTS = {
    # Platform administration only. Staff/user administration belongs to each
    # Business Owner account and is deliberately not exposed to Super Admin.
    "businesses", "add_business", "business_details", "edit_business",
    "toggle_business", "delete_business", "subscriptions", "toggle_subscription",
    "backup", "backup_download", "backup_restore", "audit_log",
}
BUSINESS_ADMIN_ENDPOINTS = {
    "users", "add_user", "user_details", "edit_user", "toggle_user", "delete_user",
    "backup", "backup_download", "backup_restore", "backup_export_excel", "audit_log", "settings",
    "payroll", "payroll_save", "payroll_transaction",
}
OWNER_ROLES = ("admin", "business_owner")


# =========================================================
# SMALL HELPERS
# =========================================================

def login_required():
    return "user_id" in session


def super_admin_required():
    return login_required() and session.get("role") == "super_admin"


def current_business_id(cur=None):
    """Return only the business bound to the authenticated account."""
    return session.get("business_id")


def to_money(value, default="0", allow_negative=False, maximum=Decimal("999999999999")):
    """Parse a user supplied amount safely (rejects NaN, Infinity and negatives)."""
    raw = default if value is None or str(value).strip() == "" else str(value).strip()
    try:
        amount = Decimal(raw)
    except (InvalidOperation, ValueError):
        raise ValueError("Please enter a valid amount.")
    if not amount.is_finite():
        raise ValueError("Please enter a valid amount.")
    if amount < 0 and not allow_negative:
        raise ValueError("Amounts cannot be negative.")
    if abs(amount) > maximum:
        raise ValueError("Amount is too large.")
    return amount.quantize(Decimal("0.01"))


def safe_float(value, default=0.0):
    """float() that refuses NaN/Infinity and negative values (returns ValueError)."""
    return float(to_money(value, str(default)))


def utc_now():
    """Naive UTC timestamp (matches TIMESTAMP WITHOUT TIME ZONE columns)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def sha256_hex(text):
    return hashlib.sha256(text.encode()).hexdigest()


def start_user_session(user_id, business_id, username, full_name, role, session_version):
    session.clear()
    session.permanent = True
    session["user_id"] = user_id
    session["business_id"] = business_id
    session["username"] = username
    session["full_name"] = full_name
    session["role"] = role
    session["sv"] = session_version


# =========================================================
# CSRF PROTECTION
# =========================================================

def _csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


app.jinja_env.globals["csrf_token"] = _csrf_token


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
        if request.path.startswith("/api/"):
            return {"status": "error", "message": "Security token expired. Refresh the page."}, 400
        return render_template("error.html", code=400,
                               title="Session security check failed",
                               message="Your security token expired. Refresh the page and try again."), 400
    return None


_CSRF_SNIPPET = (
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

_PWA_SNIPPET = (
    '<link rel="manifest" href="/static/manifest.webmanifest">'
    '<meta name="theme-color" content="#111827">'
    '<meta name="mobile-web-app-capable" content="yes">'
    '<meta name="apple-mobile-web-app-capable" content="yes">'
    '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">'
    '<link rel="icon" href="/favicon.ico" sizes="any">'
    '<link rel="icon" type="image/png" sizes="32x32" href="/static/icons/favicon-32.png">'
    '<link rel="apple-touch-icon" href="/static/icons/apple-touch-icon.png">'
    '<script>(function(){if("serviceWorker" in navigator){'
    'window.addEventListener("load",function(){'
    'navigator.serviceWorker.register("/sw.js").catch(function(err){console.warn("SmartBiz offline cache unavailable",err);});'
    '});}})();</script>'
)


@app.after_request
def inject_page_helpers(response):
    """Add CSRF token + PWA install metadata to every HTML page."""
    if response.mimetype != "text/html" or response.direct_passthrough:
        return response
    html = response.get_data(as_text=True)
    if "</head>" not in html:
        return response
    extra = ""
    if login_required():
        extra += '<meta name="csrf-token" content="' + _csrf_token() + '">' + _CSRF_SNIPPET
    if 'rel="manifest"' not in html:
        extra += _PWA_SNIPPET
    if extra:
        html = html.replace("</head>", extra + "</head>", 1)
    messages = get_flashed_messages(with_categories=True) if "</body>" in html else []
    if messages:
        html = html.replace("</body>", _toast_html(messages) + "</body>", 1)
    if extra or messages:
        response.set_data(html)
    return response


def _toast_html(messages):
    colors = {"error": "#7f1d1d", "success": "#14532d", "warning": "#78350f"}
    items = "".join(
        '<div role="status" style="margin-top:8px;padding:12px 16px;border-radius:12px;'
        'background:' + colors.get(cat, "#1e1b4b") + ';color:#fff;font:600 13px/1.5 system-ui,sans-serif;'
        'box-shadow:0 10px 30px rgba(0,0,0,.35);max-width:360px">' + str(escape(msg)) + "</div>"
        for cat, msg in messages
    )
    return ('<div id="sb-toasts" style="position:fixed;right:16px;bottom:16px;z-index:99999">' + items +
            '</div><script>setTimeout(function(){var t=document.getElementById("sb-toasts");'
            'if(t)t.remove();},6000);</script>')


# =========================================================
# SECURITY HEADERS
# =========================================================

_CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' data: https://fonts.gstatic.com",
    "img-src 'self' data: blob: https:",
    "connect-src 'self'",
    "worker-src 'self'",
    "manifest-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])


@app.after_request
def add_security_headers(response):
    headers = response.headers
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
    headers.setdefault("Content-Security-Policy", _CSP)
    if config.HTTPS:
        headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if login_required() and response.mimetype in ("text/html", "application/json"):
        # Business data must never be stored by shared/proxy caches.
        headers["Cache-Control"] = "no-store"
    return response


# =========================================================
# AUDIT LOG HELPER
# =========================================================

def log_action(action, target_type=None, target_id=None, details=None, conn=None):
    own_conn = conn is None
    try:
        if own_conn:
            conn = get_connection()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO audit_log
            (user_id, username, action, target_type, target_id, details, ip_address)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (
            session.get("user_id"), session.get("username"), action, target_type,
            target_id, details, (request.remote_addr or "")[:64] if request else None,
        ))
        conn.commit()
        cur.close()
    except Exception:
        log.exception("Audit log write failed")
    finally:
        if own_conn and conn is not None:
            conn.close()


# =========================================================
# CENTRAL AUTHORIZATION
# =========================================================

def _account_state(cur, user_id):
    cur.execute("""
        SELECT u.status, u.session_version, u.role, u.business_id, u.full_name,
               b.status, s.status, s.end_date, l.status
        FROM users u
        LEFT JOIN businesses b ON b.business_id = u.business_id
        LEFT JOIN subscriptions s ON s.business_id = u.business_id
        LEFT JOIN business_licenses l ON l.business_id = u.business_id
        WHERE u.user_id = %s
    """, (user_id,))
    return cur.fetchone()


def _deny(message, status):
    if request.path.startswith("/api/"):
        return {"status": "error", "message": message}, status
    return render_template("error.html", code=status, title="Access denied", message=message), status


@app.before_request
def enforce_account_access():
    """Backend authorization, session revocation and subscription checks."""
    endpoint = request.endpoint
    if endpoint in PUBLIC_ENDPOINTS or endpoint is None:
        return None
    if not login_required():
        if request.path.startswith("/api/"):
            return {"status": "error", "message": "Authentication required"}, 401
        return redirect("/login")

    try:
        conn = get_connection()
        cur = conn.cursor()
        try:
            state = _account_state(cur, session["user_id"])
        finally:
            cur.close()
            conn.close()
    except Exception:
        log.exception("Account access check failed")
        return _deny("SmartBiz could not verify your account right now. Please try again shortly.", 503)

    # Deleted / deactivated user, changed password or changed role -> sign out.
    if (not state or state[0] != "active" or state[1] != session.get("sv")
            or state[3] != session.get("business_id")):
        session.clear()
        if request.path.startswith("/api/"):
            return {"status": "error", "message": "Session expired. Please sign in again."}, 401
        return redirect("/login?expired=1")

    (_status, _sv, role, business_id, full_name,
     business_status, sub_status, sub_end, license_status) = state
    session["role"] = role          # role changes apply immediately
    session["full_name"] = full_name

    if role == "super_admin":
        allowed = SUPER_ADMIN_ENDPOINTS | {"dashboard", "logout"}
        if endpoint not in allowed:
            return _deny("This module belongs to a Business Owner account.", 403)
        return None

    if endpoint in SUPER_ADMIN_ENDPOINTS and endpoint not in BUSINESS_ADMIN_ENDPOINTS:
        return _deny("Super Admin only.", 403)
    if not business_id:
        session.clear()
        return redirect("/login")
    if endpoint in BUSINESS_ADMIN_ENDPOINTS and role not in OWNER_ROLES:
        return _deny("Business Owner permission required.", 403)
    if endpoint == "logout":
        return None
    if business_status != "active":
        return _deny("This business account is inactive. Please contact SmartBiz support.", 403)
    if sub_status != "active" or (sub_end is not None and sub_end < datetime.now().date()):
        return _deny("Your SmartBiz subscription has expired or is inactive. Please contact the Super Admin.", 402)
    if license_status != "active":
        return _deny("Your SmartBiz business license is inactive. Please contact the Super Admin.", 403)
    return None


# =========================================================
# ERROR PAGES
# =========================================================

@app.errorhandler(404)
def not_found(_error):
    if request.path.startswith("/api/"):
        return {"status": "error", "message": "Not found"}, 404
    return render_template("error.html", code=404, title="Page not found",
                           message="The page you are looking for does not exist."), 404


@app.errorhandler(413)
def too_large(_error):
    return render_template("error.html", code=413, title="File too large",
                           message=f"Uploads are limited to {config.MAX_UPLOAD_MB} MB."), 413


@app.errorhandler(500)
def server_error(_error):
    if request.path.startswith("/api/"):
        return {"status": "error", "message": "Something went wrong. Please try again."}, 500
    return render_template("error.html", code=500, title="Something went wrong",
                           message="The error has been logged. Please try again."), 500


# =========================================================
# PWA + HEALTH
# =========================================================

@app.route("/sw.js")
def service_worker():
    """Serve the worker at the origin root so it can control the whole app."""
    response = app.send_static_file("sw.js")
    response.headers["Service-Worker-Allowed"] = "/"
    response.headers["Cache-Control"] = "no-cache"
    return response


@app.route("/.well-known/assetlinks.json")
def assetlinks():
    """Digital Asset Links so the Android (TWA) app opens without a browser bar."""
    if not config.ANDROID_PACKAGE or not config.ANDROID_SHA256:
        return [], 200
    return [{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {"namespace": "android_app", "package_name": config.ANDROID_PACKAGE,
                   "sha256_cert_fingerprints": config.ANDROID_SHA256},
    }], 200


@app.route("/favicon.ico")
def favicon():
    return app.send_static_file("favicon.ico")


@app.route("/offline")
def offline():
    return render_template("offline.html")


@app.route("/health")
def health():
    """Lightweight platform health check including PostgreSQL connectivity."""
    try:
        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            cur.close()
        finally:
            conn.close()
        return {"status": "ok", "database": "ok"}, 200
    except Exception:
        log.exception("Health check failed")
        return {"status": "degraded", "database": "unavailable"}, 503
