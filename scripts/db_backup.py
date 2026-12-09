"""Stand-alone encrypted PostgreSQL backup (no Flask import needed).

Used by GitHub Actions for automatic nightly backups and by
`python manage.py backup`.

Environment:
    SMARTBIZ_DATABASE_URL (or DATABASE_URL)  postgres connection string
    SMARTBIZ_BACKUP_ENCRYPTION_KEY           Fernet key (python manage.py generate-keys)

Usage:
    python scripts/db_backup.py backup  [output_folder]
    python scripts/db_backup.py decrypt <file.dump.enc> <output.dump>
"""
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet


def _fernet():
    key = os.getenv("SMARTBIZ_BACKUP_ENCRYPTION_KEY", "").strip()
    if not key:
        sys.exit("SMARTBIZ_BACKUP_ENCRYPTION_KEY is not set.")
    return Fernet(key.encode())


def _database_url():
    url = os.getenv("SMARTBIZ_DATABASE_URL") or os.getenv("DATABASE_URL")
    if url:
        # pg_dump needs a direct connection; Neon pooled hosts end in "-pooler".
        return url.replace("-pooler.", ".")
    host = os.getenv("SMARTBIZ_DB_HOST")
    if not host:
        sys.exit("Set SMARTBIZ_DATABASE_URL (or DATABASE_URL).")
    return ("postgresql://{u}:{p}@{h}:{port}/{d}?sslmode={s}".format(
        u=os.getenv("SMARTBIZ_DB_USER", "postgres"), p=os.getenv("SMARTBIZ_DB_PASSWORD", ""), h=host,
        port=os.getenv("SMARTBIZ_DB_PORT", "5432"), d=os.getenv("SMARTBIZ_DB_NAME", "smartBiz"),
        s=os.getenv("SMARTBIZ_DB_SSLMODE", "require")))


def backup(folder="backups"):
    out_dir = Path(folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    raw = out_dir / f"smartbiz_{stamp}.dump"
    env = os.environ.copy()
    env["PGCONNECT_TIMEOUT"] = "30"
    # Runs on a private machine / CI runner, so passing the URL is safe here.
    result = subprocess.run(["pg_dump", "-Fc", "--no-owner", "--dbname", _database_url(), "-f", str(raw)],
                            env=env, capture_output=True, text=True)
    if result.returncode != 0:
        raw.unlink(missing_ok=True)
        sys.exit("pg_dump failed:\n" + result.stderr)
    fernet = _fernet()
    encrypted = out_dir / (raw.name + ".enc")
    encrypted.write_bytes(fernet.encrypt(raw.read_bytes()))
    raw.unlink()
    # Verify the file can be decrypted before reporting success.
    fernet.decrypt(encrypted.read_bytes())
    print(f"Encrypted backup written: {encrypted} ({encrypted.stat().st_size:,} bytes)")
    return encrypted


def decrypt(source, target):
    Path(target).write_bytes(_fernet().decrypt(Path(source).read_bytes()))
    print(f"Decrypted to {target}")
    print(f"Restore with: pg_restore --clean --if-exists --no-owner --dbname \"$DATABASE_URL\" {target}")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("backup", "decrypt"):
        print(__doc__)
        sys.exit(1)
    {"backup": backup, "decrypt": decrypt}[sys.argv[1]](*sys.argv[2:])
