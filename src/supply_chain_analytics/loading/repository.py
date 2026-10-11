"""Transactional PostgreSQL COPY, merge, conflict, and reconciliation boundary."""

from __future__ import annotations

from dataclasses import dataclass
from time import perf_counter
from typing import Any, Mapping
from uuid import UUID

from psycopg import sql
from sqlalchemy import Connection, select, text

from supply_chain_analytics.database import tables
from supply_chain_analytics.loading.mapper import MappedBatch
from supply_chain_analytics.loading.models import LoadConflictError, LoadContractError, TableLoadResult


@dataclass(frozen=True)
class DatabaseTableSpec:
    name: str
    schema: str
    temp_name: str
    key: str
    columns: tuple[str, ...]
    business_columns: tuple[str, ...]
    master: bool = False

    @property
    def qualified_name(self) -> str:
        return f"{self.schema}.{self.name}"


def _spec(name: str, key: str, columns: tuple[str, ...], *, master: bool = False) -> DatabaseTableSpec:
    lineage = ("first_seen_run_id", "last_seen_run_id") if master else ("ingestion_run_id",)
    return DatabaseTableSpec(
        name=name,
        schema="analytics",
        temp_name=f"m5_{name}",
        key=key,
        columns=columns + lineage,
        business_columns=tuple(column for column in columns if column != key),
        master=master,
    )


DATABASE_SPECS = (
    _spec("customers", "customer_id", ("customer_id", "customer_name", "customer_type"), master=True),
    _spec("products", "product_id", ("product_id", "product_name", "product_category", "default_unit_weight_kg"), master=True),
    _spec("suppliers", "supplier_id", ("supplier_id", "supplier_name", "supplier_city", "supplier_lead_time_days", "supplier_rating"), master=True),
    _spec("plants", "plant_id", ("plant_id", "plant_city"), master=True),
    _spec("warehouses", "warehouse_id", ("warehouse_id", "warehouse_city"), master=True),
    _spec("carriers", "carrier_id", ("carrier_id", "carrier_name"), master=True),
    _spec("vehicles", "vehicle_id", ("vehicle_id", "vehicle_type", "vehicle_capacity_kg"), master=True),
    _spec("orders", "order_id", ("order_id", "customer_id", "order_date", "order_status")),
    _spec("order_lines", "order_line_id", ("order_line_id", "order_id", "product_id", "supplier_id", "ordered_quantity", "unit_price", "order_value", "unit_weight_kg", "total_weight_kg")),
    _spec("production_records", "production_order_id", ("production_order_id", "order_line_id", "plant_id", "planned_production_qty", "actual_production_qty", "planned_start_date", "actual_start_date", "planned_completion_date", "actual_completion_date", "defective_quantity", "downtime_minutes")),
    _spec("inventory_fulfillment", "order_line_id", ("order_line_id", "warehouse_id", "opening_stock", "received_quantity", "available_stock", "dispatched_quantity", "closing_stock", "reorder_level", "stockout_flag")),
    _spec("shipments", "shipment_id", ("shipment_id", "order_line_id", "carrier_id", "vehicle_id", "origin", "destination", "distance_km", "pickup_date", "promised_delivery_date", "actual_delivery_date", "shipped_quantity", "delivered_quantity", "damaged_quantity", "shipment_status", "freight_cost", "freight_cost_per_kg", "pickup_timestamp", "delivered_timestamp", "transit_time_hours", "turnaround_time_hours", "on_time_flag", "in_full_flag", "otif_flag", "vehicle_utilization_pct", "delivery_delay_days", "damage_pct", "delay_reason")),
)

SPEC_BY_NAME = {spec.name: spec for spec in DATABASE_SPECS}

FK_REQUIREMENTS = (
    ("orders", "customer_id", "customers", "customer_id"),
    ("order_lines", "order_id", "orders", "order_id"),
    ("order_lines", "product_id", "products", "product_id"),
    ("order_lines", "supplier_id", "suppliers", "supplier_id"),
    ("production_records", "order_line_id", "order_lines", "order_line_id"),
    ("production_records", "plant_id", "plants", "plant_id"),
    ("inventory_fulfillment", "order_line_id", "order_lines", "order_line_id"),
    ("inventory_fulfillment", "warehouse_id", "warehouses", "warehouse_id"),
    ("shipments", "order_line_id", "order_lines", "order_line_id"),
    ("shipments", "carrier_id", "carriers", "carrier_id"),
    ("shipments", "vehicle_id", "vehicles", "vehicle_id"),
)


@dataclass(frozen=True)
class RepositoryLoadOutcome:
    table_results: tuple[TableLoadResult, ...]
    staging_seconds: float
    conflict_validation_seconds: float
    merge_seconds: float
    reconciliation_seconds: float


class LoadingRepository:
    """Load one mapped M5 batch through the caller-owned SQLAlchemy transaction."""

    def get_run(self, connection: Connection, run_id: UUID, *, for_update: bool = False) -> Mapping[str, Any] | None:
        statement = select(tables.ingestion_runs).where(tables.ingestion_runs.c.ingestion_run_id == run_id)
        if for_update:
            statement = statement.with_for_update()
        return connection.execute(statement).mappings().one_or_none()

    def set_run_status(self, connection: Connection, run_id: UUID, status: str, *, failure_code: str | None = None, failure_message: str | None = None) -> None:
        connection.execute(
            tables.ingestion_runs.update()
            .where(tables.ingestion_runs.c.ingestion_run_id == run_id)
            .values(status=status, completed_at=None, failure_code=failure_code, failure_message=failure_message)
        )

    def acquire_batch_lock(self, connection: Connection) -> None:
        """Serialize authoritative M5 merges across ingestion runs."""
        connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('supply_chain_analytics_m5'))"))

    def mark_failed(self, connection: Connection, run_id: UUID, code: str, message: str) -> None:
        connection.execute(
            tables.ingestion_runs.update()
            .where(
                tables.ingestion_runs.c.ingestion_run_id == run_id,
                tables.ingestion_runs.c.status.in_(("TRANSFORMING", "LOADING")),
            )
            .values(status="FAILED", failure_code=code, failure_message=message, completed_at=text("CURRENT_TIMESTAMP"))
        )

    def load(self, connection: Connection, batch: MappedBatch) -> RepositoryLoadOutcome:
        started = perf_counter()
        self._create_and_copy(connection, batch)
        staging_seconds = perf_counter() - started

        started = perf_counter()
        counts = {spec.name: self._classify(connection, spec) for spec in DATABASE_SPECS}
        self._validate_foreign_keys(connection)
        conflict_validation_seconds = perf_counter() - started

        conflicts = {name: values[3] for name, values in counts.items() if values[3]}
        if conflicts:
            details = ", ".join(f"{name}={count}" for name, count in conflicts.items())
            raise LoadConflictError("DATABASE_RECORD_CONFLICT", f"M5 found conflicting authoritative records: {details}")

        started = perf_counter()
        for spec in DATABASE_SPECS:
            self._merge(connection, spec)
        merge_seconds = perf_counter() - started

        started = perf_counter()
        results: list[TableLoadResult] = []
        for spec in DATABASE_SPECS:
            inserted, updated, existing, conflict_count = counts[spec.name]
            mapped = batch.tables[spec.name]
            result = TableLoadResult(
                table_name=spec.qualified_name,
                candidate_rows=mapped.candidate_rows,
                unique_rows=len(mapped.dataframe),
                inserted=inserted,
                updated=updated,
                existing=existing,
                conflicts=conflict_count,
            )
            matched = self._matched_count(connection, spec)
            if not result.is_reconciled or matched != result.unique_rows:
                raise LoadContractError("LOAD_RECONCILIATION_FAILED", f"{spec.qualified_name} load reconciliation failed")
            results.append(result)
        reconciliation_seconds = perf_counter() - started
        return RepositoryLoadOutcome(tuple(results), staging_seconds, conflict_validation_seconds, merge_seconds, reconciliation_seconds)

    def _create_and_copy(self, connection: Connection, batch: MappedBatch) -> None:
        raw_connection = connection.connection.driver_connection
        for spec in DATABASE_SPECS:
            connection.exec_driver_sql(
                f"CREATE TEMP TABLE {spec.temp_name} (LIKE {spec.qualified_name} INCLUDING DEFAULTS) ON COMMIT DROP"
            )
            if spec.name == "inventory_fulfillment":
                connection.exec_driver_sql(
                    f"ALTER TABLE {spec.temp_name} DROP COLUMN inventory_record_id"
                )
            frame = batch.tables[spec.name].dataframe
            if tuple(frame.columns) != spec.columns:
                raise LoadContractError("STAGING_COLUMNS_INVALID", f"{spec.name} staging columns do not match the approved contract")
            copy_statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
                sql.Identifier(spec.temp_name),
                sql.SQL(", ").join(sql.Identifier(column) for column in spec.columns),
            )
            with raw_connection.cursor() as cursor:
                with cursor.copy(copy_statement) as copy:
                    for row in frame.itertuples(index=False, name=None):
                        copy.write_row(row)
            staged = connection.scalar(text(f"SELECT count(*) FROM {spec.temp_name}"))
            if int(staged or 0) != len(frame):
                raise LoadContractError("COPY_RECONCILIATION_FAILED", f"{spec.name} COPY row count did not reconcile")

    @staticmethod
    def _classify(connection: Connection, spec: DatabaseTableSpec) -> tuple[int, int, int, int]:
        if spec.master:
            conflict = " OR ".join(
                f"(t.{column} IS NOT NULL AND s.{column} IS NOT NULL AND t.{column} IS DISTINCT FROM s.{column})"
                for column in spec.business_columns
            ) or "FALSE"
            enrichment = " OR ".join(
                f"(t.{column} IS NULL AND s.{column} IS NOT NULL)" for column in spec.business_columns
            ) or "FALSE"
            statement = text(
                f"""
                SELECT
                    count(*) FILTER (WHERE t.{spec.key} IS NULL) AS inserted,
                    count(*) FILTER (WHERE t.{spec.key} IS NOT NULL AND NOT ({conflict}) AND ({enrichment})) AS updated,
                    count(*) FILTER (WHERE t.{spec.key} IS NOT NULL AND NOT ({conflict}) AND NOT ({enrichment})) AS existing,
                    count(*) FILTER (WHERE t.{spec.key} IS NOT NULL AND ({conflict})) AS conflicts
                FROM {spec.temp_name} s
                LEFT JOIN {spec.qualified_name} t ON t.{spec.key} = s.{spec.key}
                """
            )
        else:
            equal = " AND ".join(f"t.{column} IS NOT DISTINCT FROM s.{column}" for column in spec.business_columns) or "TRUE"
            statement = text(
                f"""
                SELECT
                    count(*) FILTER (WHERE t.{spec.key} IS NULL) AS inserted,
                    0::bigint AS updated,
                    count(*) FILTER (WHERE t.{spec.key} IS NOT NULL AND ({equal})) AS existing,
                    count(*) FILTER (WHERE t.{spec.key} IS NOT NULL AND NOT ({equal})) AS conflicts
                FROM {spec.temp_name} s
                LEFT JOIN {spec.qualified_name} t ON t.{spec.key} = s.{spec.key}
                """
            )
        row = connection.execute(statement).one()
        return tuple(int(value or 0) for value in row)  # type: ignore[return-value]

    @staticmethod
    def _validate_foreign_keys(connection: Connection) -> None:
        for child_name, child_column, parent_name, parent_column in FK_REQUIREMENTS:
            child = SPEC_BY_NAME[child_name]
            parent = SPEC_BY_NAME[parent_name]
            missing = connection.scalar(
                text(
                    f"""
                    SELECT count(*)
                    FROM {child.temp_name} c
                    LEFT JOIN {parent.qualified_name} p ON p.{parent_column} = c.{child_column}
                    LEFT JOIN {parent.temp_name} s ON s.{parent_column} = c.{child_column}
                    WHERE p.{parent_column} IS NULL AND s.{parent_column} IS NULL
                    """
                )
            )
            if int(missing or 0):
                raise LoadContractError("FOREIGN_KEY_REFERENCE_MISSING", f"{child.qualified_name}.{child_column} has {missing} missing parent reference(s)")

    @staticmethod
    def _merge(connection: Connection, spec: DatabaseTableSpec) -> None:
        columns = ", ".join(spec.columns)
        selected = ", ".join(f"s.{column}" for column in spec.columns)
        if spec.master:
            updates = [f"{column} = COALESCE(t.{column}, EXCLUDED.{column})" for column in spec.business_columns]
            updates.append("last_seen_run_id = EXCLUDED.last_seen_run_id")
            conflict_clause = f"DO UPDATE SET {', '.join(updates)}"
            alias = " AS t"
        else:
            conflict_clause = "DO NOTHING"
            alias = ""
        connection.execute(
            text(
                f"INSERT INTO {spec.qualified_name}{alias} ({columns}) SELECT {selected} FROM {spec.temp_name} s ON CONFLICT ({spec.key}) {conflict_clause}"
            )
        )

    @staticmethod
    def _matched_count(connection: Connection, spec: DatabaseTableSpec) -> int:
        if spec.master:
            compatible = " AND ".join(f"(s.{column} IS NULL OR t.{column} IS NOT DISTINCT FROM s.{column})" for column in spec.business_columns) or "TRUE"
        else:
            compatible = " AND ".join(f"t.{column} IS NOT DISTINCT FROM s.{column}" for column in spec.business_columns) or "TRUE"
        count = connection.scalar(
            text(
                f"SELECT count(*) FROM {spec.temp_name} s JOIN {spec.qualified_name} t ON t.{spec.key} = s.{spec.key} WHERE {compatible}"
            )
        )
        return int(count or 0)
