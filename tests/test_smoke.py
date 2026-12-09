"""End-to-end smoke tests: every page renders and the core business flows work."""
from conftest import signup_and_login


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.get_json()["database"] == "ok"


def test_public_pages(client):
    for path in ("/login", "/sign-up", "/forgot-password", "/offline", "/sw.js"):
        assert client.get(path).status_code == 200, path
    assert client.get("/dashboard").status_code == 302
    assert client.get("/api/products/search?q=a").status_code == 401


def test_security_headers(client):
    r = client.get("/login")
    for header in ("Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options"):
        assert header in r.headers


BUSINESS_PAGES = [
    "/dashboard", "/products", "/stock", "/sales", "/purchases", "/expenses", "/reports",
    "/ledger", "/supplier-ledger", "/stock-alert", "/audit-log", "/refund", "/backup",
    "/daily-summary", "/profit-loss", "/settings", "/users", "/payroll", "/customers",
    "/barcode-print", "/api/products/search?q=a", "/api/products/top",
]


def test_every_business_page_renders(client):
    signup_and_login(client)
    for path in BUSINESS_PAGES:
        r = client.get(path)
        assert r.status_code == 200, (path, r.status_code, r.get_data(as_text=True)[:300])
