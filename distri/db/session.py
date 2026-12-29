"""Synchronous application engine and session factory."""

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from distri.db.config import DatabaseSettings


def create_app_engine(
    settings: DatabaseSettings, *, operational: bool = False
) -> Engine:
    """Build a lazy engine. Pool limits apply per engine in each process.

    The caller owns the engine and must dispose of it at shutdown.
    """
    if not isinstance(settings, DatabaseSettings):
        raise TypeError("Application database settings are required.")
    if settings.user != "distrisuite_app":
        raise ValueError("The application database role is required.")

    return create_engine(
        settings.build_url(),
        pool_size=5,
        max_overflow=5,
        pool_timeout=3 if operational else 10,
        connect_args={
            "options": "-c statement_timeout=4000 -c lock_timeout=1500 -c transaction_timeout=10000 -c timezone=UTC"
        }
        if operational
        else {},
        pool_pre_ping=True,
        hide_parameters=True,
        echo=False,
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a factory for fresh sessions, one per independent operation.

    Use `with session_factory.begin() as session:` for a complete transaction.
    """
    return sessionmaker(bind=engine)
