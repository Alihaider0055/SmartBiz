"""SmartBiz command line tools.

Usage:
    python manage.py init-db            Create / upgrade all database tables
    python manage.py create-superadmin  Create or reset the platform Super Admin
    python manage.py backup [folder]    Encrypted full database backup (needs pg_dump)
    python manage.py decrypt FILE OUT   Decrypt a backup file (for pg_restore)
    python manage.py generate-keys      Print new SECRET_KEY and backup encryption key
"""
import os
import sys
from getpass import getpass
from pathlib import Path

os.environ.setdefault("SMARTBIZ_AUTO_MIGRATE", "0")


def init_db():
    from smartbiz.migrations import apply_schema

    warnings = apply_schema()
    print("Database schema is up to date.")
    for w in warnings:
        print("  warning:", w)


def create_superadmin():
    from werkzeug.security import generate_password_hash

    from smartbiz.db import get_connection
    from smartbiz.migrations import apply_schema
    from smartbiz.security import password_problem

    apply_schema()
    print("SmartBiz Super Admin Setup\n--------------------------")
    username = input("Super Admin username [superadmin]: ").strip() or "superadmin"
    full_name = input("Full name [Super Admin]: ").strip() or "Super Admin"
    email = input("Admin email address: ").strip().lower()
    password = getpass("New password: ")
    confirm = getpass("Confirm password: ")

    if not email or "@" not in email or "." not in email.rsplit("@", 1)[-1]:
        sys.exit("ERROR: Enter a valid email address.")
    if password != confirm:
        sys.exit("ERROR: Passwords do not match.")
    problem = password_problem(password, username, email)
    if problem:
        sys.exit("ERROR: " + problem)

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT user_id, role FROM users WHERE LOWER(username)=LOWER(%s)", (username,))
        existing = cur.fetchone()
        cur.execute("SELECT 1 FROM users WHERE LOWER(email)=LOWER(%s) AND LOWER(username)<>LOWER(%s)",
                    (email, username))
        if cur.fetchone():
            sys.exit("ERROR: That email address belongs to another account.")
        password_hash = generate_password_hash(password)
        if existing:
            if existing[1] != "super_admin":
                sys.exit("ERROR: That username belongs to a business account. Choose another username.")
            cur.execute("""
                UPDATE users SET email=%s, password_hash=%s, full_name=%s, status='active',
                       business_id=NULL, session_version=session_version+1
                WHERE user_id=%s
            """, (email, password_hash, full_name, existing[0]))
            action = "updated"
        else:
            cur.execute("""
                INSERT INTO users (business_id, username, email, password_hash, full_name, role, status)
                VALUES (NULL, %s, %s, %s, %s, 'super_admin', 'active')
            """, (username, email, password_hash, full_name))
            action = "created"
        conn.commit()
        print(f"SUCCESS: Super Admin account {action}. Sign in with '{username}' or '{email}'.")
    finally:
        cur.close()
        conn.close()


def backup(folder="backups"):
    sys.path.insert(0, str(Path(__file__).parent / "scripts"))
    import db_backup

    db_backup.backup(folder)


def decrypt(source, target):
    sys.path.insert(0, str(Path(__file__).parent / "scripts"))
    import db_backup

    db_backup.decrypt(source, target)


def generate_keys():
    import secrets

    from cryptography.fernet import Fernet

    print("SMARTBIZ_SECRET_KEY=" + secrets.token_urlsafe(48))
    print("SMARTBIZ_BACKUP_ENCRYPTION_KEY=" + Fernet.generate_key().decode())


COMMANDS = {
    "init-db": init_db,
    "create-superadmin": create_superadmin,
    "backup": backup,
    "decrypt": decrypt,
    "generate-keys": generate_keys,
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(__doc__)
        sys.exit(1)
    COMMANDS[sys.argv[1]](*sys.argv[2:])
