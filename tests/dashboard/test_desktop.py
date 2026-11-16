"""Linux launcher contracts and one real disposable loopback lifecycle smoke test."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import time

import pytest

from supply_chain_analytics.dashboard import desktop


@pytest.fixture(autouse=True)
def sqlite_only(monkeypatch):
    monkeypatch.setenv('SCA_BACKEND', 'sqlite')
    monkeypatch.setenv('AUTOMATIC_AI_GENERATION', 'false')
    monkeypatch.delenv('SCA_DESKTOP_RUNTIME', raising=False)


def test_kernel_lock_serializes_clicks_and_recovers_after_close(tmp_path):
    root = tmp_path / 'session'
    with desktop.launch_lock(root) as first:
        assert first is not None
        with desktop.launch_lock(root) as second:
            assert second is None
    with desktop.launch_lock(root) as restarted:
        assert restarted is not None
    assert root.stat().st_mode & 0o777 == 0o700
    assert (root/'session.lock').stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('kind', ['root-link', 'unsafe-root', 'lock-link', 'unsafe-lock'])
def test_unsafe_state_is_refused(tmp_path, kind):
    root = tmp_path / 'session'
    root.mkdir(mode=0o700)
    if kind == 'root-link':
        alias = tmp_path / 'alias'
        alias.symlink_to(root)
        root = alias
    elif kind == 'unsafe-root':
        root.chmod(0o755)
    elif kind == 'lock-link':
        (root/'session.lock').symlink_to(tmp_path/'untouched')
    else:
        (root/'session.lock').touch(mode=0o644)
        (root/'session.lock').chmod(0o644)
    with pytest.raises((desktop.LauncherError, OSError)):
        with desktop.launch_lock(root):
            pytest.fail('Unsafe state accepted')
    assert not (tmp_path/'untouched').exists()


def test_repeated_click_reuses_session_without_validation_or_spawn(tmp_path, monkeypatch):
    root = tmp_path/'runtime'
    monkeypatch.setattr(desktop, 'validate_database', lambda **kw: pytest.fail('Unexpected startup'))
    monkeypatch.setattr(desktop, 'wait_ready', lambda root, **kw: {'status':'ready'})
    with desktop.launch_lock(root):
        assert desktop.launch(root) == {'status':'ready'}


def test_browser_opens_only_on_ready(tmp_path, monkeypatch):
    states = iter([{'status':'starting'}, {'status':'ready','url':'http://127.0.0.1:1234'}])
    seen = []
    monkeypatch.setattr(desktop, 'request', lambda root: next(states))
    monkeypatch.setattr(desktop.time, 'sleep', lambda *_: None)
    monkeypatch.setattr(desktop, 'open_browser', seen.append)
    with desktop.launch_lock(tmp_path):
        desktop.wait_ready(tmp_path, browser=True)
    assert seen == ['http://127.0.0.1:1234']


def test_shutdown_in_progress_is_not_restarted(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, 'request', lambda root: {'status':'stopping'})
    with pytest.raises(desktop.LauncherError, match='shutdown'):
        desktop.wait_ready(tmp_path, browser=False)


def test_failed_start_is_reported_promptly(tmp_path, monkeypatch):
    def missing(*_):
        raise FileNotFoundError()
    monkeypatch.setattr(desktop, 'request', missing)
    with pytest.raises(desktop.LauncherError, match='startup failed'):
        desktop.wait_ready(tmp_path, browser=False)


def test_stop_during_start_does_not_claim_success(tmp_path, monkeypatch):
    def missing(*_):
        raise FileNotFoundError()
    monkeypatch.setattr(desktop, 'request', missing)
    with desktop.launch_lock(tmp_path):
        with pytest.raises(desktop.LauncherError, match='starting'):
            desktop.stop_application(tmp_path)
    desktop.stop_application(tmp_path)  # stopped already, harmless


def test_sqlite_environment_and_no_automatic_ai(tmp_path, monkeypatch):
    monkeypatch.setenv('SCA_BACKEND', 'postgresql')
    monkeypatch.setenv('AUTOMATIC_AI_GENERATION', 'true')
    env = desktop.child_environment(tmp_path)
    assert env['SCA_BACKEND'] == 'sqlite'
    assert env['AUTOMATIC_AI_GENERATION'] == 'false'
    assert env['STREAMLIT_BROWSER_GATHER_USAGE_STATS'] == 'false'
    assert env['LOG_FOLDER'] == str(tmp_path/'logs')


def test_desktop_entry_and_special_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, 'PROJECT', Path('/some path/100%/$project'))
    entry = desktop.desktop_entry()
    assert 'Terminal=false' in entry and '100%%' in entry
    assert '\\$project' in entry and '--stop' in entry and '--restart' in entry
    assert 'autostart' not in entry and '/.venv/bin/python"' in entry
    path = tmp_path/'app.desktop'
    path.write_text(entry)
    result = subprocess.run(['desktop-file-validate', str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('answer', [0, 1])
def test_missing_database_setup_requires_explicit_choice(tmp_path, monkeypatch, answer):
    from supply_chain_analytics.config import settings
    from supply_chain_analytics.sqlite_ops import configuration
    configured = settings.Settings(_env_file=None, sqlite_path=tmp_path/'db.sqlite')
    monkeypatch.setattr(settings, 'Settings', lambda: configured)
    monkeypatch.setattr(desktop.subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess(a, answer))
    created = []
    monkeypatch.setattr(configuration, 'initialize_configured_database', lambda s: created.append(s))
    class Store:
        def transaction(self):
            from contextlib import nullcontext
            return nullcontext()
    monkeypatch.setattr(configuration, 'configured_store', lambda s: Store())
    if answer:
        with pytest.raises(desktop.LauncherError, match='cancelled'):
            desktop.validate_database(interactive=True)
    else:
        desktop.validate_database(interactive=True)
    assert len(created) == (0 if answer else 1)


@pytest.mark.parametrize('exists', [False, True])
def test_normal_start_never_initializes_or_repairs(tmp_path, monkeypatch, exists):
    from supply_chain_analytics.config import settings
    from supply_chain_analytics.sqlite_ops import configuration
    db = tmp_path/'db.sqlite'
    if exists:
        db.write_bytes(b'incompatible existing database')
    configured = settings.Settings(_env_file=None, sqlite_path=db, sqlite_root=tmp_path,
        sqlite_scratch_root=tmp_path/'scratch', etl_scratch_folder=tmp_path/'scratch')
    monkeypatch.setattr(settings, 'Settings', lambda: configured)
    monkeypatch.setattr(configuration, 'initialize_configured_database', lambda *_: pytest.fail('Implicit initialization'))
    with pytest.raises(desktop.LauncherError):
        desktop.validate_database(interactive=False)
    assert db.exists() == exists
    if exists:
        assert db.read_bytes() == b'incompatible existing database'


def test_child_failure_stops_owned_children_and_cleans_socket(tmp_path, monkeypatch):
    messages = []
    class Child:
        terminated = waited = False
        def poll(self):
            return None
        def terminate(self):
            self.terminated = True
        def wait(self):
            self.waited = True
    child = Child()
    monkeypatch.setattr(desktop, 'validate_database', lambda: None)
    monkeypatch.setattr(desktop, 'worker_is_running', lambda: False)
    monkeypatch.setattr(desktop, 'notify', messages.append)
    monkeypatch.setattr(desktop, 'log_event', lambda *_: None)
    class Probe:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def bind(self, *_): pass
        def getsockname(self): return ('127.0.0.1', 12345)
    monkeypatch.setattr(desktop.socket, 'socket', lambda *a: Probe())
    calls = []
    def spawn(*_):
        calls.append(1)
        if len(calls) == 2:
            raise OSError('secret startup details')
        return child
    monkeypatch.setattr(desktop, 'spawn', spawn)
    # Restore process-global signal/umask state after exercising supervisor directly.
    import signal
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    mask = os.umask(0o077)
    try:
        with desktop.launch_lock(tmp_path) as fd:
            assert desktop.supervise(tmp_path, fd) == 2
    finally:
        os.umask(mask)
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    assert child.terminated and child.waited
    assert messages and 'secret' not in messages[0]
    assert not (tmp_path/'control.sock').exists()


def test_real_disposable_lifecycle_smoke(monkeypatch):
    """Actual venv, Streamlit HTTP, watcher, concurrent clicks, stop/restart and lease reuse."""
    from supply_chain_analytics.config.settings import Settings
    from supply_chain_analytics.sqlite_ops.configuration import initialize_configured_database, configured_store
    from supply_chain_analytics.sqlite_ops.reliability import WorkerLease
    # The unchanged storage guard correctly forbids /tmp and group-writable repos.
    parent_dir = Path(os.environ['P0_D2_3_PRIVATE_ROOT']).resolve() if os.environ.get('P0_D2_3_PRIVATE_ROOT') else Path.home()
    import socket as _sock, _socket
    _orig_conn = _socket.socket.connect
    _orig_conn_ex = _socket.socket.connect_ex

    def _is_safe(address, sock_family=None):
        if sock_family == getattr(_sock, 'AF_UNIX', None):
            return True
        if isinstance(address, str):
            return True
        if isinstance(address, tuple) and len(address) >= 1:
            if address[0] in ('127.0.0.1', 'localhost', '::1'):
                return True
        return False

    def _scoped_conn(self, address, *args, **kwargs):
        if _is_safe(address, getattr(self, 'family', None)):
            return _orig_conn(self, address, *args, **kwargs)
        raise AssertionError(f'External network/PostgreSQL/provider dispatch forbidden: {address}')

    def _scoped_conn_ex(self, address, *args, **kwargs):
        if _is_safe(address, getattr(self, 'family', None)):
            return _orig_conn_ex(self, address, *args, **kwargs)
        raise AssertionError(f'External network/PostgreSQL/provider dispatch forbidden: {address}')

    def _scoped_create_conn(address, timeout=_sock._GLOBAL_DEFAULT_TIMEOUT, source_address=None, *, all_errors=False):
        if not _is_safe(address):
            raise AssertionError(f'Non-local create_connection forbidden: {address}')
        host, port = address[:2]
        err = None
        for res in _sock.getaddrinfo(host, port, 0, _sock.SOCK_STREAM):
            af, socktype, proto, canonname, sa = res
            sock = None
            try:
                sock = _sock.socket(af, socktype, proto)
                if timeout is not _sock._GLOBAL_DEFAULT_TIMEOUT:
                    sock.settimeout(timeout)
                if source_address:
                    sock.bind(source_address)
                _scoped_conn(sock, sa)
                return sock
            except Exception as e:
                err = e
                if sock is not None:
                    sock.close()
        if err is not None:
            raise err
        raise OSError('getaddrinfo returns an empty list')

    monkeypatch.setattr(_sock.socket, 'connect', _scoped_conn)
    monkeypatch.setattr(_sock.socket, 'connect_ex', _scoped_conn_ex)
    monkeypatch.setattr(_sock, 'create_connection', _scoped_create_conn)

    with tempfile.TemporaryDirectory(prefix='sca-launcher-test-', dir=parent_dir) as directory:
        base = Path(directory)
        base.chmod(0o700)
        env = {'SCA_SQLITE_PATH':base/'database/app.sqlite', 'SCA_SQLITE_ROOT':base/'database',
            'SCA_SQLITE_SCRATCH_ROOT':base/'scratch', 'ETL_SCRATCH_FOLDER':base/'scratch',
            'INPUT_FOLDER':base/'inbox', 'ARCHIVE_FOLDER':base/'archive', 'REJECTED_FOLDER':base/'rejected',
            'LOG_FOLDER':base/'logs', 'SCA_DESKTOP_RUNTIME':base/'desktop', 'SCA_SQLITE_JOURNAL_MODE':'WAL'}
        for key, value in env.items():
            monkeypatch.setenv(key, str(value))
        monkeypatch.delenv('GROQ_API_KEY', raising=False)
        (base/'inbox').mkdir(mode=0o700)
        marker = base/'inbox/.gitkeep'
        marker.write_bytes(b'')
        initialize_configured_database(Settings())
        root = desktop.runtime_root()
        store = configured_store(Settings())
        def counts():
            with store.transaction() as db:
                return [tuple(row) for row in db.execute('SELECT * FROM ingestion_runs')]
        before = counts()
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                states = list(pool.map(lambda _: desktop.launch(root, browser=False, interactive=False), range(3)))
            assert len({s['url'] for s in states}) == 1
            port = int(states[0]['url'].rsplit(':',1)[1])
            assert desktop.health(port)
            # Open the actual Streamlit app runtime against this same empty DB.
            from streamlit.testing.v1 import AppTest
            app = AppTest.from_file(str(desktop.APP_PATH), default_timeout=30).run()
            assert not app.exception
            assert any('No ingestion runs' in x.value for x in app.markdown)
            assert any(button.key == 'desktop_stop' for button in app.button)
            deadline = time.monotonic() + 15
            while desktop.request(root)['processing'] != 'running' and time.monotonic() < deadline:
                time.sleep(.1)
            assert desktop.request(root)['processing'] == 'running'
            assert desktop.worker_is_running()
            assert counts() == before
            assert marker.exists() and marker.read_bytes() == b''
            desktop.stop_application(root, wait=True)
            assert not desktop.health(port)
            assert not desktop.worker_is_running()
            # A separately started worker is reused, never stopped by this launcher.
            with WorkerLease(store):
                state = desktop.launch(root, browser=False, interactive=False)
                assert state['processing'] == 'external worker'
                desktop.stop_application(root, wait=True)
                assert desktop.worker_is_running()
            state = desktop.launch(root, browser=False, interactive=False)
            assert state['status'] == 'ready'
            desktop.stop_application(root, wait=True)
            assert counts() == before
            for path in root.rglob('*.log*'):
                assert path.stat().st_mode & 0o077 == 0
                assert path.stat().st_size <= 5_000_000
            assert not (root/'control.sock').exists()
        finally:
            desktop.stop_application(root, wait=True)


def test_live_status_uses_recorded_counts_and_stop_control(dashboard_query_stubs, monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest
    from supply_chain_analytics.dashboard import queries
    from contextlib import nullcontext
    from supply_chain_analytics.dashboard import sqlite_backend
    monkeypatch.setattr(sqlite_backend, 'dashboard_snapshot', lambda: nullcontext())
    latest = {'status':'TRANSFORMING', 'source_row_count':273, 'accepted_row_count':None,
              'quarantined_row_count':None, 'duplicate_row_count':None}
    monkeypatch.setattr(queries, 'get_run_freshness', lambda: {
        'latest': latest, 'last_successful':None, 'stale':False})
    monkeypatch.setenv('SCA_DESKTOP_RUNTIME', str(tmp_path))
    actions = []
    def request(root, action='status'):
        actions.append(action)
        return {'processing':'starting'}
    monkeypatch.setattr(desktop, 'request', request)
    app = AppTest.from_file(str(desktop.APP_PATH), default_timeout=30).run()
    assert not app.exception
    assert any('TRANSFORMING' in x.value for x in app.markdown)
    assert any('Source rows: 273' in x.value for x in app.caption)
    assert len(app.get("progress")) == 0
    latest.update(status='COMPLETED', accepted_row_count=270, quarantined_row_count=1, duplicate_row_count=2)
    app.run()
    assert not app.exception
    assert any('Accepted: 270' in x.value for x in app.caption)
    app.button(key='desktop_stop').click().run()
    assert 'stop' in actions


def test_repository_marker_is_preserved_while_real_candidates_are_delegated(tmp_path):
    calls = []
    class Service:
        def process(self, path):
            calls.append(path)
            return 'delegated'
    service = desktop.DesktopIntake(Service())
    marker = tmp_path/'.gitkeep'
    marker.touch()
    assert service.process(marker) is None
    assert marker.exists() and not calls
    assert service.process(tmp_path/'business.csv') == 'delegated'
    assert calls == [tmp_path/'business.csv']
