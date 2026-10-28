"""M6-compatible KPI reads on explicitly configured permanent SQLite storage.

Reuse S2's validated measures, scalar codecs, eligibility, filters and comparison
rules. Only connection/snapshot ownership and bounded query orchestration change.
No default database factory, prototype connection or environment URL is used.
"""
from __future__ import annotations

import sqlite3

from supply_chain_analytics.kpi.models import (
    AnalyticsFilters, BreakdownDimension, KPIBreakdown, KPIBundle, KPIContractError,
)
from supply_chain_analytics.kpi.service import META
from supply_chain_analytics import sqlite_poc_kpi as poc
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore


class SQLiteKPIService(poc.SQLitePoCKPIService):
    """Read-only application contracts; one read snapshot per complete bundle.

    Callers explicitly supply the permanent store and its reviewed journal policy.
    Results are ordinary M6 dataclasses. Breakdown/trend output is bounded (1,000
    groups by default, at most 5,000); exceedance raises rather than truncating
    analytics. Narrow the filters or explicitly select a reviewed higher bound.
    """

    def __init__(self, store: SQLiteOperationalStore, *, max_breakdown_groups: int = 1000) -> None:
        if not isinstance(store, SQLiteOperationalStore):
            raise TypeError('An explicit permanent SQLiteOperationalStore is required')
        if type(max_breakdown_groups) is not int or not 1 <= max_breakdown_groups <= 5000:
            raise KPIContractError('max_breakdown_groups must be between 1 and 5000')
        self._store = store
        self._max_breakdown_groups = max_breakdown_groups

    def get_executive_kpis(self, filters: AnalyticsFilters = AnalyticsFilters()) -> KPIBundle:
        # The POC executive method opens separate domain connections. A permanent
        # application bundle must instead observe all four views in ONE snapshot.
        return self._bundle('executive', filters)

    def _bundle(self, domain: str, filters: AnalyticsFilters) -> KPIBundle:
        poc._validate(filters, domain)
        keys = tuple(key for key in META if domain == 'executive' or poc._domain(key) == domain)
        current = {key: poc._Aggregate() for key in keys}
        previous_filters = poc._previous(filters)
        previous = {key: poc._Aggregate() for key in keys} if previous_filters else None
        views = dict.fromkeys(poc.SPECS[key].view for key in keys)
        with self._store.transaction() as db:
            db.execute('PRAGMA temp.cache_size=-2048')
            for view in views:
                view_keys = tuple(key for key in keys if poc.SPECS[key].view == view)
                where, params = poc._where(view, filters)
                cursor = poc._execute(db, f'SELECT * FROM {view}{where}', params)
                try:
                    # Bounded fetchmany pages; one pass per view accumulates both
                    # periods and every relevant measure. Never materialize rows.
                    for row in poc._pages(cursor):
                        for key in view_keys:
                            spec = poc.SPECS[key]
                            current[key].consume(spec, row, filters.start_date, filters.end_date)
                            if previous is not None:
                                previous[key].consume(spec, row, previous_filters.start_date, previous_filters.end_date)
                except sqlite3.OperationalError as error:
                    if 'integer overflow' in str(error).lower():
                        raise OverflowError('SQLite analytical view integer overflow') from error
                    raise
                finally:
                    cursor.close()
        results = tuple(poc._comparison(
            poc._result(key, filters, current[key]),
            poc._result(key, previous_filters, previous[key]) if previous is not None else None,
        ) for key in keys)
        return KPIBundle(domain, filters, results)

    def get_kpi_breakdown(
        self, kpi_key: str, dimension: BreakdownDimension,
        filters: AnalyticsFilters = AnalyticsFilters(),
    ) -> tuple[KPIBreakdown, ...]:
        if not isinstance(dimension, BreakdownDimension):
            raise KPIContractError('dimension must be an approved BreakdownDimension')
        domain = poc._domain(kpi_key)
        poc._validate(filters, domain)
        spec = poc.SPECS[kpi_key]
        if dimension not in spec.dimensions:
            raise KPIContractError(f'{dimension.value} breakdown is unsupported for {kpi_key}')
        expression = poc._dimension_sql(dimension, spec.date_column)
        where, params = poc._where(spec.view, filters)
        conditions = [where[7:]] if where else []
        if filters.start_date is not None:
            conditions.append(f'{spec.date_column} BETWEEN ? AND ?')
            params.extend((filters.start_date.isoformat(), filters.end_date.isoformat()))
        if dimension in {BreakdownDimension.WEEK, BreakdownDimension.MONTH}:
            conditions.append(f'{spec.date_column} IS NOT NULL')
        predicate = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        sql = f'SELECT *, {expression} AS _dimension_value FROM {spec.view}{predicate} ORDER BY _dimension_value IS NULL, _dimension_value'
        results: list[KPIBreakdown] = []
        with self._store.transaction() as db:
            db.execute('PRAGMA temp.cache_size=-2048')
            cursor = poc._execute(db, sql, params)
            group = object()
            aggregate = poc._Aggregate()
            try:
                for row in poc._pages(cursor):
                    value = row['_dimension_value']
                    if group != value:
                        if aggregate.scoped:
                            results.append(self._breakdown(kpi_key, dimension, group, filters, aggregate))
                        if len(results) >= self._max_breakdown_groups:
                            raise KPIContractError('Breakdown group limit exceeded; narrow the filters')
                        group, aggregate = value, poc._Aggregate()
                    aggregate.consume(spec, row, filters.start_date, filters.end_date)
                if aggregate.scoped:
                    results.append(self._breakdown(kpi_key, dimension, group, filters, aggregate))
            except sqlite3.OperationalError as error:
                if 'integer overflow' in str(error).lower():
                    raise OverflowError('SQLite analytical view integer overflow') from error
                raise
            finally:
                cursor.close()
        return tuple(results)
