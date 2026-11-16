"""M6-compatible KPI reads on explicitly configured permanent SQLite storage.

Reuse S2's validated measures, scalar codecs, eligibility, filters and comparison
rules. Only connection/snapshot ownership and bounded query orchestration change.
No default database factory, prototype connection or environment URL is used.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date
import sqlite3

from supply_chain_analytics.kpi.models import (
    AnalyticsFilters, BreakdownDimension, KPIBreakdown, KPIBundle, KPIContractError, KPIResult,
)
from supply_chain_analytics.kpi.metadata import META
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

    def get_kpi_value(self, kpi_key: str, filters: AnalyticsFilters = AnalyticsFilters()) -> KPIResult:
        """Read one canonical KPI with the executive filter contract."""
        poc._validate(filters, 'executive')
        poc._domain(kpi_key)
        return self._read_results((kpi_key,), filters, date_column=poc.SPECS[kpi_key].date_column)[0]

    def get_kpi_periods(
        self, kpi_key: str, filters: AnalyticsFilters, baseline: AnalyticsFilters | None,
    ) -> tuple[KPIResult, KPIResult | None]:
        """Read the current and optional baseline KPI in one snapshot."""
        if kpi_key not in META:
            raise KPIContractError(f'unknown KPI key {kpi_key!r}')
        poc._validate(filters, 'executive')
        if baseline is not None:
            if (not isinstance(baseline, AnalyticsFilters)
                    or type(baseline.start_date) is not date or type(baseline.end_date) is not date
                    or type(filters.start_date) is not date or type(filters.end_date) is not date
                    or baseline.end_date >= filters.start_date
                    or baseline != replace(filters, start_date=baseline.start_date, end_date=baseline.end_date)):
                raise KPIContractError('Baseline must precede the current period and use the same entity filters')
        current, previous = self._read_periods((kpi_key,), filters, baseline, date_column=poc.SPECS[kpi_key].date_column)
        return current[0], previous[0] if previous else None

    def get_diagnostic_kpi_periods(
        self,
        keys: tuple[str, ...],
        filters: AnalyticsFilters,
        baseline: AnalyticsFilters | None,
    ) -> tuple[dict[str, KPIResult], dict[str, KPIResult] | None]:
        """Read selected canonical KPIs for diagnostic evaluation in one snapshot.

        All keys must belong to the same underlying analytical view and share the same
        date column basis. Date predicates are pushed down with single-pass accumulation.
        """
        deduped = tuple(dict.fromkeys(keys))
        if not deduped:
            raise KPIContractError('At least one KPI key must be requested')
        for k in deduped:
            if k not in META:
                raise KPIContractError(f'unknown KPI key {k!r}')
        first_spec = poc.SPECS[deduped[0]]
        for k in deduped[1:]:
            spec = poc.SPECS[k]
            if spec.view != first_spec.view or spec.date_column != first_spec.date_column:
                raise KPIContractError(
                    f'Diagnostic KPI keys must share view and date column: {deduped[0]!r} uses '
                    f'({first_spec.view}, {first_spec.date_column}), but {k!r} uses '
                    f'({spec.view}, {spec.date_column})'
                )
        domain = poc._domain(deduped[0])
        poc._validate(filters, domain)
        if baseline is not None:
            if (not isinstance(baseline, AnalyticsFilters)
                    or type(baseline.start_date) is not date or type(baseline.end_date) is not date
                    or type(filters.start_date) is not date or type(filters.end_date) is not date
                    or baseline.end_date >= filters.start_date
                    or baseline != replace(filters, start_date=baseline.start_date, end_date=baseline.end_date)):
                raise KPIContractError('Baseline must precede the current period and use the same entity filters')
        current, previous = self._read_periods(
            deduped, filters, baseline, date_column=first_spec.date_column,
        )
        curr_dict = {res.key: res for res in current}
        prev_dict = {res.key: res for res in previous} if previous is not None else None
        return curr_dict, prev_dict

    def _bundle(self, domain: str, filters: AnalyticsFilters) -> KPIBundle:
        poc._validate(filters, domain)
        keys = tuple(key for key in META if domain == 'executive' or poc._domain(key) == domain)
        return KPIBundle(domain, filters, self._read_results(keys, filters))

    def _read_results(self, keys: tuple[str, ...], filters: AnalyticsFilters, *, date_column: str | None = None) -> tuple[KPIResult, ...]:
        current, previous = self._read_periods(keys, filters, poc._previous(filters), date_column=date_column)
        if previous is None:
            return current
        return tuple(poc._comparison(item, prior) for item, prior in zip(current, previous, strict=True))

    def _read_periods(
        self, keys: tuple[str, ...], filters: AnalyticsFilters, previous_filters: AnalyticsFilters | None,
        *, date_column: str | None = None,
    ) -> tuple[tuple[KPIResult, ...], tuple[KPIResult, ...] | None]:
        current = {key: poc._Aggregate() for key in keys}
        previous = {key: poc._Aggregate() for key in keys} if previous_filters else None
        views = dict.fromkeys(poc.SPECS[key].view for key in keys)
        with self._store.transaction() as db:
            db.execute('PRAGMA temp.cache_size=-2048')
            for view in views:
                view_keys = tuple(key for key in keys if poc.SPECS[key].view == view)
                where, params = poc._where(view, filters)
                if date_column is not None and filters.start_date is not None:
                    # Apply to the view output so delivery retains every leg of the order line.
                    conditions = [f'{date_column} BETWEEN ? AND ?', f'{date_column} IS NULL']
                    params.extend((filters.start_date.isoformat(), filters.end_date.isoformat()))
                    if previous_filters is not None:
                        conditions.append(f'{date_column} BETWEEN ? AND ?')
                        params.extend((previous_filters.start_date.isoformat(), previous_filters.end_date.isoformat()))
                    where += (' AND ' if where else ' WHERE ') + '(' + ' OR '.join(conditions) + ')'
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
        current_results = tuple(poc._result(key, filters, current[key]) for key in keys)
        previous_results = (tuple(poc._result(key, previous_filters, previous[key]) for key in keys)
                            if previous is not None else None)
        return current_results, previous_results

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
