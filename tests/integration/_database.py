"""Safe initial-connect guard shared by PostgreSQL integration fixtures."""

from __future__ import annotations

import pytest
from sqlalchemy.engine import Engine

from supply_chain_analytics.database.connection import (
    DatabaseConnectionError,
    database_connection,
)


def require_integration_database(engine: Engine) -> None:
    """Fail setup without exposing driver frames; later test failures stay detailed."""
    unavailable = False
    try:
        with database_connection(engine):
            pass
    except DatabaseConnectionError:
        unavailable = True

    if unavailable:
        engine.dispose()
        pytest.fail("PostgreSQL integration database is unavailable.", pytrace=False)
