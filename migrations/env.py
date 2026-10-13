"""Alembic environment configured through application settings."""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context

from supply_chain_analytics.config.settings import get_settings
from supply_chain_analytics.database.connection import (
    create_database_engine,
    database_connection,
)
from supply_chain_analytics.database.metadata import metadata
from supply_chain_analytics.database import tables as _tables  # noqa: F401


config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = metadata


def run_migrations_offline() -> None:
    """Run migrations without creating an Engine."""
    context.configure(
        url=get_settings().require_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_schemas=True,
        compare_type=True,
        version_table_schema=None,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations using the existing engine factory."""
    engine = create_database_engine()
    try:
        with database_connection(engine) as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                include_schemas=True,
                compare_type=True,
                version_table_schema=None,
            )

            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
