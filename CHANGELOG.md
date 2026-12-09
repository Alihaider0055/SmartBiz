# Changelog

## 2.0.0 — 2026-12-09

Production-ready release.

### Added
- Complete idempotent database schema (`database/schema.sql`) applied automatically on start
- Pooled, self-healing PostgreSQL connections; `SMARTBIZ_DATABASE_URL` support (Neon/Supabase)
- Brute-force protection for login, sign-up and password reset
- Immediate session revocation on deactivate / delete / role or password change
- Security headers (CSP, HSTS, frame protection), friendly error pages, structured logging
- Customers list page (was missing), success / error messages across the app
- Excel (CSV) export of business data; nightly encrypted full backup via GitHub Actions
- `manage.py` CLI: init-db, create-superadmin, backup, decrypt, generate-keys
- PWA: offline page, maskable icon, app shortcuts; Android TWA asset links
- End-to-end test suite (real PostgreSQL) and CI workflow
- Docs: free deployment, backup & restore, mobile app, security

### Fixed
- Business owner editing their own profile was demoted to "staff" and lost access
- Manual (non-catalog) POS items were charged but never saved as sale lines
- Negative prices, `NaN` and `Infinity` were accepted as amounts
- Two simultaneous refunds of the same sale could exceed the sold quantity
- Deleting a product with sales history failed silently (now deactivated instead)
- Duplicate SKU/barcode inside one business was allowed
- Password reset link used the request Host header; reset did not sign out other devices
- Internal error details (pg_dump output, exceptions) were shown to users
- `pg_dump` version mismatch with PostgreSQL 17 servers broke platform backups
- Container ran as root on a hard-coded port

### Changed
- Code split from one 4,300-line file into the `smartbiz/` package (one module per feature)
- Minimum password length 10 with letters and numbers
- Dependencies pinned
