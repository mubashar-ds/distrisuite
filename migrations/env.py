"""PostgreSQL migrations for DistriSuite."""

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from distri.db.base import Base
from distri.db.config import MigrationDatabaseSettings

# Import future ORM models here to register them before autogeneration.
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        dialect_name="postgresql",
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    settings = MigrationDatabaseSettings()
    engine = create_engine(
        settings.build_url(), poolclass=NullPool, hide_parameters=True, echo=False
    )
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=target_metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
