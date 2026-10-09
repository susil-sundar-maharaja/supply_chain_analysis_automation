from __future__ import annotations

from types import SimpleNamespace

import pytest

from supply_chain_analytics.config.settings import MissingDatabaseUrlError, Settings
from supply_chain_analytics.database import connection as connection_module
from supply_chain_analytics.database.connection import (
    DatabaseConfigurationError,
    create_database_engine,
)
from supply_chain_analytics.database.smoke_test import execute_select_one, run_smoke_test


class FakeResult:
    def __init__(self, value: int) -> None:
        self.value = value

    def scalar_one(self) -> int:
        return self.value


class FakeConnection:
    def __init__(self, value: int = 1) -> None:
        self.value = value
        self.closed = False
        self.statement = None

    def __enter__(self) -> "FakeConnection":
        return self

    def __exit__(self, *_args: object) -> None:
        self.closed = True

    def execute(self, statement: object) -> FakeResult:
        self.statement = statement
        return FakeResult(self.value)


class FakeEngine:
    def __init__(self, value: int = 1) -> None:
        self.connection = FakeConnection(value)
        self.disposed = False

    def connect(self) -> FakeConnection:
        return self.connection

    def dispose(self) -> None:
        self.disposed = True


def test_missing_database_url_prevents_engine_creation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = Settings(_env_file=None)

    with pytest.raises(MissingDatabaseUrlError):
        create_database_engine(settings)


def test_engine_creation_is_lazy_and_uses_psycopg(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    sentinel = SimpleNamespace()

    def fake_create_engine(url: str, **options: object) -> object:
        captured["url"] = url
        captured["options"] = options
        return sentinel

    monkeypatch.setattr(connection_module, "create_engine", fake_create_engine)

    result = create_database_engine(database_url="postgresql://user:pass@localhost/db")

    assert result is sentinel
    assert captured["url"] == "postgresql+psycopg://user:pass@localhost/db"
    assert captured["options"] == {"pool_pre_ping": True}


def test_non_postgresql_url_is_rejected() -> None:
    with pytest.raises(DatabaseConfigurationError, match="PostgreSQL"):
        create_database_engine(database_url="sqlite:///local.db")


def test_select_one_closes_connection() -> None:
    engine = FakeEngine()

    assert execute_select_one(engine) == 1
    assert engine.connection.closed is True
    assert str(engine.connection.statement) == "SELECT 1"


def test_smoke_test_disposes_engine() -> None:
    engine = FakeEngine()

    assert run_smoke_test(engine_factory=lambda _settings: engine) is True
    assert engine.connection.closed is True
    assert engine.disposed is True


def test_smoke_test_disposes_engine_after_query_failure() -> None:
    class FailingConnection(FakeConnection):
        def execute(self, statement: object) -> FakeResult:
            self.statement = statement
            raise RuntimeError("database unavailable")

    engine = FakeEngine()
    engine.connection = FailingConnection()

    with pytest.raises(RuntimeError, match="database unavailable"):
        run_smoke_test(engine_factory=lambda _settings: engine)

    assert engine.connection.closed is True
    assert engine.disposed is True

