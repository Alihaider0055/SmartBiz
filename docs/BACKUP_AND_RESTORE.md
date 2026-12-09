# Backup and restore

SmartBiz protects data in three layers. Use all three for real businesses.

| Layer | Who | What | Where it is stored |
| --- | --- | --- | --- |
| 1. Business backup | Each business owner | Encrypted file of that business's records | Owner downloads it (**Backup** page) |
| 2. Excel copy | Each business owner | Readable CSV files (open in Excel / Google Sheets) | Owner downloads it (**Backup** page) |
| 3. Nightly full backup | Platform owner (you) | Encrypted `pg_dump` of the whole database | GitHub Actions artifacts, 30 days |

Neon also keeps a short point-in-time history of the database, so a very recent mistake can be
undone from the Neon console's restore page.

> **The encryption key is everything.** All backup files are encrypted with
> `SMARTBIZ_BACKUP_ENCRYPTION_KEY`. Keep a copy outside Render and GitHub. If you change
> the key, old backups need the old key.

---

## 1. Business backup (in the app)

**Backup → Download My Business Backup** gives `smartbiz_business_<id>_backup_<date>.json.enc`.

Restore: **Backup → Restore Business Backup**, choose the file, tick the confirmation, submit.

- Only the owner of the *same* business can restore it.
- The restore runs in one database transaction: if anything is wrong, nothing changes.
- It replaces the current products, sales, purchases, customers, expenses, ledgers,
  refunds, payroll and settings of that business. Download a fresh backup first.

## 2. Excel copy

**Backup → Download Excel Copy (CSV)** gives a ZIP with one CSV per table
(`products.csv`, `sales.csv`, …). It is for reading, accounting and auditing.
It is **not encrypted**, so store it privately.

## 3. Nightly full-database backup (GitHub Actions)

Set up once (see [DEPLOY_FREE.md](DEPLOY_FREE.md), step 6). Every night at 02:17 PKT the
workflow `.github/workflows/backup.yml` creates `smartbiz_<date>.dump.enc`.

Download: GitHub → **Actions → Nightly database backup** → latest run → **Artifacts**.

Run a backup manually any time: **Actions → Nightly database backup → Run workflow**,
or from your computer (needs PostgreSQL 17 client tools):

```bash
python manage.py backup backups
```

### Restore a full backup (disaster recovery)

1. Create a new empty database (e.g. a new Neon branch or project) — never restore over
   the only copy of your data.
2. Decrypt the file:
   ```bash
   set SMARTBIZ_BACKUP_ENCRYPTION_KEY=your-key      # Linux/macOS: export ...
   python manage.py decrypt smartbiz_20261209_211700.dump.enc restore.dump
   ```
3. Restore it:
   ```bash
   pg_restore --no-owner --dbname "postgresql://...new-database...?sslmode=require" restore.dump
   ```
4. Point Render's `SMARTBIZ_DATABASE_URL` at the new database and redeploy.
5. Open `/health` and sign in to check the data.

## Test your backups

A backup you have never restored is only a hope. Once a month: download the latest
artifact, restore it into a temporary Neon branch, sign in and check a few recent sales.
