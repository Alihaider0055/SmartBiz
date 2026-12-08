SMARTBIZ - PROJECT PACKAGE
==========================

This package updates the supplied Flask + PostgreSQL SmartBiz application.
It preserves the existing Business Owner operational modules and the current
frontend templates/styles while adding tenant registration, account-based
licensing, subscription enforcement, role checks, CSRF protection, and secure
backup/restore utilities.

IMPORTANT PROJECT MODEL
-----------------------
- One SmartBiz platform can serve many separate customer businesses.
- Each Business Owner account is linked to one business only.
- Staff accounts belong to that same business.
- Super Admin manages platform businesses, subscriptions/licenses, audit logs,
  and full platform backups. Super Admin does not operate customer sales,
  stock, purchases, expenses, or staff-management screens.
- Each Business Owner manages only their own business data.
- The license is linked to business_id, not to a laptop or mobile device.
- Laptop/mobile synchronization requires deployment to one central server and
  one central PostgreSQL database. Localhost development does not provide
  internet access to other devices.

LOCAL SETUP (WINDOWS / POWERSHELL)
----------------------------------
1. Extract the ZIP into a normal folder, for example C:\Smart Biz.
2. Install Python 3.12+ and PostgreSQL. Keep the existing database if you have
   customer/business data. Do not delete it or create an empty replacement.
3. Copy `.env.example` to `.env` in the project root and replace the PostgreSQL
   password, Flask secret and backup encryption key with your own values. The
   application loads this file for local development. Do not share `.env`.
4. Open pgAdmin and select the existing smartBiz database.
5. Before any schema change, create a backup in pgAdmin:
   right-click smartBiz > Backup > choose a safe file location.
6. Open Query Tool and run these SQL files in order:
   a) database/smartbiz_complete_schema.sql
   b) database/production_upgrade.sql
   The scripts are additive and do not intentionally drop existing records.
   If pgAdmin reports a schema/type error, stop and keep the error text. Do not
   delete tables or reset the database to get past it.
7. Open PowerShell in the project folder and create a virtual environment:
   py -m venv venv
   .\venv\Scripts\Activate.ps1
   python -m pip install --upgrade pip
   python -m pip install -r requirements.txt
8. Configure your local PostgreSQL connection in PowerShell if you prefer shell
   variables over the `.env` file. The defaults are
   compatible with the supplied development setup; override them if needed:
   $env:SMARTBIZ_DB_HOST = "127.0.0.1"
   $env:SMARTBIZ_DB_PORT = "5432"
   $env:SMARTBIZ_DB_NAME = "smartBiz"
   $env:SMARTBIZ_DB_USER = "postgres"
   $env:SMARTBIZ_DB_PASSWORD = "YOUR_POSTGRES_PASSWORD"
9. Generate a private Flask secret and a backup encryption key if you have not
   already set them in `.env`:
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   Set the generated values in PowerShell:
   $env:SMARTBIZ_SECRET_KEY = "YOUR_LONG_RANDOM_SECRET"
   $env:SMARTBIZ_BACKUP_ENCRYPTION_KEY = "YOUR_FERNET_KEY"
   Keep both keys private. Keep a separate protected copy of the backup key.
10. Create or reset your Super Admin account:
   python create_super_admin.py
   This is a terminal-only setup. The password is not hard-coded in the app.
11. Start SmartBiz:
    python smartBiz.py
12. Open http://127.0.0.1:5000 in your browser.

The ZIP intentionally does not include a working venv. Create a fresh venv on
this computer using the commands above. Do not copy a Windows venv to Linux or
another computer.

BUSINESS REGISTRATION AND LICENSE
---------------------------------
- New customer registration creates a separate business and its first Owner
  account. The database binds the account to that business.
- A 14-day trial and unique account-bound license number are created.
- Super Admin can assign/renew monthly, yearly, lifetime, or trial plans.
- Subscription/license/business status is checked on authenticated requests.
- No payment gateway is falsely represented as integrated. Until a gateway is
  configured, payment is verified externally and Super Admin activates/renews
  the subscription in SmartBiz.

BACKUP AND RESTORE
------------------
- Business Owner backup: encrypted business-only JSON export. Restore accepts
  only a backup whose business_id matches the currently logged-in business.
- Super Admin backup: encrypted native PostgreSQL custom-format dump using
  pg_dump. This includes the whole platform database.
- Full platform restore is intentionally a database-administrator operation,
  not a destructive web-dashboard button.
- Daily automated full backups are run by scripts/backup_database.py. Configure
  Windows Task Scheduler locally or cron on the future host. The script keeps
  30 days by default and supports an optional rclone off-site destination.
- The encryption key must be retained separately. If it is lost, encrypted
  backups cannot be decrypted.
- Always test a restore on a separate database before relying on a backup.

LOCAL DAILY BACKUP (WINDOWS TASK SCHEDULER)
-------------------------------------------
Program: C:\Smart Biz\venv\Scripts\python.exe
Arguments: C:\Smart Biz\scripts\backup_database.py
Start in: C:\Smart Biz
Configure the task to run daily. Ensure the Task Scheduler process receives
SMARTBIZ_DB_PASSWORD and SMARTBIZ_BACKUP_ENCRYPTION_KEY environment variables.
For reliability, use a dedicated server/host rather than a laptop that may be
turned off. Off-site storage is strongly recommended for real deployment.

DEPLOYMENT LATER
----------------
Before public launch you must configure a hosting provider, HTTPS/domain,
production secret values, a least-privilege PostgreSQL application user,
restricted database networking, email delivery, automated off-site backup,
restore drills, monitoring, and the selected payment gateway/webhook secrets.
The included Dockerfile and Procfile are deployment starting points, not proof
that a live server or payment provider has been configured.

TESTING LIMITS
--------------
The source can be syntax-checked without a database, but real database behavior
must be verified against your own PostgreSQL instance. Test at least two
separate Business Owner accounts to confirm tenant isolation, plus Super Admin
permissions, subscriptions, license deactivation, sales/stock workflows,
backup download, business restore, and a full database restore rehearsal.
Do not describe the system as production-ready until those checks pass.
