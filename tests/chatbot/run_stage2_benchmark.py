"""Compare Stage 1 and Stage 2 separately against one private synthetic fixture."""

import argparse
from contextlib import closing
from dataclasses import asdict
from datetime import date
from hashlib import file_digest, sha256
import json
from math import ceil
import os
from pathlib import Path
import platform
import resource
import socket
import sqlite3
from statistics import median
from time import perf_counter
from unittest.mock import patch

from supply_chain_analytics.chatbot.contracts import AnalyticsOperationType, AnalyticsQueryRequest
from supply_chain_analytics.chatbot.conversation import ConversationService
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.periods import resolve_period_specification
from supply_chain_analytics.database.sqlite_storage import initialize_database
from supply_chain_analytics.kpi.models import AnalyticsFilters, BreakdownDimension
from supply_chain_analytics.loading.contracts import DATABASE_SPECS
from supply_chain_analytics.sqlite_ops.ingestion import SQLiteIngestionRepository
from supply_chain_analytics.sqlite_ops.store import SQLiteOperationalStore
from supply_chain_analytics.sqlite_poc_kpi import SPECS
from tests.chatbot.test_m6_performance_benchmarks import _rolling_freight_request, _seed_representative_scale_data
from uuid import UUID


START, END = date(2026, 1, 1), date(2026, 1, 31)
ITERATIONS = 30


def memory():
    host = dict(line.split()[:2] for line in Path('/proc/meminfo').read_text().splitlines())
    process = next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines()
                   if line.startswith('VmSwap:'))
    swap_io = dict(line.split() for line in Path('/proc/vmstat').read_text().splitlines())
    return dict(available_kib=int(host['MemAvailable:']),
                host_swap_used_kib=int(host['SwapTotal:']) - int(host['SwapFree:']),
                swap_pages_in=int(swap_io['pswpin']), swap_pages_out=int(swap_io['pswpout']),
                process_swap_kib=int(process), peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def guard():
    state = memory()
    if state['available_kib'] < 768 * 1024 or state['peak_rss_kib'] >= 1024 * 1024 or state['process_swap_kib'] > 0:
        raise RuntimeError(f'Benchmark stopped for memory pressure: {state}')
    return state


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def setup(store):
    initialize_database(store.path, root=store.root, scratch_root=store.scratch_root)
    with closing(sqlite3.connect(store.path.as_uri() + '?mode=rw', uri=True)) as db:
        assert db.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
    run_id = UUID('fb13714d-bb3e-4c36-9a68-e960bf982381')
    SQLiteIngestionRepository(store).create_run(run_id=run_id, source_identifier='stage2-benchmark',
                                               original_filename='synthetic.csv')
    with store.transaction(write=True) as db:
        db.execute("INSERT INTO customers VALUES ('C1','Customer 1','B2B',?,?)", (str(run_id), str(run_id)))
        db.execute("INSERT INTO orders VALUES ('BENCH-SEED','C1','2024-11-01','COMPLETED',?)", (str(run_id),))
        db.execute("UPDATE ingestion_runs SET status='ANALYTICS_READY' WHERE ingestion_run_id=?", (str(run_id),))
    _seed_representative_scale_data(store, target_shipments=90000, extended_history=True)
    guard()


def fixture_info(store):
    with store.transaction() as db:
        assert db.execute('PRAGMA query_only').fetchone()[0] == 1
        counts = {spec.name: db.execute('SELECT COUNT(*) FROM ' + spec.name).fetchone()[0]
                  for spec in DATABASE_SPECS}
        return dict(business_table_counts=counts, total_relational_rows=sum(counts.values()),
                    pickup_month_counts=dict(db.execute(
                        'SELECT substr(pickup_date,1,7),COUNT(*) FROM shipments GROUP BY 1')),
                    customer_counts=dict(db.execute('SELECT customer_id,COUNT(*) FROM orders GROUP BY 1')),
                    carrier_counts=dict(db.execute('SELECT carrier_id,COUNT(*) FROM shipments GROUP BY 1')),
                    candidate_carriers_for_customer=dict(db.execute(
                        'SELECT carrier_id,COUNT(*) FROM vw_freight_cost_analysis WHERE customer_id=? '
                        'AND pickup_date BETWEEN ? AND ? GROUP BY 1', ('C1', START.isoformat(), END.isoformat()))))


def date_plans(store):
    with store.transaction() as db:
        assert db.execute('PRAGMA query_only').fetchone()[0] == 1
        plans = []
        for view, column in sorted({(spec.view, spec.date_column) for spec in SPECS.values()}):
            args = ('2026-01-01', '2026-01-31', '2025-12-01', '2025-12-31')
            raw = 'SELECT * FROM ' + view
            bounded = raw + f' WHERE ({column} BETWEEN ? AND ? OR {column} BETWEEN ? AND ? OR {column} IS NULL)'
            plans.append(dict(view=view, column=column, params=args,
                              unbounded=[tuple(row) for row in db.execute('EXPLAIN QUERY PLAN ' + raw)],
                              bounded=[tuple(row) for row in db.execute('EXPLAIN QUERY PLAN ' + bounded, args)],
                              unbounded_rows=db.execute(f'SELECT COUNT(*) FROM ({raw})').fetchone()[0],
                              bounded_rows=db.execute(f'SELECT COUNT(*) FROM ({bounded})', args).fetchone()[0]))
        return plans


def operations(engine):
    kpi = AnalyticsOperationType.KPI_VALUE
    otif = AnalyticsQueryRequest(kpi, kpi_key='otif_pct')
    filtered = AnalyticsQueryRequest(kpi, kpi_key='otif_pct', filters=AnalyticsFilters(customer_ids=('C1',)))
    carrier_filters = AnalyticsFilters(start_date=START, end_date=END, customer_ids=('C1',),
                                       carrier_ids=('CAR1', 'CAR2'), origin='Pune', destination='Mumbai')
    comparison = AnalyticsQueryRequest(AnalyticsOperationType.COMPARE_CARRIERS, filters=carrier_filters,
                                       priority='balanced', common_currency_confirmed=True)
    recommendation = AnalyticsQueryRequest(AnalyticsOperationType.COMPARE_CARRIERS, filters=carrier_filters,
                                           priority='cost', common_currency_confirmed=True)
    period = resolve_period_specification(start=START, end=END, clock=lambda: END)
    diagnostic = AnalyticsQueryRequest(AnalyticsOperationType.DIAGNOSE_KPI, kpi_key='otif_pct',
                                       dimension=BreakdownDimension.CUSTOMER, period_spec=period,
                                       filters=AnalyticsFilters(start_date=START, end_date=END))
    rolling = _rolling_freight_request()
    local = AnalyticsQueryRequest(kpi, kpi_key='otif_pct', period_spec=period,
                                 filters=AnalyticsFilters(start_date=START, end_date=END))
    for name, request in [('single_kpi', otif), ('customer_kpi', filtered), ('carrier_comparison', comparison),
                          ('carrier_recommendation', recommendation), ('diagnostic', diagnostic), ('rolling', rolling)]:
        yield name, request, lambda request=request: engine.execute(request)
    yield 'freshness', None, engine.get_freshness
    conversation = ConversationService(engine, interpreter=None, clock=lambda: END)
    yield 'local_turn', local, lambda: conversation.submit_local('otif_pct', START, END, 'benchmark-turn', SessionContext())


def wal_size(store):
    path = store.path.with_name(store.path.name + '-wal')
    return path.stat().st_size if path.exists() else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('before', 'after'))
    parser.add_argument('fixture', type=Path)
    args = parser.parse_args()
    parent = Path('/home/susil/sca_workspace/temp').resolve(strict=True)
    fixture = args.fixture.resolve(strict=True)
    if fixture.parent != parent or not fixture.name.startswith('chatbot-m6-opt-stage2.') or fixture.stat().st_mode & 0o077:
        raise ValueError('Use a new private Stage 2 fixture under the approved workspace')
    store = SQLiteOperationalStore(fixture / 'permanent' / 'business.sqlite', fixture / 'permanent',
                                   fixture / 'scratch', journal_mode='WAL')
    print(json.dumps(dict(phase=args.phase, python=platform.python_version(), sqlite=sqlite3.sqlite_version,
                          system=platform.platform(), initial_memory=guard(), fixture=str(fixture))), flush=True)
    if args.phase == 'before':
        if any(fixture.iterdir()):
            raise ValueError('The before run requires an empty fixture directory')
        setup(store)
    before_hash = digest(store.path)
    with store.transaction() as db:
        # The sentinel reader also keeps WAL and SHM observable for the read workload.
        assert db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
        with store.transaction(write=True):
            assert db.execute('SELECT COUNT(*) FROM ingestion_runs').fetchone()[0] == 1
        print(json.dumps(dict(fixture_info=fixture_info(store), sha256=before_hash,
                              wal_bytes=wal_size(store), read_during_reserved_writer=True)), flush=True)
        if args.phase == 'before':
            print(json.dumps(dict(date_plans=date_plans(store))), flush=True)
        engine = ReadOnlyAnalyticsEngine(store)
        for name, request, operation in operations(engine):
            warm = operation()
            if name == 'local_turn' and (warm.clarification or warm.evidence is None):
                raise RuntimeError('Local turn did not execute analytics')
            # Capture complete warm outputs for parity, ignoring only the wall-clock capture time.
            payload = asdict(warm)
            payload.pop('captured_at_utc', None)
            if name == 'local_turn':
                payload['evidence'].pop('captured_at_utc', None)
            output_sha = sha256(json.dumps(payload, default=str, sort_keys=True).encode()).hexdigest()
            samples = []
            wal_before = wal_size(store)
            for _ in range(ITERATIONS):
                guard()
                start = perf_counter()
                operation()
                samples.append(perf_counter() - start)
            print(json.dumps(dict(operation=name, request=asdict(request) if request else None,
                                  p50=median(samples), p95=sorted(samples)[ceil(.95 * len(samples)) - 1],
                                  max=max(samples), samples=samples, output_sha256=output_sha,
                                  wal_before=wal_before, wal_after=wal_size(store), memory=guard()),
                             default=str), flush=True)
    print(json.dumps(dict(final_memory=guard(), sha256_after=digest(store.path))), flush=True)


if __name__ == '__main__':
    def offline(*args, **kwargs):
        raise RuntimeError('The performance harness is offline')

    with patch.object(socket.socket, 'connect', offline), patch.object(socket.socket, 'connect_ex', offline):
        main()
