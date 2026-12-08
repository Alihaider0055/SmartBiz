SMARTBIZ DATABASE SETUP AND MIGRATION
=====================================

Database: smartBiz
Engine: PostgreSQL
Administration tool: pgAdmin 4

SAFE MIGRATION ORDER
--------------------
1. Stop the Flask application.
2. In pgAdmin, back up the existing smartBiz database before changes.
3. Connect Query Tool to the existing smartBiz database.
4. Run database/smartbiz_complete_schema.sql.
5. Run database/production_upgrade.sql.
6. Check that both scripts complete without SQL errors.
7. Start SmartBiz only after both scripts complete.

Do not drop/recreate the database to apply an update. The scripts are intended
to add missing tables/columns and preserve existing data. Existing data quality
issues such as duplicate usernames/emails may prevent optional unique indexes
from being created. Review such data before resolving any SQL warning/error.

VERIFY THE MAIN TABLES
----------------------
Run this in pgAdmin:
SELECT table_name
FROM information_schema.tables
WHERE table_schema='public' AND table_type='BASE TABLE'
ORDER BY table_name;

Verify every business has a subscription and account-bound license:
SELECT b.business_id, b.business_name,
       s.plan, s.status AS subscription_status,
       l.license_number, l.status AS license_status
FROM businesses b
LEFT JOIN subscriptions s ON s.business_id=b.business_id
LEFT JOIN business_licenses l ON l.business_id=b.business_id
ORDER BY b.business_id;

Any missing subscription/license must be reviewed before owner login. Never
manually copy another business_id into a user's session or account record.
