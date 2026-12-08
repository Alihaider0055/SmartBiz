"""Create or securely reset the SmartBiz Super Admin account.

Run from the Smart Biz project directory:
    python create_super_admin.py

This script prompts for the email address and password. It does not use a
public web route or a hard-coded default password.
"""
from getpass import getpass

from werkzeug.security import generate_password_hash
from db import get_connection


def main():
    print("SmartBiz Super Admin Setup")
    print("--------------------------")
    username = input("Super Admin username [superadmin]: ").strip() or "superadmin"
    full_name = input("Full name [Super Admin]: ").strip() or "Super Admin"
    email = input("Admin email address: ").strip().lower()
    password = getpass("New password (minimum 12 characters): ")
    confirm = getpass("Confirm password: ")

    if not email or "@" not in email or "." not in email.rsplit("@", 1)[-1]:
        print("ERROR: Enter a valid email address.")
        return
    if len(password) < 12:
        print("ERROR: Password must contain at least 12 characters.")
        return
    if password != confirm:
        print("ERROR: Passwords do not match.")
        return

    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'users'
              AND column_name = 'email'
        """)
        if not cur.fetchone():
            raise RuntimeError(
                "The users.email column is missing. Run "
                "database/smartbiz_complete_schema.sql in pgAdmin first."
            )

        cur.execute("""
            SELECT user_id, role
            FROM users
            WHERE LOWER(username) = LOWER(%s)
            LIMIT 1
        """, (username,))
        existing = cur.fetchone()

        cur.execute("""
            SELECT user_id
            FROM users
            WHERE LOWER(email) = LOWER(%s)
              AND LOWER(username) <> LOWER(%s)
            LIMIT 1
        """, (email, username))
        if cur.fetchone():
            raise RuntimeError("That email address is already assigned to another account.")

        password_hash = generate_password_hash(password)
        if existing:
            user_id, current_role = existing
            if current_role != "super_admin":
                raise RuntimeError(
                    "The selected username already belongs to a non-Super-Admin account. "
                    "Choose another username."
                )
            cur.execute("""
                UPDATE users
                SET email = %s,
                    password_hash = %s,
                    full_name = %s,
                    status = 'active',
                    business_id = NULL
                WHERE user_id = %s
            """, (email, password_hash, full_name, user_id))
            action = "updated"
        else:
            cur.execute("""
                INSERT INTO users
                    (business_id, username, email, password_hash,
                     full_name, role, status)
                VALUES (NULL, %s, %s, %s, %s, 'super_admin', 'active')
            """, (username, email, password_hash, full_name))
            action = "created"

        conn.commit()
        print("SUCCESS: Super Admin account " + action + ".")
        print("Username:", username)
        print("Email:", email)
        print("You can now sign in using either the username or email address.")
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("SETUP FAILED:", exc)
