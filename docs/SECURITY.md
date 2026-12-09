# Security overview

| Threat | Control | Where |
| --- | --- | --- |
| SQL injection | Parameterized queries only; table names in dynamic SQL come from fixed allowlists | all routes |
| One business reading another's data | Every query is scoped by the session's `business_id`; checked by `tests/test_flows.py::test_tenant_isolation` | routes, tests |
| CSRF | Per-session token required on every authenticated POST and `fetch` call | `core.validate_csrf_token` |
| Password guessing | 5 failures per account / 30 per IP in 15 min → temporary lock (shared across workers in PostgreSQL) | `security.py`, `auth.login` |
| Weak passwords | Min. 10 chars, letters + numbers, common-password and username checks | `security.password_problem` |
| User enumeration | Same message and timing for unknown users; "inactive" only shown after correct password; reset page always gives the same answer | `auth.py` |
| Stolen / stale sessions | `session_version` checked on every request: deactivation, deletion, role change and password change sign the user out everywhere | `core.enforce_account_access` |
| Reset-link poisoning | Links built from `SMARTBIZ_BASE_URL`, never from the request Host header; tokens hashed, single use, 30 min | `auth.forgot_password` |
| Spam sign-ups | Per-IP sign-up limit | `auth.sign_up` |
| XSS | Jinja auto-escaping, DOM built with `textContent`, Content-Security-Policy | templates, `core.add_security_headers` |
| Clickjacking | `X-Frame-Options: DENY`, `frame-ancestors 'none'` | `core.add_security_headers` |
| Traffic interception | HSTS, `Secure`/`HttpOnly`/`SameSite` cookies, `sslmode=require` to the database | `core.py`, `db.py` |
| Cached business data | `Cache-Control: no-store` on authenticated pages and APIs | `core.add_security_headers` |
| Secret leakage | Secrets only in environment variables; `.env`, dumps and backups are git-ignored; production refuses unsafe defaults | `config.validate`, `.gitignore` |
| Information leakage | Friendly error pages; details only in server logs | `core` error handlers |
| Backup theft | Backups encrypted (Fernet, AES-128-CBC + HMAC); restore only into the same business | `routes/backup.py` |
| Container escape impact | Image runs as an unprivileged user | `Dockerfile` |

## Reporting a vulnerability

Please e-mail the maintainer instead of opening a public issue.

## Operator checklist

- [ ] Keep `SMARTBIZ_BACKUP_ENCRYPTION_KEY` in a password manager
- [ ] Never share the Super Admin password; create it only with `python manage.py create-superadmin`
- [ ] Enable GitHub two-factor authentication (it protects your deploys)
- [ ] Rotate the Neon password if it was ever pasted somewhere public
- [ ] Review **Audit Log** regularly
