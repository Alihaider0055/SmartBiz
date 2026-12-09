"""SmartBiz - multi-tenant POS & business management system."""
import logging

from . import config
from .core import app
from .routes import register_routes

__version__ = "2.0.0"

register_routes(app)

if config.AUTO_MIGRATE:
    try:
        from .migrations import apply_schema

        apply_schema()
    except Exception:  # the app still starts; /health will report the problem
        logging.getLogger("smartbiz").exception("Automatic database migration failed")

__all__ = ["app", "__version__"]
