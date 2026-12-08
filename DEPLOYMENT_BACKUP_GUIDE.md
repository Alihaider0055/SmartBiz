# SmartBiz database, deployment and recovery guide

## Current development mode

The app can run locally on Windows with PostgreSQL and pgAdmin. `127.0.0.1`
means this computer only. Mobile/laptop synchronization over the internet is
provided only after deploying the Flask app and PostgreSQL to a central host.
The application already uses a shared database connection configuration and
business-scoped records, but no hosting account, domain, DNS, HTTPS certificate,
cloud storage bucket, or payment gateway is provisioned by this ZIP.

## Database upgrade

1. Stop SmartBiz and take a full pgAdmin backup of the existing `smartBiz` DB.
2. Run `database/smartbiz_complete_schema.sql` in pgAdmin.
3. Run `database/production_upgrade.sql` in pgAdmin.
4. Verify each business has one subscription and one business license.
5. Do not drop or recreate the existing database to apply this migration.

## Environment secrets

Generate a Flask secret and Fernet backup key:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Set `SMARTBIZ_SECRET_KEY`, `SMARTBIZ_DB_PASSWORD`, and
`SMARTBIZ_BACKUP_ENCRYPTION_KEY`. Never commit real values. Retain the backup
key separately in a protected recovery location. Loss of the key means backups
cannot be decrypted.

Production additionally requires `SMARTBIZ_ENV=production`; startup then fails
closed if the Flask secret or DB password is missing. Set `SMARTBIZ_HTTPS=1`
only after HTTPS is active at the reverse proxy.

## Account and subscription model

- A platform can contain multiple separate businesses.
- Each owner account is linked to one business; staff accounts are scoped to it.
- Licenses are attached to `business_id`, not machine hardware.
- Registration creates a 14-day trial and unique license number.
- Until a payment gateway is configured, Super Admin verifies payment outside
  SmartBiz and assigns/renews a plan in the Subscriptions screen.
- Backend checks business, subscription and license status. Hiding a link in
  the frontend is not the only access control.

## Backup levels

### Super Admin: full platform backup

The `/backup/download` endpoint invokes PostgreSQL `pg_dump -Fc`, encrypts the
result using Fernet, and downloads a `.dump.enc` file. It includes the entire
PostgreSQL database. `pg_dump` must be installed on the application host and
`SMARTBIZ_DB_PASSWORD` plus `SMARTBIZ_BACKUP_ENCRYPTION_KEY` must be configured.

A full restore is deliberately performed by a database administrator on a
trusted recovery host, not from a destructive web button. Decrypt the file,
then use `pg_restore` after stopping writes and taking a safety backup.

### Business Owner: business-only backup

The owner backup exports allowlisted operational tables for the current
`business_id`, encrypts the JSON, and names it `.json.enc`. Restore checks the
embedded business ID against the authenticated session and restores only the
same tenant. The restore runs in one transaction and rolls back on failure.
It intentionally excludes users/passwords, license, subscription and global
platform records.

## Automatic daily platform backups

Install PostgreSQL client tools and Python requirements. Set DB credentials,
backup directory and encryption key, then run:

```powershell
python scripts/backup_database.py
```

The script uses `pg_dump -Fc`, encrypts the dump, keeps 30 days by default, and
can copy encrypted files to a private rclone remote using
`SMARTBIZ_RCLONE_REMOTE`. Configure Windows Task Scheduler locally or cron on a
Linux host to run it daily. A laptop that is turned off is not a reliable
production backup host. Off-site storage, access restrictions and storage-side
retention/versioning must be configured separately.

Linux cron example:

```cron
30 2 * * * cd /opt/smartbiz && /opt/smartbiz/venv/bin/python scripts/backup_database.py >> /var/log/smartbiz-backup.log 2>&1
```

## Full platform restore example

On a trusted recovery machine, decrypt using the same Fernet key:

```python
from cryptography.fernet import Fernet
from pathlib import Path
key = Fernet(Path("backup-key.txt").read_bytes().strip())
Path("smartbiz.dump").write_bytes(key.decrypt(Path("smartbiz.dump.enc").read_bytes()))
```

Then restore only after verifying the target database and taking a safety copy:

```bash
pg_restore --clean --if-exists --no-owner -h DB_HOST -U DB_USER -d smartBiz smartbiz.dump
```

Test restore regularly on a separate database. A backup job that has never had
a successful restore rehearsal is not a proven recovery plan.

## Public launch checklist

- Deploy Flask behind HTTPS and a production WSGI server such as Gunicorn.
- Use a least-privilege PostgreSQL app user; do not use the `postgres` superuser.
- Do not expose PostgreSQL directly to the public internet.
- Configure domain, DNS, firewall, secure environment secrets and monitoring.
- Configure daily encrypted off-site backups and alerting for failed jobs.
- Rehearse business-level and full-platform restore on separate databases.
- Configure SMTP for password reset.
- Integrate a real payment provider only with merchant credentials and verified
  signed webhooks. Do not activate subscriptions from an unverified browser
  redirect or client-side success message.
- Complete end-to-end tests with at least two tenants and all roles.
