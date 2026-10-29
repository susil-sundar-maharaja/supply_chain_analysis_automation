"""Linux S6 harness. Default is read-only preflight; 100K needs --execute-100k.

No default application paths/dotenv are used by workers. Artifacts remain in a
unique private home directory, including failures. --discard-on-success removes
only this invocation's data after both child processes have exited; reports stay.
Sampling is every 250 ms: short peaks can be missed. ru_maxrss also captures the
kernel RSS high-water mark. CPU percent uses one logical core as 100%.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, is_dataclass
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT))
SAMPLE = PROJECT/'data/sample/manufacturing_supply_chain_100k.csv'
MANIFEST = PROJECT/'data/sample/manufacturing_supply_chain_100k_issue_manifest.csv'
HASHES = ('d8193fa7d133358e5e2d55bac591961bdf64f5e5521760607a1bed5c49a2fc1d',
          '78ac7f7cb9fd6cf8f56993547c6c5e045962520b96e754f610c11c5967829f4d')
GIB = 1024**3


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024**2), b''):
            h.update(block)
    return h.hexdigest()


def encode(value):
    if is_dataclass(value):
        return asdict(value)
    return str(value)


def save(path, value):
    path.write_text(json.dumps(value, default=encode, indent=2)+'\n')


def available_ram():
    lines = Path('/proc/meminfo').read_text().splitlines()
    return int(next(line.split()[1] for line in lines if line.startswith('MemAvailable:')))*1024


def preflight():
    require(sys.platform == 'linux', 'S6 resource sampler requires Linux /proc')
    from supply_chain_analytics.config.settings import Settings
    from supply_chain_analytics.etl import spool
    # Explicit constructor values avoid environmental backend/path overrides.
    defaults = Settings()
    require(defaults.application_backend == 'sqlite', 'SQLite default unavailable')
    spool._verify_ntfs(Path.home())
    spool._acl(Path.home(), parent=True)
    fixtures = []
    for path, expected, rows, columns in zip((SAMPLE, MANIFEST), HASHES, (100000, 6000), (69, 3), strict=True):
        require(path.is_file() and not path.is_symlink(), 'Original fixture missing or linked')
        actual = digest(path)
        require(actual == expected, 'Original fixture hash differs; never regenerate')
        with path.open(newline='') as stream:
            reader = csv.reader(stream)
            require(len(next(reader)) == columns, 'Fixture columns differ')
            count = sum(1 for _ in reader)
        require(count == rows, 'Fixture row count differs')
        fixtures.append(dict(path=str(path), rows=count, bytes=path.stat().st_size, sha256=actual))
    ram, disk = available_ram(), shutil.disk_usage(Path.home()).free
    require(ram >= 2*GIB, 'Need at least 2 GiB available RAM before execution')
    require(disk >= 8*GIB, 'Need at least 8 GiB free disk before execution')
    return dict(fixtures=fixtures, available_ram_bytes=ram, free_disk_bytes=disk,
                sample_interval_seconds=.25, source_ceiling=5000, internal_ceiling=128,
                stop_below_available_ram_bytes=512*1024**2, stop_below_free_disk_bytes=2*GIB,
                max_phase_seconds=3600, backend='sqlite', execution_performed=False)


def offline():
    def forbidden(*args, **kwargs):
        raise RuntimeError('S6 prohibits network, PostgreSQL and provider connections')
    socket.socket.connect = forbidden
    socket.socket.connect_ex = forbidden
    socket.create_connection = forbidden
    import psycopg
    psycopg.connect = forbidden
    psycopg.Connection.connect = forbidden
    import groq
    groq.Groq = forbidden
    groq.AsyncGroq = forbidden


def settings_for(root):
    from supply_chain_analytics.config.settings import Settings
    # Clear inherited settings and secrets; leave unrelated OS/runtime variables.
    for name in tuple(os.environ):
        if name.startswith(('SCA_', 'ETL_', 'GROQ_', 'AUTOMATIC_AI_', 'DATABASE_URL')):
            os.environ.pop(name, None)
    return Settings(_env_file=None, SCA_BACKEND='sqlite', SCA_SQLITE_PATH=root/'data/database/application.sqlite',
        SCA_SQLITE_ROOT=root/'data/database', SCA_SQLITE_SCRATCH_ROOT=root/'data/scratch',
        ETL_SCRATCH_FOLDER=root/'data/scratch', INPUT_FOLDER=root/'data/inbox',
        ARCHIVE_FOLDER=root/'data/archive', REJECTED_FOLDER=root/'data/rejected',
        LOG_FOLDER=root/'data/logs', AUTOMATIC_AI_GENERATION=False, ETL_SOURCE_CHUNK_ROWS=5000,
        FILE_STABILITY_INTERVAL_SECONDS=.01, FILE_STABILITY_REQUIRED_CHECKS=2,
        FILE_STABILITY_TIMEOUT_SECONDS=2, SCA_SQLITE_JOURNAL_MODE='WAL')


def snapshot(store):
    from supply_chain_analytics.loading.repository import DATABASE_SPECS
    from supply_chain_analytics.database.sqlite_schema import OPERATIONAL_TABLES
    results = {}
    with store.transaction() as db:
        require(db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok', 'Integrity failure')
        require(db.execute('PRAGMA foreign_key_check').fetchone() is None, 'FK failure')
        require(db.execute('PRAGMA temp_store').fetchone()[0] == 1, 'Temp store must be FILE')
        for name in [*(spec.name for spec in DATABASE_SPECS), *OPERATIONAL_TABLES]:
            h, count = hashlib.sha256(), 0
            for row in db.execute(f'SELECT * FROM {name} ORDER BY 1'):
                h.update(json.dumps(tuple(row), separators=(',', ':')).encode()+b'\n')
                count += 1
            results[name] = dict(rows=count, sha256=h.hexdigest())
    return results


def source_duplicate_oracle(db, source):
    """Index exact CSV values in source order, without application DQ decisions.

    Full serialized values (not just a hash or business key) identify a group.
    Row numbers include the header, matching the source/DQ contract. This is an
    independent test oracle for the frozen sample's raw exact duplicates; it
    does not implement canonical normalization or production business rules.
    """
    db.executescript(
        'CREATE TABLE raw_groups (payload TEXT PRIMARY KEY, first_row INTEGER) WITHOUT ROWID;'
        'CREATE TABLE source_rows (rownum INTEGER PRIMARY KEY, first_row INTEGER);'
        'CREATE INDEX source_group ON source_rows(first_row);')
    with source.open(newline='') as stream:
        reader = csv.reader(stream)
        header = next(reader)
        for number, values in enumerate(reader, 2):
            require(len(values) == len(header), 'Source oracle column mismatch')
            payload = json.dumps(values, ensure_ascii=False, separators=(',', ':'))
            db.execute('INSERT OR IGNORE INTO raw_groups VALUES (?,?)', (payload, number))
            first = db.execute('SELECT first_row FROM raw_groups WHERE payload=?', (payload,)).fetchone()[0]
            db.execute('INSERT INTO source_rows VALUES (?,?)', (number, first))


def check_duplicate_oracle(db, duplicate_count):
    """Require exactly the later occurrences, once each, with the right DQ action."""
    expected = iter(db.execute('SELECT rownum FROM source_rows WHERE rownum<>first_row ORDER BY rownum'))
    count = 0
    for rownum, rule, action in db.execute(
            "SELECT source_row_number,rule_code,action FROM events "
            "WHERE rule_code='EXACT_DUPLICATE' OR action='REMOVE_DUPLICATE' "
            'ORDER BY source_row_number'):
        require(rule == 'EXACT_DUPLICATE' and action == 'REMOVE_DUPLICATE', 'Duplicate DQ action mismatch')
        require((rownum,) == next(expected, None), 'Duplicate source-order disposition mismatch')
        count += 1
    require(next(expected, None) is None, 'Missing later-occurrence duplicate evidence')
    require(count == duplicate_count, 'Duplicate reconciliation mismatch')
    return count


def duplicate_manifest_coverage(db):
    """Manifest marks an injected copy, which may precede its original after shuffle."""
    total = matched = retained_first = 0
    for number, in db.execute("SELECT DISTINCT rownum FROM manifest WHERE issue='duplicate_row'"):
        total += 1
        group = db.execute('SELECT first_row FROM source_rows WHERE rownum=?', (number,)).fetchone()
        require(group is not None, 'Duplicate manifest row outside source')
        members = db.execute('SELECT count(*) FROM source_rows WHERE first_row=?', group).fetchone()[0]
        require(members > 1, 'Duplicate manifest row has no exact peer')
        matched += 1
        retained_first += number == group[0]
    return dict(total=total, matched=matched, retained_first=retained_first,
                removed_later=matched-retained_first)


def oracle_checks(store, root, run, source, *, smoke):
    """Disk-backed key and manifest oracle, separate from application records."""
    from supply_chain_analytics.loading.repository import DATABASE_SPECS
    db = sqlite3.connect(root/'data/oracle.sqlite')
    try:
        db.executescript('PRAGMA temp_store=FILE; PRAGMA cache_size=-2048; PRAGMA mmap_size=0;'
                         'CREATE TABLE excluded (rownum INTEGER PRIMARY KEY);'
                         'CREATE TABLE manifest (rownum INTEGER, issue TEXT, field TEXT);'
                         'CREATE TABLE events (source_row_number INTEGER, rule_code TEXT, action TEXT);'
                         'CREATE INDEX event_lookup ON events(source_row_number,rule_code);')
        for spec in DATABASE_SPECS:
            db.execute(f'CREATE TABLE keys_{spec.name} (key TEXT PRIMARY KEY) WITHOUT ROWID')
        with store.transaction() as app:
            for spec in DATABASE_SPECS:
                lineage = ('first_seen_run_id','last_seen_run_id') if spec.master else ('ingestion_run_id',)
                for column in lineage:
                    require(app.execute(f'SELECT 1 FROM {spec.name} WHERE {column}<>? OR {column} IS NULL LIMIT 1', (str(run),)).fetchone() is None, 'Lineage mismatch')
            receipt = dict(app.execute('SELECT * FROM ingestion_runs WHERE ingestion_run_id=?',(str(run),)).fetchone())
            checkpoint = dict(app.execute('SELECT * FROM etl_checkpoints WHERE ingestion_run_id=?',(str(run),)).fetchone())
            db.executemany('INSERT INTO events VALUES (?,?,?)', app.execute(
                'SELECT source_row_number,rule_code,action FROM data_quality_events WHERE ingestion_run_id=?', (str(run),)))
            source_count = receipt['source_row_count']
            require(source_count == (15 if smoke else 100000), 'Source count mismatch')
            require(source_count == sum(receipt[key] for key in ('accepted_row_count','quarantined_row_count','duplicate_row_count')), 'Reconciliation failure')
            if not smoke:
                source_duplicate_oracle(db, source)
                require(db.execute('SELECT count(*) FROM source_rows').fetchone()[0] == source_count, 'Independent source count mismatch')
                check_duplicate_oracle(db, receipt['duplicate_row_count'])
                # Derive duplicate exclusions from raw CSV equality, not the
                # application's removal events. Quarantine retains its own DQ.
                db.execute('INSERT INTO excluded SELECT rownum FROM source_rows WHERE rownum<>first_row')
            db.execute("INSERT OR IGNORE INTO excluded SELECT source_row_number FROM events "
                       "WHERE action IN ('REMOVE_DUPLICATE','QUARANTINE') AND source_row_number IS NOT NULL")
            for key in ('source_row_count','accepted_row_count','quarantined_row_count','duplicate_row_count'):
                require(checkpoint[key] == receipt[key], 'Checkpoint reconciliation mismatch')
            require(db.execute('SELECT count(*) FROM events').fetchone()[0] == checkpoint['dq_event_count'], 'DQ event count mismatch')
            accepted = 0
            excluded = iter(db.execute('SELECT rownum FROM excluded ORDER BY rownum'))
            next_excluded = next(excluded, (None,))[0]
            with source.open(newline='') as stream:
                for number, row in enumerate(csv.DictReader(stream), 2):
                    if number == next_excluded:
                        next_excluded = next(excluded, (None,))[0]
                        continue
                    accepted += 1
                    for spec in DATABASE_SPECS:
                        key = row[spec.key].strip()
                        require(key, 'Accepted source has blank key')
                        db.execute(f'INSERT OR IGNORE INTO keys_{spec.name} VALUES (?)', (key,))
            require(accepted == receipt['accepted_row_count'], 'Source disposition mismatch')
            counts = {}
            for spec in DATABASE_SPECS:
                expected = db.execute(f'SELECT count(*) FROM keys_{spec.name}').fetchone()[0]
                actual = app.execute(f'SELECT count(*) FROM {spec.name}').fetchone()[0]
                require(actual == expected, 'Table count mismatch: '+spec.name)
                left = iter(db.execute(f'SELECT key FROM keys_{spec.name} ORDER BY key'))
                for row in app.execute(f'SELECT {spec.key} FROM {spec.name} ORDER BY {spec.key}'):
                    require(tuple(row) == next(left, None), 'Business key mismatch')
                require(next(left, None) is None, 'Missing business keys')
                counts[spec.name] = dict(actual=actual, expected=expected)
            coverage = {}
            if not smoke:
                with MANIFEST.open(newline='') as stream:
                    db.executemany('INSERT INTO manifest VALUES (?,?,?)', ((int(r['row_number']),r['issue_type'],r['column']) for r in csv.DictReader(stream)))
                # Test-only manifest is loaded into this oracle AFTER business processing.
                coverage['duplicate_row'] = duplicate_manifest_coverage(db)
                for issue, rule in [('missing_value',None),('outlier','OUTLIER_FLAG')]:
                    total = matched = 0
                    for number, in db.execute('SELECT DISTINCT rownum FROM manifest WHERE issue=?',(issue,)):
                        total += 1
                        sql = 'SELECT 1 FROM events WHERE source_row_number=?'
                        params = [number]
                        if rule:
                            sql += ' AND rule_code=?'; params.append(rule)
                        matched += db.execute(sql+' LIMIT 1', params).fetchone() is not None
                    coverage[issue] = dict(total=total, matched=matched)
                require(coverage['duplicate_row']['matched'] == coverage['duplicate_row']['total'] == receipt['duplicate_row_count'], 'Duplicate manifest mismatch')
                require(coverage['missing_value']['matched'] == coverage['missing_value']['total'], 'Missing-value evidence absent')
                require(coverage['outlier']['matched'] > 0, 'No planted outlier evidence')
            groups = [dict(r) for r in app.execute('SELECT rule_code,action,count(*) AS count FROM data_quality_events GROUP BY rule_code,action')]
        return dict(tables=counts, receipt=receipt, checkpoint=checkpoint, manifest_coverage=coverage, dq_groups=groups)
    finally:
        db.close()


def worker(root, phase, smoke, token):
    require(root.parent == Path.home() and root.name.startswith('sca-s6-') and not root.is_symlink(), 'Invalid test root')
    require(json.loads((root/'ownership.json').read_text()) == dict(token=token, project=str(PROJECT)), 'Ownership mismatch')
    offline()
    settings = settings_for(root)
    from supply_chain_analytics.sqlite_ops.configuration import configured_store, initialize_configured_database
    from supply_chain_analytics.ingestion.folder_watcher import create_watcher
    from supply_chain_analytics.sqlite_ops.orchestration import SQLiteOrchestrationService
    from supply_chain_analytics.sqlite_ops.kpi import SQLiteKPIService
    store = configured_store(settings)
    from supply_chain_analytics.etl import spool, batch_pipeline
    for path in (settings.input_folder, settings.archive_folder, settings.rejected_folder):
        spool._prepare_root(path)
    observed = dict(source_chunks=0, max_source_rows=0)
    original_reader = batch_pipeline.iter_raw_csv
    def bounded_reader(*args, **kwargs):
        for frame in original_reader(*args, **kwargs):
            require(0 < len(frame) <= 128, 'Internal chunk ceiling exceeded')
            observed['source_chunks'] += 1
            observed['max_source_rows'] = max(observed['max_source_rows'],len(frame))
            yield frame
    batch_pipeline.iter_raw_csv = bounded_reader
    output, timings = {}, {}
    started = time.monotonic()
    def timed(name, call):
        then = time.monotonic()
        result = call()
        timings[name] = time.monotonic()-then
        return result
    if phase == 'load':
        initialize_configured_database(settings)
    watcher, engine = create_watcher(settings)
    require(engine is None, 'PostgreSQL engine constructed')
    owner = watcher.pipeline_worker.owner
    with owner:
        active = owner.store
        if phase == 'load':
            watcher.service.ensure_directories()
            source = settings.input_folder/'source.csv'
            if smoke:
                from tests.sqlite_poc.run_small_parity import fixture_rows
                from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS
                with source.open('x', newline='') as stream:
                    writer = csv.DictWriter(stream, fieldnames=CANONICAL_COLUMNS)
                    writer.writeheader(); writer.writerows(fixture_rows())
            else:
                shutil.copyfile(SAMPLE, source)
            receipt = timed('folder_intake', lambda: watcher.service.process(source))
            require(receipt.ready_for_future_etl and receipt.run_id, 'Intake failed')
            run = receipt.run_id
            source = next(settings.archive_folder.rglob('*.csv'))
            (root/'run-id').write_text(str(run))
            result = timed('bounded_m4_m5', lambda: owner.process(run))
            output['processing'] = result
            require(result.batch_status.value == 'READY_FOR_LOADING', 'Batch rejected')
            service = SQLiteOrchestrationService(owner, settings)
            timed('orchestration_complete', lambda: service.process_run(run))
            output['oracle'] = timed('oracle_checks', lambda: oracle_checks(active, root, run, source, smoke=smoke))
        else:
            from uuid import UUID
            run = UUID((root/'run-id').read_text())
            before = snapshot(active)
            result = timed('replay', lambda: owner.process(run))
            require(result.replay and snapshot(active) == before, 'Replay modified durable state')
            source = settings.input_folder/'duplicate.csv'
            archived = next(settings.archive_folder.rglob('*.csv'))
            shutil.copyfile(archived, source)
            receipt = timed('duplicate_intake', lambda: watcher.service.process(source))
            require(receipt.status == 'DUPLICATE', 'Repeated content not classified duplicate')
            after = snapshot(active)
            for name in before:
                if name != 'ingestion_runs':
                    require(before[name] == after[name], 'Duplicate intake changed '+name)
        bundle = timed('all_twenty_kpis', lambda: SQLiteKPIService(active).get_executive_kpis())
        require(len(bundle.results) == 20, 'KPI contract incomplete')
        output['kpis'] = bundle
        if phase == 'replay':
            previous = json.loads((root/'load.json').read_text())
            require(json.loads(json.dumps(bundle, default=encode)) == previous['kpis'], 'KPI replay mismatch')
        # Explicit store prevents environment/dotenv configuration from escaping isolation.
        from supply_chain_analytics.dashboard.sqlite_backend import dashboard_snapshot
        from supply_chain_analytics.dashboard import queries
        from supply_chain_analytics.kpi.models import AnalyticsFilters, TrendInterval
        with dashboard_snapshot(active):
            filters = AnalyticsFilters()
            for name, call in [('executive_query',lambda:queries.get_executive_kpis(filters)),
                ('otif_trend',lambda:queries.get_otif_trend(filters,TrendInterval.MONTH)),
                ('filter_options',lambda:queries.get_filter_options('Executive Overview')),
                ('dq_evidence',lambda:queries.get_recent_dq_events(run))]:
                timed('dashboard_'+name, call)
        # Local Streamlit test runtime measures complete page rendering, no HTTP/provider calls.
        from streamlit.testing.v1 import AppTest
        from supply_chain_analytics.dashboard import sqlite_backend
        from supply_chain_analytics.dashboard.app import PAGES_DIR, NAVIGATION
        sqlite_backend.configured_store = lambda: store
        sqlite_backend.sqlite_selected = lambda: True
        app = AppTest.from_file(str(PAGES_DIR.parent/'app.py'), default_timeout=120)
        timed('render_Executive Overview', app.run)
        require(not app.exception and not app.error, 'Executive page failed')
        for title, filename, _ in NAVIGATION[1:]:
            timed('render_'+title, lambda filename=filename:app.switch_page('pages/'+filename).run())
            require(not app.exception and not app.error, 'Page failed: '+title)
        output['snapshot'] = snapshot(active)
    require(observed['source_chunks'] > 0, 'Bounded source reader not exercised')
    output.update(observed_chunks=observed, timings_seconds=timings, duration_seconds=time.monotonic()-started,
                  cpu_seconds=time.process_time(), max_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024)
    save(root/(phase+'.json'), output)


def sample(pid, root):
    values = dict(available_ram_bytes=available_ram(), free_disk_bytes=shutil.disk_usage(root).free)
    try:
        smaps = Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines()
        memory = {line.split(':')[0]:int(line.split()[1])*1024 for line in smaps if ':' in line and line.split()[1].isdigit()}
        values['rss_bytes'] = memory.get('Rss',0)
        values['private_bytes'] = sum(memory.get(k,0) for k in ('Private_Clean','Private_Dirty','Private_Hugetlb'))
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()
        values['cpu_seconds'] = (int(fields[11])+int(fields[12]))/os.sysconf('SC_CLK_TCK')
        values['swap_bytes'] = next((int(line.split()[1])*1024 for line in Path(f'/proc/{pid}/status').read_text().splitlines() if line.startswith('VmSwap:')),0)
    except (OSError, ValueError):
        pass
    sizes = dict(database=0, wal=0, scratch=0, temporary=0, other=0)
    seen = set()
    def record(path, label):
        try:
            st = path.stat()
            identity = (st.st_dev,st.st_ino)
            if not __import__('stat').S_ISREG(st.st_mode) or identity in seen:
                return
            seen.add(identity)
            sizes[label] += max(st.st_size, st.st_blocks*512)
        except OSError:
            pass
    for path in (root/'data').rglob('*'):
        if path.is_file():
            relative = path.relative_to(root/'data')
            label = ('scratch' if relative.parts[0]=='scratch' else
                     'wal' if path.name.endswith(('-wal','-shm')) else
                     'database' if path.name=='application.sqlite' else
                     'temporary' if relative.parts[0]=='temp' else 'other')
            record(path,label)
    # Includes open, unlinked SQLite sort/stage files absent from directory scans.
    try:
        for fd in Path(f'/proc/{pid}/fd').iterdir():
            target = os.readlink(fd)
            if target.startswith(str(root)):
                record(fd,'temporary')
    except OSError:
        pass
    values.update({key+'_disk_bytes':value for key,value in sizes.items()})
    values['total_test_disk_bytes'] = sum(sizes.values())
    return values


def execute(info, *, smoke=False, discard=False):
    root = Path(tempfile.mkdtemp(prefix='sca-s6-', dir=Path.home()))
    token = uuid4().hex
    save(root/'ownership.json',dict(token=token, project=str(PROJECT)))
    save(root/'preflight.json',info)
    (root/'data').mkdir(mode=0o700)
    (root/'data/temp').mkdir(mode=0o700)
    env = os.environ.copy()
    env.update(SQLITE_TMPDIR=str(root/'data/temp'), TMPDIR=str(root/'data/temp'), PYTHONDONTWRITEBYTECODE='1')
    print('Artifacts: '+str(root), flush=True)
    overall = time.monotonic()
    try:
        for phase in ('load','replay'):
            start = time.monotonic()
            command = [sys.executable,str(Path(__file__).resolve()),'--worker',str(root),'--phase',phase,'--token',token]
            if smoke:
                command.append('--smoke-worker')
            with (root/(phase+'.log')).open('x') as log, (root/(phase+'-samples.jsonl')).open('x') as samples:
                child = subprocess.Popen(command,cwd=PROJECT,env=env,stdout=log,stderr=subprocess.STDOUT)
                previous_cpu, previous_wall = None, start
                abort = None
                try:
                    while child.poll() is None:
                        now = time.monotonic()
                        data = sample(child.pid,root)
                        cpu = data.get('cpu_seconds',previous_cpu or 0.)
                        now = time.monotonic()
                        percent = 0. if previous_cpu is None else 100*(cpu-previous_cpu)/max(now-previous_wall,.001)
                        data.update(elapsed_seconds=now-start,cpu_percent=percent)
                        previous_cpu, previous_wall = cpu, now
                        samples.write(json.dumps(data)+'\n'); samples.flush()
                        if data['available_ram_bytes'] < 512*1024**2 or data['free_disk_bytes'] < 2*GIB or now-start > 3600:
                            abort = 'RAM/disk/time safety floor reached'
                            break
                        time.sleep(.25)
                finally:
                    if child.poll() is None:
                        child.send_signal(signal.SIGINT)
                        try:
                            child.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            child.terminate()
                            try:
                                child.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                child.kill(); child.wait()
                samples.write(json.dumps(sample(child.pid,root))+'\n')
                require(not abort and child.returncode == 0, abort or f'{phase} failed; inspect retained log')
        peaks, minima = {}, {}
        for phase in ('load','replay'):
            for line in (root/(phase+'-samples.jsonl')).open():
                for key,value in json.loads(line).items():
                    if key in ('available_ram_bytes','free_disk_bytes'):
                        minima[key] = min(minima.get(key,value),value)
                    else:
                        peaks[key] = max(peaks.get(key,value),value)
        for path, expected in zip((SAMPLE,MANIFEST),HASHES,strict=True):
            require(digest(path)==expected,'Original fixture changed during verification')
        phase_results = {phase:json.loads((root/(phase+'.json')).read_text()) for phase in ('load','replay')}
        save(root/'summary.json',dict(status='PASS', smoke_only=smoke, elapsed_seconds=time.monotonic()-overall,
            total_worker_cpu_seconds=sum(item['cpu_seconds'] for item in phase_results.values()),
            kernel_max_rss_bytes=max(item['max_rss_bytes'] for item in phase_results.values()),
            sampled_peaks=peaks, sampled_minima=minima, provisional_private_075_gib_target_met=peaks.get('private_bytes',0)<=.75*GIB,
            limitations=['250-ms sampled disk/private peaks may miss short spikes',
                        'CPU/RAM exclude supervisor; no database server process exists',
                        'Page timing is local AppTest rendering, not HTTP/browser latency',
                        'KPI formula correctness relies on accepted formula tests; 100K results checked across process restart/replay']))
        if discard:
            require(json.loads((root/'ownership.json').read_text())['token']==token,'Cleanup ownership mismatch')
            require(not any(p.is_symlink() for p in (root/'data').rglob('*')),'Cleanup refuses links')
            shutil.rmtree(root/'data')
        print('PASS; reports: '+str(root/'summary.json'))
    except BaseException:
        save(root/'failure.json',dict(status='FAIL', artifacts_retained=True, traceback=traceback.format_exc()))
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--execute-100k',action='store_true')
    group.add_argument('--smoke',action='store_true',help='15-row synthetic harness check, never the 100K workload')
    parser.add_argument('--discard-on-success',action='store_true')
    parser.add_argument('--worker',type=Path,help=argparse.SUPPRESS)
    parser.add_argument('--phase',choices=('load','replay'),help=argparse.SUPPRESS)
    parser.add_argument('--token',help=argparse.SUPPRESS)
    parser.add_argument('--smoke-worker',action='store_true',help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.umask(0o077)
    if args.worker:
        worker(args.worker,args.phase,args.smoke_worker,args.token)
        return
    info = preflight()
    if args.execute_100k or args.smoke:
        execute(info,smoke=args.smoke,discard=args.discard_on_success)
    else:
        print(json.dumps(info,indent=2))


if __name__ == '__main__':
    main()
