"""Follow every internal link on every page: no page may crash (HTTP 500)."""
import re
from urllib.parse import urljoin, urlparse

from conftest import csrf_from, signup_and_login

LINK = re.compile(r'href="([^"#]+)"')


def crawl(client, start="/dashboard", limit=250):
    seen, queue, failures = set(), [start], []
    while queue and len(seen) < limit:
        path = queue.pop(0)
        if path in seen or path.startswith(("/logout", "/static", "/backup/download", "/backup/export")):
            continue
        seen.add(path)
        r = client.get(path)
        if r.status_code >= 500:
            failures.append((path, r.status_code))
        if r.mimetype == "text/html":
            for href in LINK.findall(r.get_data(as_text=True)):
                url = urlparse(urljoin("http://x" + path, href))
                if url.netloc == "x":
                    queue.append(url.path + ("?" + url.query if url.query else ""))
    return seen, failures


def test_owner_can_open_every_linked_page(client):
    signup_and_login(client)
    token = csrf_from(client)
    client.post("/products/add", data={"product_name": "Crawl item", "sale_price": "5", "purchase_price": "2",
                                       "stock_quantity": "3", "csrf_token": token})
    pid = int(re.search(r"/products/details/(\d+)", client.get("/products").get_data(as_text=True)).group(1))
    client.post("/api/sales/create", json={"items": [{"product_id": pid, "quantity": 1}], "paid_amount": 1,
                                           "customer_name": "C", "customer_phone": "0300"},
                headers={"X-CSRF-Token": token})
    seen, failures = crawl(client)
    assert len(seen) > 25
    assert not failures, failures
