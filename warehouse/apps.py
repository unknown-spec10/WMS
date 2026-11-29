from django.apps import AppConfig
from django.db import OperationalError
from django.db.backends.signals import connection_created


def configure_sqlite_connection(sender, connection, **kwargs):
    """Apply WAL tuning to real SQLite files (never to in-memory test DBs)."""
    name = str(connection.settings_dict.get("NAME") or "")
    if connection.vendor != "sqlite" or ":memory:" in name or "mode=memory" in name:
        return

    try:
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA busy_timeout=20000;")
    except OperationalError:
        # A concurrent connection may briefly hold the schema lock while
        # switching journal modes; the OPTIONS timeout still applies.
        pass


class WarehouseConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "warehouse"
    verbose_name = "Warehouse"

    def ready(self):
        connection_created.connect(
            configure_sqlite_connection,
            dispatch_uid="wms_sqlite_connection_tuning",
        )
