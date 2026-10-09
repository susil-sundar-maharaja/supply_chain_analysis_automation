"""Command-line PostgreSQL connectivity smoke test."""

from __future__ import annotations

import sys
from typing import Callable

from sqlalchemy import text
from sqlalchemy.engine import Engine

from supply_chain_analytics.config.settings import MissingDatabaseUrlError, Settings
from supply_chain_analytics.database.connection import (
    DatabaseConfigurationError,
    create_database_engine,
    database_connection,
)


def execute_select_one(engine: Engine) -> int:
    """Execute the M1 connectivity query using a managed connection."""
    with database_connection(engine) as connection:
        return int(connection.execute(text("SELECT 1")).scalar_one())


def run_smoke_test(
    settings: Settings | None = None,
    *,
    engine_factory: Callable[..., Engine] = create_database_engine,
) -> bool:
    """Run ``SELECT 1`` and always dispose the created engine."""
    engine: Engine | None = None
    try:
        engine = engine_factory(settings)
        return execute_select_one(engine) == 1
    finally:
        if engine is not None:
            engine.dispose()


def main() -> int:
    """Return zero only when a live PostgreSQL ``SELECT 1`` succeeds."""
    try:
        succeeded = run_smoke_test()
    except MissingDatabaseUrlError:
        print(
            "PostgreSQL smoke test BLOCKED/NOT RUN: DATABASE_URL is not configured.",
            file=sys.stderr,
        )
        return 2
    except DatabaseConfigurationError:
        print(
            "PostgreSQL smoke test FAILED: DATABASE_URL is invalid for PostgreSQL/psycopg.",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # CLI boundary: avoid printing credential-bearing details.
        print(
            f"PostgreSQL smoke test FAILED ({type(exc).__name__}). "
            "Check database availability and configuration.",
            file=sys.stderr,
        )
        return 1

    if not succeeded:
        print("PostgreSQL smoke test FAILED: SELECT 1 returned an unexpected result.")
        return 1

    print("PostgreSQL smoke test PASSED: SELECT 1 returned 1.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

