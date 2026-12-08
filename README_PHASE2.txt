SMARTBIZ CURRENT ARCHITECTURE
=============================

This package is a multi-tenant SmartBiz platform. Each Business Owner account
is tied to one business; staff are tied to the same business. Different
businesses are isolated by business_id.

Super Admin manages business accounts, subscriptions/licenses, platform audit
logs and full database backups. Business Owners retain the existing day-to-day
modules and their own staff/backup management.

The license is account-bound, not machine-bound. The same business account can
be used on laptop and mobile once the app is deployed to a centralized server.

See README.txt for local setup and DEPLOYMENT_BACKUP_GUIDE.md for backup,
recovery and future hosting configuration.
