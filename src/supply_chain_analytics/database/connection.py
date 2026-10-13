"""Lazy SQLAlchemy engine and connection lifecycle helpers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError

from supply_chain_analytics.config.settings import Settings, get_settings


class DatabaseConfigurationError(RuntimeError):
    """Raised when database settings cannot create a PostgreSQL engine."""


class DatabaseConnectionError(RuntimeError):
    """Raised without driver details when an initial database connection fails."""


def _normalize_postgresql_url(database_url: str) -> str:
    if database_url.startswith("postgres://"):
        database_url = "postgresql+psycopg://" + database_url[len("postgres://") :]
    elif database_url.startswith("postgresql://"):
        database_url = "postgresql+psycopg://" + database_url[len("postgresql://") :]

    try:
        parsed = make_url(database_url)
    except ArgumentError:
        raise DatabaseConfigurationError(
            "DATABASE_URL is not a valid SQLAlchemy database URL."
        ) from None

    if parsed.drivername != "postgresql+psycopg":
        raise DatabaseConfigurationError(
            "DATABASE_URL must use PostgreSQL with the psycopg driver."
        )
    return database_url


def create_database_engine(
    settings: Settings | None = None,
    *,
    database_url: str | None = None,
    **engine_options: Any,
) -> Engine:
    """Create a lazy SQLAlchemy engine without opening a database connection."""
    if database_url is None:
        database_url = (settings or get_settings()).require_database_url()
    elif not database_url.strip():
        raise DatabaseConfigurationError("DATABASE_URL is empty.")

    normalized_url = _normalize_postgresql_url(database_url.strip())
    options: dict[str, Any] = {"pool_pre_ping": True}
    options.update(engine_options)
    options["hide_parameters"] = True
    try:
        return create_engine(normalized_url, **options)
    except (ArgumentError, ModuleNotFoundError):
        raise DatabaseConfigurationError(
            "Unable to create the PostgreSQL engine from DATABASE_URL."
        ) from None


@contextmanager
def database_connection(engine: Engine) -> Iterator[Any]:
    """Yield one connection and guarantee closure through SQLAlchemy."""
    try:
        connection = engine.connect()
    except SQLAlchemyError:
        raise DatabaseConnectionError(
            "PostgreSQL database is unavailable."
        ) from None
    try:
        yield connection
    finally:
        connection.close()

