"""Route modules. Importing a module registers its routes on the shared app."""
import importlib

MODULES = [
    "auth", "dashboard", "businesses", "users", "payroll", "products", "sales",
    "purchases", "expenses", "reports", "ledgers", "audit", "refunds", "backup",
    "subscriptions", "settings",
]


def register_routes(app):
    for name in MODULES:
        importlib.import_module(f"{__name__}.{name}")
    from .customers import customers_bp

    if "customers" not in app.blueprints:
        app.register_blueprint(customers_bp)
