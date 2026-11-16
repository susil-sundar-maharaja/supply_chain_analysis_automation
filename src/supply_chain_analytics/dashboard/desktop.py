"""Click-started Linux desktop lifecycle. No login service or implicit database setup."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import http.client
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
import time

PROJECT = Path(__file__).resolve().parents[3]
APP_PATH = (Path(__file__).resolve().parent / 'app.py').resolve()
TITLE = 'Supply Chain Analytics'
START_TIMEOUT = 45.0


class LauncherError(RuntimeError):
    """Safe desktop-facing lifecycle failure."""


def runtime_root() -> Path:
    override = os.environ.get('SCA_DESKTOP_RUNTIME')
    if override:
        root = Path(override)
        if not root.is_absolute():
            raise LauncherError('Launcher state must use an absolute path.')
        return root
    key = hashlib.sha256(str(PROJECT).encode()).hexdigest()[:12]
    return Path.home() / '.local' / 'state' / f'sca-desktop-{key}'


def private_root(root: Path) -> None:
    """Create private launcher state, refusing links and unsafe existing state."""
    for ancestor in [*reversed(root.parents), root]:
        if ancestor.is_symlink():
            raise LauncherError('Launcher storage must not contain symbolic links.')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise LauncherError('Launcher state directory must be private to your account.')


@contextmanager
def launch_lock(root: Path):
    private_root(root)
    fd = os.open(root / 'session.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077 or not stat.S_ISREG(info.st_mode):
            raise LauncherError('Launcher lock is unsafe.')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            yield fd
    finally:
        os.close(fd)  # The supervisor inherits the locked open-file description.


def request(root: Path, action: str = 'status') -> dict:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(1)
        client.connect(str(root / 'control.sock'))
        client.sendall(action.encode() + b'\n')
        return json.loads(client.recv(4096))


def child_environment(root: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.update(SCA_BACKEND='sqlite', AUTOMATIC_AI_GENERATION='false',
               LOG_FOLDER=str(root / 'logs'), SCA_DESKTOP_RUNTIME=str(root),
               STREAMLIT_BROWSER_GATHER_USAGE_STATS='false')
    env['PYTHONPATH'] = os.pathsep.join(filter(None, [str(PROJECT / 'src'), env.get('PYTHONPATH')]))
    return env


def notify(message: str, *, error: bool = True) -> None:
    """Use a native XFCE-compatible dialog; never expose exception details."""
    try:
        subprocess.run(['zenity', '--error' if error else '--info', '--no-markup',
                        '--title', TITLE, '--text', message], check=False)
    except OSError:
        print(message, file=sys.stderr)


def open_browser(url: str) -> None:
    result = subprocess.run(['xdg-open', url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise LauncherError('The dashboard is running, but the browser could not open. Open ' + url)


def validate_database(*, interactive: bool = False) -> None:
    from supply_chain_analytics.config.settings import Settings
    from supply_chain_analytics.sqlite_ops.configuration import (
        configured_store, initialize_configured_database, startup_error_message,
    )
    settings = Settings()
    if settings.application_backend != 'sqlite' or settings.sqlite_journal_mode != 'WAL':
        raise LauncherError('This launcher requires SQLite with the existing WAL policy.')
    if interactive and not settings.sqlite_path.exists():
        # This is an explicit operator action, separate from normal startup.
        result = subprocess.run(['zenity', '--question', '--no-markup', '--default-cancel',
            '--title', TITLE + ' — first-time setup', '--ok-label', 'Create new database',
            '--cancel-label', 'Cancel', '--text',
            'The configured SQLite database is missing.\n\n'
            'If you previously had data, cancel and restore a verified backup or correct '
            'the configured path. Do not create an empty replacement.\n\n'
            'For first-time use only, explicitly create a NEW empty database at:\n'
            + str(settings.sqlite_path)], check=False)
        if result.returncode:
            raise LauncherError('Setup cancelled. Existing files were preserved.')
        try:
            initialize_configured_database(settings)
        except Exception as error:
            raise LauncherError(startup_error_message(error)) from None
    try:
        with configured_store(settings).transaction():
            pass
    except Exception as error:
        raise LauncherError(startup_error_message(error)) from None


def health(port: int) -> bool:
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=.3)
    try:
        connection.request('GET', '/_stcore/health')
        response = connection.getresponse()
        return response.status == 200 and response.read(16) == b'ok'
    except OSError:
        return False
    finally:
        connection.close()


def log_event(root: Path, message: str) -> None:
    """Only fixed lifecycle codes enter this small private log."""
    logger = logging.getLogger('sca.desktop')
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(root / 'launcher.log', maxBytes=262144, backupCount=2)
        handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
        logger.addHandler(handler)
    logger.info(message)


def spawn(args: list[str], env: dict[str, str]) -> subprocess.Popen:
    python_bin = str(PROJECT / '.venv/bin/python') if (PROJECT / '.venv/bin/python').exists() else sys.executable
    return subprocess.Popen([python_bin, *args], cwd=PROJECT,
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True)


class DesktopIntake:
    """Preserve the repository's tracked empty-folder marker during startup scans."""
    def __init__(self, service) -> None:
        self.service = service

    def ensure_directories(self) -> None:
        self.service.ensure_directories()

    def recovery_candidates(self):
        return self.service.recovery_candidates()

    def process(self, path: Path):
        if Path(path).name == '.gitkeep':
            return None
        return self.service.process(path)


def worker_main() -> int:
    """Report readiness before any queued CSV finishes; retain existing worker stop."""
    from supply_chain_analytics.config.settings import Settings
    from supply_chain_analytics.ingestion.folder_watcher import create_watcher
    from supply_chain_analytics.utils.logging_config import configure_logging
    from threading import Event
    settings = Settings()
    if settings.application_backend != 'sqlite':
        return 2
    configure_logging(settings)
    watcher, _ = create_watcher(settings)
    watcher.service = DesktopIntake(watcher.service)
    stopped = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    try:
        watcher.start()
        Path(os.environ['SCA_DESKTOP_RUNTIME'], 'worker.ready').touch(mode=0o600)
        while not stopped.wait(.25):
            if not watcher.pipeline_worker.is_alive:
                return 2
        return 0
    finally:
        watcher.stop()


def worker_is_running() -> bool:
    """Probe the existing kernel lease without creating, rewriting or stealing it."""
    from supply_chain_analytics.config.settings import Settings
    from supply_chain_analytics.sqlite_ops.configuration import configured_store
    from supply_chain_analytics.sqlite_ops.reliability import WorkerLease
    path = WorkerLease(configured_store(Settings())).path
    if not path.exists():
        return False
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
            raise LauncherError('Existing worker ownership file is unsafe.')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(fd)


def supervise(root: Path, lock_fd: int) -> int:
    """Hold one kernel lock and supervise both independent child processes."""
    os.fstat(lock_fd)
    os.umask(0o077)
    stop = False
    def stop_requested(*_):
        nonlocal stop
        stop = True
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop_requested)
    children = []
    failure = None
    endpoint = root / 'control.sock'
    ready_file = root / 'worker.ready'
    # These two fixed files belong to this locked session; no broad cleanup.
    for path in (endpoint, ready_file):
        if path.exists() or path.is_symlink():
            if path.is_symlink() or path.lstat().st_uid != os.getuid():
                raise LauncherError('Unsafe launcher session artifact.')
            path.unlink()
    try:
        validate_database()
        env = child_environment(root)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        ui = spawn(['-m', 'streamlit', 'run', str(APP_PATH),
                    '--server.address=127.0.0.1', f'--server.port={port}', '--server.headless=true',
                    '--browser.gatherUsageStats=false', '--server.fileWatcherType=none'], env)
        children.append(ui)
        external_worker = worker_is_running()
        worker = None if external_worker else spawn(['-m', 'supply_chain_analytics.dashboard.desktop', '--worker'], env)
        if worker is not None:
            children.append(worker)
        started = time.monotonic()
        is_ready = False
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(endpoint))
            server.listen(8)
            server.settimeout(.2)
            log_event(root, 'STARTING')
            while not stop:
                if ui.poll() is not None:
                    raise LauncherError('Dashboard startup failed. Check the private launcher logs and restart.')
                if worker is not None and worker.poll() is not None:
                    raise LauncherError('Folder processing stopped or another worker owns this database. '
                                        'Stop the other worker before restarting the application.')
                if not is_ready:
                    is_ready = health(port)
                if not is_ready and time.monotonic() - started > START_TIMEOUT:
                    raise LauncherError('Dashboard startup timed out. Use Restart from the application icon.')
                try:
                    client, _ = server.accept()
                except socket.timeout:
                    continue
                with client:
                    client.settimeout(.5)
                    try:
                        action = client.recv(32).strip()
                        if action == b'stop':
                            stop = True
                        processing = ('external worker' if worker_is_running() else 'stopped') if external_worker else ('running' if ready_file.exists() else 'starting')
                        payload = dict(status='stopping' if stop else 'ready' if is_ready else 'starting',
                            url=f'http://127.0.0.1:{port}', processing=processing)
                        client.sendall(json.dumps(payload).encode())
                    except (OSError, ValueError):
                        pass
    except Exception as error:
        log_event(root, 'STARTUP_OR_CHILD_FAILURE')
        failure = str(error) if isinstance(error, LauncherError) else (
            'Supply Chain Analytics could not start. Check private SQLite configuration, then use Restart. '
            'No database was created or replaced.')
    finally:
        log_event(root, 'STOPPING_WAITING_FOR_CURRENT_PROCESSING')
        # Signal both promptly. Never kill a processing transaction on a timer.
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            child.wait()
        for path in (endpoint, ready_file):
            if path.exists():
                path.unlink()
        log_event(root, 'STOPPED')
    if failure:
        notify(failure)
        return 2
    return 0


def wait_ready(root: Path, *, browser: bool) -> dict:
    deadline = time.monotonic() + START_TIMEOUT + 5
    while time.monotonic() < deadline:
        try:
            state = request(root)
            if state['status'] == 'stopping':
                raise LauncherError('Application is finishing shutdown. Wait for current processing, then click again.')
            if state['status'] == 'ready':
                if browser:
                    open_browser(state['url'])
                return state
        except (OSError, ValueError):
            pass
        with launch_lock(root) as fd:
            if fd is not None:
                raise LauncherError('Application startup failed. Check SQLite configuration and use Restart.')
        time.sleep(.15)
    raise LauncherError('Application did not become ready. Check SQLite setup and use Restart.')


def stop_application(root: Path, *, wait: bool = False) -> None:
    try:
        request(root, 'stop')
    except OSError:
        # Absence of a control socket is not proof the lock is free (startup).
        with launch_lock(root) as fd:
            if fd is None:
                raise LauncherError('Application is starting. Wait briefly, then select Stop again.')
        return
    if wait:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            with launch_lock(root) as fd:
                if fd is not None:
                    return
            time.sleep(.2)
        raise LauncherError('Shutdown is still finishing current processing. Click again once it completes.')


def launch(root: Path, *, browser: bool = True, interactive: bool = True) -> dict:
    with launch_lock(root) as fd:
        if fd is not None:
            validate_database(interactive=interactive)
            python_bin = str(PROJECT / '.venv/bin/python') if (PROJECT / '.venv/bin/python').exists() else sys.executable
            subprocess.Popen([python_bin, '-m',
                'supply_chain_analytics.dashboard.desktop', '--supervise', str(fd)],
                cwd=PROJECT, env=child_environment(root), pass_fds=(fd,),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
    return wait_ready(root, browser=browser)


def desktop_entry() -> str:
    def quote(value: Path) -> str:
        # Desktop Exec has its own quoting and field-code rules; no shell involved.
        return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$').replace('%', '%%') + '"'
    command = quote(PROJECT / '.venv/bin/python') + ' ' + quote(PROJECT / 'scripts/launch_dashboard.py')
    return ('[Desktop Entry]\nType=Application\nVersion=1.0\nName=Supply Chain Analytics\n'
            'Comment=SQLite manufacturing dashboard and folder processing\nIcon=utilities-system-monitor\n'
            f'Exec={command}\nTerminal=false\nCategories=Office;DataVisualization;\nStartupNotify=false\n'
            'Actions=Stop;Restart;\n\n[Desktop Action Stop]\nName=Stop Supply Chain Analytics\n'
            f'Exec={command} --stop\n\n[Desktop Action Restart]\nName=Restart Supply Chain Analytics\n'
            f'Exec={command} --restart\n')


def install() -> None:
    """Explicit per-user application/menu installation; never install autostart."""
    import shutil
    for command in ('zenity', 'xdg-open'):
        if shutil.which(command) is None:
            raise LauncherError(f'{command} is required for desktop launch.')
    targets = [Path.home() / '.local/share/applications/supply-chain-analytics.desktop']
    result = subprocess.run(['xdg-user-dir', 'DESKTOP'], capture_output=True, text=True, check=False)
    desktop = Path(result.stdout.strip()) if result.returncode == 0 else Path.home() / 'Desktop'
    if desktop.is_dir() and desktop != Path.home():
        targets.append(desktop / 'supply-chain-analytics.desktop')
    for target in targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            if target.is_symlink() or target.read_text() != desktop_entry():
                raise LauncherError('An existing launcher differs; it was preserved.')
        else:
            with target.open('x') as stream:
                stream.write(desktop_entry())
        target.chmod(0o755)
        subprocess.run(['gio', 'set', str(target), 'metadata::trusted', 'true'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=TITLE + ' desktop launcher')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--install', action='store_true')
    group.add_argument('--stop', action='store_true')
    group.add_argument('--restart', action='store_true')
    group.add_argument('--supervise', type=int, metavar='LOCK_FD')
    group.add_argument('--worker', action='store_true')
    parser.add_argument('--no-browser', action='store_true', help='Smoke-test without opening a browser or setup dialog')
    args = parser.parse_args()
    os.umask(0o077)
    os.environ['SCA_BACKEND'] = 'sqlite'
    os.chdir(PROJECT)
    try:
        if args.install:
            install()
        elif args.worker:
            return worker_main()
        elif args.supervise is not None:
            return supervise(runtime_root(), args.supervise)
        elif args.stop:
            stop_application(runtime_root())
        else:
            if args.restart:
                stop_application(runtime_root(), wait=True)
            state = launch(runtime_root(), browser=not args.no_browser, interactive=not args.no_browser)
            if args.no_browser:
                print(json.dumps(state))
    except LauncherError as error:
        if args.no_browser:
            print(str(error), file=sys.stderr)
        else:
            notify(str(error))
        return 2
    except Exception:
        if not args.no_browser:
            notify('Application startup failed. Check private SQLite configuration and the project virtual environment.')
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
