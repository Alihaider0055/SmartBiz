SMARTBIZ BACKUP AND RESTORE
===========================

The current backup implementation has two distinct paths:

1. Super Admin: encrypted full PostgreSQL custom-format dump using pg_dump.
2. Business Owner: encrypted export scoped to the authenticated business_id.
   The restore endpoint validates that the uploaded backup belongs to the same
   business and performs replacement inside a single database transaction.

A full platform restore is intentionally performed by a database administrator
using pg_restore, not through a web dashboard button. For automatic daily full
backups, schedule scripts/backup_database.py and configure encrypted off-site
storage. See DEPLOYMENT_BACKUP_GUIDE.md.

The backup encryption key must be retained separately. Always test restores on
an isolated database before relying on a backup.
