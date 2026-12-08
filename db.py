"""Shared PostgreSQL connection settings for SmartBiz."""
import os
import psycopg2

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    # Environment variables may also be supplied directly by the shell/host.
    pass


def get_connection():
    """Open PostgreSQL using environment-based configuration.

    For local development the legacy password default is retained so an
    existing developer setup is not unexpectedly disconnected. Production
    deployments MUST set SMARTBIZ_DB_PASSWORD explicitly.
    """
    production = os.getenv("SMARTBIZ_ENV", "development").lower() == "production"
    password = os.getenv("SMARTBIZ_DB_PASSWORD")
    if production and not password:
        raise RuntimeError("SMARTBIZ_DB_PASSWORD must be configured in production.")
    if not password:
        password = "1234"
    return psycopg2.connect(
        host=os.getenv("SMARTBIZ_DB_HOST", "localhost"),
        port=os.getenv("SMARTBIZ_DB_PORT", "5432"),
        database=os.getenv("SMARTBIZ_DB_NAME", "smartBiz"),
        user=os.getenv("SMARTBIZ_DB_USER", "postgres"),
        password=password,
        connect_timeout=8,
        application_name="SmartBiz",
    )
