# SmartBiz — POS & Business Management System

[![CI](https://github.com/Alihaider0055/SmartBiz/actions/workflows/ci.yml/badge.svg)](https://github.com/Alihaider0055/SmartBiz/actions/workflows/ci.yml)

SmartBiz is a multi-tenant point-of-sale and business management web app for
shops, pharmacies, restaurants and small businesses. Each business gets its
own isolated workspace: products and stock, sales with receipts, purchases,
customer and supplier ledgers, refunds, expenses, staff payroll, reports,
audit log and encrypted backups. It installs on phones as an app (PWA) and
can be published to the Google Play Store.

**Stack:** Python 3.12 · Flask 3 · PostgreSQL 16/17 · Gunicorn · Docker · PWA

---

## Features

| Area | What it does |
| --- | --- |
| POS & sales | Barcode/search cart, discounts, manual items, cash/card/bank/credit, partial payments, printable receipts |
| Inventory | Products, SKU/barcode (unique per business), stock alerts, add-stock, barcode label printing |
| Purchases | Supplier purchases update stock and cost; supplier ledger with payments |
| Customers | Customer list, auto-created on credit sales, customer ledger and payment collection |
| Refunds | Partial refunds per item, stock returned, receivable adjusted, over-refund protection |
| Finance | Expenses, staff salaries and advances, daily summary, profit & loss, reports |
| Accounts | Business owner + staff roles (manager, staff, cashier), Super Admin platform console, trial/subscription and license control |
| Data safety | Encrypted per-business backup & restore, Excel (CSV) export, automatic nightly full-database backup via GitHub Actions |
| Mobile | Installable PWA with offline page, app shortcuts, Android (TWA) support |

## Security

- Parameterized SQL everywhere; strict per-business (tenant) isolation, covered by tests
- CSRF protection on every authenticated form and API call
- Password hashing (scrypt), password policy, brute-force lockout per account and per IP
- Sessions are revoked immediately when a user is deactivated, deleted, changes role or password
- No user enumeration (same message and timing for unknown users); reset links use a fixed base URL
- Security headers: CSP, HSTS, X-Frame-Options, nosniff, Referrer-Policy, no-store for business data
- Secrets only from environment variables; production refuses to start with unsafe settings
- Container runs as a non-root user

Details: [docs/SECURITY.md](docs/SECURITY.md)

## Quick start (local)

```bash
git clone https://github.com/Alihaider0055/SmartBiz.git
cd SmartBiz
python -m venv venv
venv\Scripts\activate          # Windows   (Linux/macOS: source venv/bin/activate)
pip install -r requirements.txt

copy .env.example .env         # Linux/macOS: cp .env.example .env
python manage.py generate-keys # paste the two values into .env
# edit .env -> set your local PostgreSQL password

python manage.py init-db            # creates all tables (also runs automatically on start)
python manage.py create-superadmin  # optional: platform admin account
python run.py                       # open http://127.0.0.1:5000 and click "Create account"
```

## Deploy free (Render + Neon)

Step-by-step guide: **[docs/DEPLOY_FREE.md](docs/DEPLOY_FREE.md)**  (about 15 minutes, no credit card).

## Backups

- In the app: **Backup** page → encrypted backup, restore, and Excel copy
- Automatic: nightly encrypted full-database backup stored in GitHub Actions

Guide: [docs/BACKUP_AND_RESTORE.md](docs/BACKUP_AND_RESTORE.md)

## Mobile app

Install from the browser today, publish to Google Play later: [docs/MOBILE_APP.md](docs/MOBILE_APP.md)

## Project structure

```
smartbiz/
  __init__.py        app bootstrap (routes + automatic migrations)
  config.py          all settings from environment variables
  core.py            Flask app, auth/tenant guard, CSRF, security headers, errors
  db.py              pooled PostgreSQL connections (self-healing)
  security.py        password policy and rate limiting
  migrations.py      applies database/schema.sql safely on start
  routes/            one module per feature (auth, sales, products, ...)
database/schema.sql  complete, idempotent database schema
templates/ static/   UI, PWA manifest and service worker
scripts/db_backup.py stand-alone encrypted backup tool
tests/               end-to-end tests against a real PostgreSQL
manage.py            CLI: init-db, create-superadmin, backup, decrypt, generate-keys
```

## Running tests

```bash
pip install -r requirements-dev.txt
# needs a throw-away PostgreSQL database whose name contains "test"
set SMARTBIZ_DB_NAME=smartbiz_test & set SMARTBIZ_DB_PASSWORD=yourpassword
pytest
ruff check .
```

GitHub Actions runs the same tests on every push.

## Configuration

All settings are environment variables; see [.env.example](.env.example).
The important ones in production:

| Variable | Purpose |
| --- | --- |
| `SMARTBIZ_ENV` | `production` on the server |
| `SMARTBIZ_SECRET_KEY` | session signing key (Render generates it) |
| `SMARTBIZ_DATABASE_URL` | PostgreSQL connection string (Neon) |
| `SMARTBIZ_BACKUP_ENCRYPTION_KEY` | encrypts backups — keep a copy safe |
| `SMARTBIZ_BASE_URL` | public URL (auto-detected on Render) |
| `SMARTBIZ_SMTP_*` | optional, for password-reset e-mails |

## License

Copyright © the SmartBiz authors. All rights reserved unless a LICENSE file says otherwise.
