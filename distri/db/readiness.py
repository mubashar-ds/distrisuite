"""One independent, short-lived PostgreSQL probe per readiness check."""

from threading import BoundedSemaphore

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from distri.db.config import DatabaseSettings

# HTTP cancellation cannot interrupt a synchronous driver call. Keep the slot
# until the worker itself finishes, even if the caller has already timed out.
_slots = BoundedSemaphore(4)
_PROBE = text("""
    SELECT current_database(), session_user, current_user,
           pg_catalog.has_schema_privilege('distri', 'USAGE')
""")


def database_ready() -> bool:
    if not _slots.acquire(blocking=False):
        return False
    try:
        settings = DatabaseSettings()
        url = settings.build_url().update_query_dict(
            {
                "connect_timeout": str(min(settings.connect_timeout, 2)),
                "options": "-c statement_timeout=1000",
            }
        )
        engine = create_engine(
            url, poolclass=NullPool, hide_parameters=True, echo=False
        )
        try:
            with engine.connect() as connection:
                row = connection.execute(_PROBE).one()
                return row == (settings.name, settings.user, settings.user, True)
        finally:
            engine.dispose()
    finally:
        _slots.release()
