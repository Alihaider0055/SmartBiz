"""WSGI entry point for production servers (gunicorn wsgi:app)."""
from smartbiz import app

__all__ = ["app"]
