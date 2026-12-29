"""PostgreSQL migrations for DistriSuite."""

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from distri.db.config import MigrationDatabaseSettings
from distri.db.models import Base

target_metadata = Base.metadata


def include_name(name, type_, parent_names):
    return type_ != "schema" or name == "distri"


def migrate_as_owner() -> None:
    with context.begin_transaction():
        context.execute("SET LOCAL ROLE distrisuite_owner")
        context.execute("SET LOCAL search_path = distri")
        context.run_migrations()


def run_migrations_offline() -> None:
    context.configure(
        dialect_name="postgresql",
        target_metadata=target_metadata,
        version_table_schema="distri_meta",
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    migrate_as_owner()


def run_migrations_online() -> None:
    settings = MigrationDatabaseSettings()
    engine = create_engine(
        settings.build_url(), poolclass=NullPool, hide_parameters=True, echo=False
    )
    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                include_schemas=True,
                include_name=include_name,
                version_table_schema="distri_meta",
            )
            migrate_as_owner()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
