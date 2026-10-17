from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.dialects import postgresql

from supply_chain_analytics.dashboard import queries


class FakeResult:
    def mappings(self):
        return self

    def all(self):
        return []


class FakeConnection:
    def __init__(self):
        self.statements = []

    def execute(self, statement):
        self.statements.append(statement)
        return FakeResult()


def test_filter_options_query_only_current_page_dimensions(monkeypatch) -> None:
    connection = FakeConnection()
    monkeypatch.setattr(queries, "get_engine", lambda: object())
    monkeypatch.setattr(queries, "database_connection", lambda engine: nullcontext(connection))

    options = queries.get_filter_options.__wrapped__("Manufacturing")

    assert options == {"customers": (), "categories": (), "plants": ()}
    sql = "\n".join(str(statement.compile(dialect=postgresql.dialect())) for statement in connection.statements)
    assert "analytics.customers" in sql
    assert "analytics.products" in sql
    assert "analytics.plants" in sql
    assert "analytics.warehouses" not in sql
    assert "analytics.carriers" not in sql
    assert all(statement._limit_clause is not None for statement in connection.statements)


def test_run_history_is_bounded_and_omits_sensitive_fields(monkeypatch) -> None:
    seen = []

    def capture(statement):
        seen.append(statement)
        return []

    monkeypatch.setattr(queries, "_read", capture)
    assert queries.get_run_history.__wrapped__(999) == ()
    assert len(seen) == 1
    sql = str(seen[0].compile(dialect=postgresql.dialect()))
    assert "LIMIT" in sql
    assert seen[0]._limit_clause.value == queries.RUN_HISTORY_LIMIT
    assert "archived_path" not in sql
    assert "source_identifier" not in sql
    assert "failure_message" not in sql
    assert "failure_code" in sql


def test_dq_event_query_selects_only_safe_fields_and_has_a_limit(monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(queries, "_read", lambda statement: seen.append(statement) or [])
    queries.get_recent_dq_events.__wrapped__(__import__("uuid").uuid4(), limit=900)
    sql = str(seen[0].compile(dialect=postgresql.dialect()))
    assert seen[0]._limit_clause.value == 500
    assert "before_value" not in sql
    assert "after_value" not in sql
    assert "message" not in sql
    assert "raw_record" not in sql


def test_freshness_selects_latest_ready_run_by_received_time_and_stable_id(monkeypatch) -> None:
    first = UUID(int=1)
    second = UUID(int=2)
    third = UUID(int=3)
    when = datetime(2026, 10, 13, tzinfo=timezone.utc)
    runs = [
        {"ingestion_run_id": first, "status": "ANALYTICS_READY", "received_at": when, "completed_at": None},
        {"ingestion_run_id": second, "status": "ANALYTICS_READY", "received_at": when, "completed_at": None},
        {"ingestion_run_id": third, "status": "FAILED", "received_at": when + timedelta(minutes=1), "completed_at": when},
    ]
    statements = []

    def read(statement):
        statements.append(statement)
        candidates = [row for row in runs if row["status"] == "ANALYTICS_READY"] if len(statements) % 2 == 0 else runs
        return sorted(candidates, key=lambda row: (row["received_at"], row["ingestion_run_id"]), reverse=True)[:1]

    monkeypatch.setattr(queries, "_read", read)
    freshness = queries.get_run_freshness.__wrapped__()
    assert freshness["last_successful"]["ingestion_run_id"] == second
    assert freshness["stale"] is True
    successful_sql = str(statements[1].compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert all(status in successful_sql for status in
               ("ANALYTICS_READY", "AI_PENDING", "COMPLETED"))
    for statement in statements:
        sql = str(statement.compile(dialect=postgresql.dialect()))
        assert "received_at DESC, ops.ingestion_runs.ingestion_run_id DESC" in sql
    assert "completed_at DESC" not in str(statements[1])


def test_freshness_cases_do_not_require_completion_timestamp(monkeypatch) -> None:
    ready_id, later_id = UUID(int=1), UUID(int=2)
    when = datetime(2026, 10, 13, tzinfo=timezone.utc)
    ready = {"ingestion_run_id": ready_id, "status": "ANALYTICS_READY", "received_at": when, "completed_at": None}

    def check(latest, successful, stale):
        rows = iter(([latest] if latest else [], [successful] if successful else []))
        monkeypatch.setattr(queries, "_read", lambda statement: next(rows))
        result = queries.get_run_freshness.__wrapped__()
        assert result["last_successful"] == successful
        assert result["stale"] is stale

    check(None, None, False)
    for status in ("ANALYTICS_READY", "AI_PENDING", "COMPLETED"):
        analytic = {**ready, "status": status}
        check(analytic, analytic, False)
        check({**analytic, "completed_at": when}, {**analytic, "completed_at": when}, False)
    for status in ("RECEIVED", "FAILED"):
        check({"ingestion_run_id": later_id, "status": status,
               "received_at": when + timedelta(minutes=1), "completed_at": None}, ready, True)
        check({"ingestion_run_id": later_id, "status": status,
               "received_at": when, "completed_at": None}, ready, True)
    check({"ingestion_run_id": later_id, "status": "FAILED",
           "received_at": when + timedelta(minutes=1), "completed_at": None}, None, False)
