"""S3-B1 offline contracts: no PostgreSQL or SQLite connections are permitted."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest

from supply_chain_analytics.etl.batch_checkpoint import process_mask_order
from supply_chain_analytics.etl.models import ETLRecoveryError
from tests.sqlite_poc import run_restart_parity as runner
from tests.sqlite_poc.parity import IsolatedClusterAuthorization
from tests.sqlite_poc.test_small_runner import identity, URL, _offline_m4_fixture


@pytest.fixture(autouse=True)
def forbid_databases_and_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("S3-B1 offline verification forbids database/network access")
    for owner, name in ((socket.socket, "connect"), (socket.socket, "connect_ex"),
                        (socket, "create_connection"), (psycopg, "connect"),
                        (psycopg.Connection, "connect"), (sqlite3, "connect")):
        monkeypatch.setattr(owner, name, forbidden)


def manifest():
    return runner.new_manifest(uuid4())


def empty_rows():
    return {name: [] for name in runner.NAMES}


def owned_rows(value):
    rows = empty_rows()
    rows["ops.ingestion_files"] = [{"file_id": value["file_id"],
        "checksum_sha256": value["source_sha256"], "file_size_bytes": value["source_size"],
        "archived_path": runner.SOURCE_NAME, "source_type": "s3_b1_test"}]
    rows["ops.ingestion_runs"] = [{"ingestion_run_id": value["run_id"], "file_id": value["file_id"],
        "source_identifier": f"s3-b1:{value['suite_id']}", "source_type": "s3_b1_test"}]
    rows["analytics.customers"] = [{"customer_id": "CUS9001", "first_seen_run_id": value["run_id"],
                                     "last_seen_run_id": value["run_id"]}]
    rows["analytics.orders"] = [{"order_id": "ORD8700001", "ingestion_run_id": value["run_id"]}]
    return rows


class Raw:
    def __init__(self, row=None, revisions=None):
        self.row = row or {**identity(), "read_only": "off"}
        self.revisions = [runner.REVISION] if revisions is None else revisions
        self.closed = False
        self.rollbacks = 0
        self.sql = []

    @contextmanager
    def cursor(self):
        yield self

    def execute(self, sql):
        self.sql.append(sql)
        self.revision_query = "alembic_version" in sql
        self.description = [("version_num",)] if self.revision_query else [(name,) for name in self.row]

    def fetchall(self):
        return [(revision,) for revision in self.revisions] if self.revision_query else [tuple(self.row.values())]

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def test_guard_checks_every_new_handle_and_never_uses_environment(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "production-do-not-use")
    monkeypatch.setenv("PGPORT", "5432")
    observed = []
    def connector(**kwargs):
        raw = Raw()
        observed.append((kwargs, raw))
        return raw
    creator = runner.guarded_creator("not-a-real-password", IsolatedClusterAuthorization(URL, "approved"), connector)
    assert creator() is not creator()
    assert len(observed) == 2
    for parameters, raw in observed:
        assert parameters["host"] == parameters["hostaddr"] == "127.0.0.1"
        assert parameters["port"] == 5544
        assert parameters["dbname"] == "s3_parity_test_small"
        assert parameters["user"] == "s3_parity_loader"
        assert "host(inet_server_addr())" in raw.sql[0]
        assert "pg_control_system()" in raw.sql[0]
        assert len(raw.sql) == 2 and raw.rollbacks == 1
        assert not raw.closed


@pytest.mark.parametrize("field,value", [
    ("database", "supply_chain_analytics"), ("port", 5432), ("server_port", 5432),
    ("address", "127.0.0.2"), ("directory", "/var/lib/postgresql/18/main"),
    ("system_id", "unknown"), ("role", "postgres"), ("session_role", "postgres"),
    ("version", 170001),
])
def test_guard_closes_rejected_handle_before_revision_or_business_sql(field, value):
    raw = Raw({**identity(), field: value})
    creator = runner.guarded_creator("fake", IsolatedClusterAuthorization(URL, "approved"), lambda **kw: raw)
    with pytest.raises(ValueError, match="identity mismatch"):
        creator()
    assert raw.closed and len(raw.sql) == 1 and raw.rollbacks == 0


@pytest.mark.parametrize("revisions", [[], ["d4f82c9a17b3"], [runner.REVISION, "unexpected"]])
def test_revision_is_exact_and_not_a_worker_bypass(revisions):
    raw = Raw(revisions=revisions)
    with pytest.raises(runner.PreparationError, match="revision differs"):
        runner.guarded_creator("fake", IsolatedClusterAuthorization(URL, "approved"), lambda **kw: raw)()
    assert raw.closed


def test_missing_authorization_or_password_never_invokes_connector():
    def unexpected(**kw):
        pytest.fail("Unauthorised connector invocation")
    with pytest.raises(ValueError):
        runner.guarded_creator("fake", IsolatedClusterAuthorization(URL, ""), unexpected)
    with pytest.raises(runner.PreparationError, match="password"):
        runner.guarded_creator("", IsolatedClusterAuthorization(URL, "approved"), unexpected)


def test_head_gate_requires_review_and_matches_approved_current_commit(monkeypatch):
    assert runner.HEAD == "896254e92d46eba79048ce022c0a8f111e7fcb70"
    monkeypatch.setattr(runner.subprocess, "check_output", lambda *a, **kw: "bad-head\n")
    with pytest.raises(runner.PreparationError, match="gate review"):
        runner.check_head()
    monkeypatch.setattr(runner.subprocess, "check_output", lambda *a, **kw: runner.HEAD + "\n")
    runner.check_head()


def test_settings_are_explicit_and_env_file_is_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://production")
    settings = runner.settings_for(tmp_path)
    assert settings.database_url is None
    assert not settings.automatic_ai_generation
    assert settings.etl_max_quarantine_ratio == runner.RATIO
    assert settings.archive_folder == tmp_path / "archive"
    environment = runner.clean_environment()
    assert not any(key.upper() == "DATABASE_URL" or key.upper().startswith("PG") for key in environment)


def test_manifest_atomic_private_metadata_only(tmp_path):
    directory = tmp_path / str(uuid4())
    directory.mkdir(mode=0o700)
    value = runner.new_manifest(directory.name)
    runner.save_manifest(directory, value)
    assert json.loads((directory / "manifest.json").read_text()) == value
    assert (directory / "manifest.json").stat().st_mode & 0o777 == 0o600
    assert not (directory / "manifest.pending").exists()
    assert not any(name in json.dumps(value) for name in ("password", "accepted_dataframe", "raw_record"))


def setup_manifest_tree(tmp_path, monkeypatch):
    value = manifest()
    value["coordinator_pid"] = 123
    directory = tmp_path / value["suite_id"]
    (directory / "archive").mkdir(parents=True)
    (directory / "archive" / runner.SOURCE_NAME).write_bytes(runner.fixture_bytes())
    # These tests focus on identity checks; real spool ACL/mount guards remain
    # in the runner and have their independent verified Linux test coverage.
    monkeypatch.setattr(runner.spool, "_acl", lambda *args, **kwargs: None)
    return value, directory


@pytest.mark.parametrize("field", ["run_id", "file_id", "head", "code", "target", "source_sha256", "source_size"])
def test_manifest_rejects_tampered_authorization_and_archive_metadata(tmp_path, monkeypatch, field):
    value, directory = setup_manifest_tree(tmp_path, monkeypatch)
    value[field] = "tampered"
    with pytest.raises(runner.PreparationError, match="manifest differs"):
        runner.validate_manifest(value, directory)


def test_manifest_rejects_source_bytes_wrong_history_and_symlinks(tmp_path, monkeypatch):
    value, directory = setup_manifest_tree(tmp_path, monkeypatch)
    assert runner.validate_manifest(value, directory) == value
    value["completed"] = ["load"]
    with pytest.raises(runner.PreparationError, match="history"):
        runner.validate_manifest(value, directory)
    value["completed"] = []
    source = directory / "archive" / runner.SOURCE_NAME
    source.write_bytes(b"tampered")
    with pytest.raises(runner.PreparationError, match="fixture identity"):
        runner.validate_manifest(value, directory)
    source.unlink()
    outside = tmp_path / "outside.csv"
    outside.write_bytes(runner.fixture_bytes())
    source.symlink_to(outside)
    with pytest.raises(Exception, match="reparse"):
        runner.validate_manifest(value, directory)


def test_manifest_rejects_replaced_sqlite_file_inode(tmp_path, monkeypatch):
    value, directory = setup_manifest_tree(tmp_path, monkeypatch)
    (directory / "business").mkdir()
    database = directory / "business/prototype.sqlite"
    database.write_bytes(b"not a real database")
    value["sqlite_inode"] = [database.stat().st_dev, database.stat().st_ino + 1]
    with pytest.raises(runner.PreparationError, match="inode"):
        runner.validate_manifest(value, directory)


def test_ownership_rejects_foreign_run_master_key_source_and_ai():
    value = manifest()
    rows = owned_rows(value)
    assert runner.owned_state(rows, value) == runner.digest(rows)
    mutations = [
        ("analytics.customers", "last_seen_run_id", str(uuid4())),
        ("analytics.customers", "customer_id", "FOREIGN"),
        ("analytics.orders", "ingestion_run_id", str(uuid4())),
        ("ops.ingestion_files", "checksum_sha256", "0" * 64),
        ("ops.ingestion_files", "archived_path", "../production.csv"),
        ("ops.ingestion_runs", "source_identifier", "some-other-run"),
        ("ops.ingestion_runs", "file_id", str(uuid4())),
    ]
    for table, column, wrong in mutations:
        changed = deepcopy(rows)
        changed[table][0][column] = wrong
        with pytest.raises(runner.PreparationError, match="Unowned"):
            runner.owned_state(changed, value)
    rows["ops.ai_insight_generations"] = [{"ingestion_run_id": value["run_id"]}]
    with pytest.raises(runner.PreparationError, match="Unowned AI"):
        runner.owned_state(rows, value)


def test_cleanup_unknown_or_changed_rows_never_reaches_delete(tmp_path, monkeypatch):
    value = manifest()
    value["pg_state"] = runner.digest(owned_rows(value))
    monkeypatch.setattr(runner, "verify_previous", lambda *a: None)
    rows = owned_rows(value)
    rows["analytics.orders"][0]["ingestion_run_id"] = str(uuid4())
    monkeypatch.setattr(runner, "pg_state", lambda connection: rows)
    statements = []
    @contextmanager
    def begin():
        yield SimpleNamespace(execute=lambda sql, *a: statements.append(str(sql)))
    with pytest.raises(runner.PreparationError, match="Unowned"):
        runner.cleanup(SimpleNamespace(begin=begin), tmp_path, value)
    assert len(statements) == 1 and statements[0].startswith("LOCK TABLE")
    rows["analytics.orders"][0]["ingestion_run_id"] = value["run_id"]
    rows["analytics.orders"][0]["order_status"] = "changed"
    with pytest.raises(runner.PreparationError, match="Cleanup state changed"):
        runner.cleanup(SimpleNamespace(begin=begin), tmp_path, value)
    assert not any("DELETE" in sql for sql in statements)


def test_cleanup_is_scoped_fk_ordered_and_rechecks_empty_state(tmp_path, monkeypatch):
    value = manifest()
    rows = owned_rows(value)
    value["pg_state"] = runner.digest(rows)
    monkeypatch.setattr(runner, "verify_previous", lambda *a: None)
    snapshots = iter([rows, empty_rows()])
    monkeypatch.setattr(runner, "pg_state", lambda connection: next(snapshots))
    statements = []
    @contextmanager
    def begin():
        yield SimpleNamespace(execute=lambda sql, *a: statements.append((str(sql), a)))
    assert runner.cleanup(SimpleNamespace(begin=begin), tmp_path, value) == {"cleaned": True}
    deletes = [sql for sql, args in statements if sql.startswith("DELETE")]
    assert len(deletes) == 17
    assert "analytics.shipments" in deletes[0]
    assert "ops.ingestion_files" in deletes[-1]
    assert all("WHERE" in sql for sql in deletes)
    assert not any(term in sql.upper() for sql, _ in statements for term in ("TRUNCATE", "DROP", "RESTART IDENTITY"))


def test_uncertain_unsealed_state_refuses_cleanup(tmp_path):
    with pytest.raises(runner.PreparationError, match="sealed ownership"):
        runner.cleanup(None, tmp_path, manifest())


def test_phase_transition_rejects_skipping_loading_and_reusing_cleaned_state(tmp_path):
    value = manifest()
    with pytest.raises(runner.PreparationError, match="transition"):
        runner.run_phase("load", None, tmp_path, value)
    value["cleaned"] = True
    with pytest.raises(runner.PreparationError, match="cleaned"):
        runner.run_phase("m4", None, tmp_path, value)


def test_resume_uses_validated_saved_mask_order_without_changing_native_checkpoint_checks(monkeypatch):
    value = SimpleNamespace(invalid_mask_order=tuple(reversed(process_mask_order())))
    loader = object.__new__(runner.ResumeSQLiteLoader)
    loader.saved_checkpoint = value
    observed = []
    monkeypatch.setattr(runner.EvidenceSQLiteLoader, "_quality", lambda self, *a: observed.append(a[-1]))
    loader._quality(None, None, None, process_mask_order())
    assert observed == [value.invalid_mask_order]
    loader.saved_checkpoint = SimpleNamespace(invalid_mask_order=("wrong",))
    with pytest.raises(ValueError):
        loader._quality(None, None, None, process_mask_order())
    assert len(observed) == 1


def test_recovery_negative_probes_execute_real_m4_validation(tmp_path):
    from tests.etl.test_checkpoint import _evidence
    from tests.etl.conftest import FakeETLRepository
    from supply_chain_analytics.etl.repository import ETLInput
    from supply_chain_analytics.etl.pipeline import ETLPipeline
    result = _offline_m4_fixture(tmp_path, runner.fixture_rows())
    source = tmp_path / "archive/small.csv"
    repository = FakeETLRepository(ETLInput(result.ingestion_run_id, uuid4(), "TRANSFORMING",
        source.name, hashlib.sha256(source.read_bytes()).hexdigest(), source.stat().st_size), [], result)
    repository.load_recovery_evidence = lambda run: _evidence(repository)
    settings = runner.settings_for(tmp_path)
    assert ETLPipeline(settings, repository).reconstruct(result.ingestion_run_id).checkpoint == result.checkpoint
    for kind, code in (("archive", "ARCHIVE_INTEGRITY_MISMATCH"),
                       ("checkpoint", "ACCEPTED_DATA_MISMATCH"), ("dq", "DQ_EVIDENCE_MISMATCH"),
                       ("version", "TRANSFORMATION_CHANGED"), ("counts", "RUN_COUNTS_MISMATCH")):
        adapted = runner.AlteredRecoveryRepository(repository, kind)
        assert runner.expect_recovery_rejection(
            lambda: ETLPipeline(settings, adapted).reconstruct(result.ingestion_run_id), code) == code
    assert runner.expect_recovery_rejection(lambda: ETLPipeline(runner.settings_for(tmp_path, .2), repository)
        .reconstruct(result.ingestion_run_id), "SETTINGS_CHANGED") == "SETTINGS_CHANGED"
    # A test which merely compares identical outputs would miss this assertion.
    with pytest.raises(runner.PreparationError, match="accepted"):
        runner.expect_recovery_rejection(lambda: None, "ACCEPTED_DATA_MISMATCH")


def test_subprocess_credentials_use_stdin_only_and_phases_have_distinct_seeds(tmp_path, monkeypatch):
    observed = []
    def run(command, **kwargs):
        observed.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps({"hash_seed": kwargs["env"]["PYTHONHASHSEED"]}))
    monkeypatch.setenv("PGPASSWORD", "must-not-propagate")
    monkeypatch.setenv("DATABASE_URL", "must-not-propagate")
    monkeypatch.setattr(runner.subprocess, "run", run)
    for index, phase in enumerate(runner.PHASES):
        runner.launch_child(phase, tmp_path / "manifest.json", "test-secret-never-logged", index)
    assert len({kwargs["env"]["PYTHONHASHSEED"] for _, kwargs in observed}) == 5
    for command, kwargs in observed:
        assert "test-secret-never-logged" not in repr(command)
        assert "test-secret-never-logged" not in repr(kwargs["env"])
        assert kwargs["input"] == "test-secret-never-logged"
        assert "PGPASSWORD" not in kwargs["env"] and "DATABASE_URL" not in kwargs["env"]
        assert kwargs["timeout"] == 180
        assert kwargs["capture_output"]


def test_failed_child_preserves_state_and_does_not_leak_stderr(tmp_path, monkeypatch):
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(returncode=1, stdout="", stderr="sensitive-driver-diagnostics"))
    with pytest.raises(runner.PreparationError, match="state retained") as caught:
        runner.launch_child("m4", tmp_path / "manifest.json", "fake", 0)
    assert "sensitive" not in str(caught.value)


def test_actual_fresh_subprocess_probe_is_database_free():
    # Import and fresh interpreter lifecycle only. No live phase is selected.
    outputs = []
    for seed in (211, 212):
        environment = {**runner.clean_environment(), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": str(seed)}
        completed = subprocess.run([sys.executable, "-B", "-m", "tests.sqlite_poc.run_restart_parity",
                                    "--offline-probe"], env=environment, cwd=runner.PROJECT,
                                   text=True, capture_output=True, timeout=45, check=True)
        outputs.append(json.loads(completed.stdout))
    assert outputs[0]["pid"] != outputs[1]["pid"] != os.getpid()
    assert outputs[0]["fixture_sha256"] == outputs[1]["fixture_sha256"]
    assert [row["hash_seed"] for row in outputs] == ["211", "212"]


def test_real_m4_restart_across_processes_uses_only_checkpoint_metadata(tmp_path):
    # Fake repository persistence only. Each interpreter blocks both drivers
    # and sockets BEFORE importing the pipeline; neither database is opened.
    script = r'''
import socket, sqlite3, sys, json, hashlib
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID
import psycopg
def forbidden(*a, **kw): raise AssertionError("offline subprocess database access")
socket.socket.connect = socket.socket.connect_ex = socket.create_connection = forbidden
sqlite3.connect = psycopg.connect = psycopg.Connection.connect = forbidden
from tests.sqlite_poc import run_restart_parity as r
from tests.sqlite_poc.test_small_runner import _offline_m4_fixture
from tests.etl.conftest import FakeETLRepository
from tests.etl.test_checkpoint import _evidence
from supply_chain_analytics.etl.pipeline import ETLPipeline
from supply_chain_analytics.etl.repository import ETLInput
root, phase = Path(sys.argv[1]), sys.argv[2]
if phase == "prepare":
    result = _offline_m4_fixture(root, r.fixture_rows())
    source = root / "archive/small.csv"
    repo = FakeETLRepository(ETLInput(result.ingestion_run_id, result.ingestion_run_id, "TRANSFORMING",
        "small.csv", hashlib.sha256(source.read_bytes()).hexdigest(), source.stat().st_size), [], result)
    evidence = _evidence(repo)
    metadata = {"run_id": str(result.ingestion_run_id), "checkpoint": evidence[1], "counts": evidence[2],
                "dq": evidence[3], "events": evidence[4], "quarantines": evidence[5],
                "source_hash": repo.etl_input.checksum_sha256, "source_size": repo.etl_input.file_size_bytes}
    (root / "checkpoint.json").write_text(json.dumps(metadata))
else:
    metadata = json.loads((root / "checkpoint.json").read_text())
    run = UUID(metadata["run_id"])
    source = ETLInput(run, run, "TRANSFORMING", "small.csv", metadata["source_hash"], metadata["source_size"])
    repo = SimpleNamespace(load_recovery_evidence=lambda run: (source, metadata["checkpoint"], metadata["counts"],
                           metadata["dq"], metadata["events"], metadata["quarantines"]))
    result = ETLPipeline(r.settings_for(root), repo).reconstruct(run)
print(json.dumps({"pid": __import__("os").getpid(), "checkpoint": r.asdict(result.checkpoint)}))
'''
    outputs = []
    for index, phase in enumerate(("prepare", "recover", "recover")):
        environment = {**runner.clean_environment(), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": str(301 + index)}
        completed = subprocess.run([sys.executable, "-B", "-c", script, str(tmp_path), phase],
                                   env=environment, cwd=runner.PROJECT, text=True, capture_output=True,
                                   timeout=45, check=True)
        outputs.append(json.loads(completed.stdout))
    assert len({row["pid"] for row in outputs}) == 3
    assert outputs[0]["checkpoint"] == outputs[1]["checkpoint"] == outputs[2]["checkpoint"]
    metadata = json.loads((tmp_path / "checkpoint.json").read_text())
    assert not any(name in metadata for name in ("accepted_dataframe", "events_payload", "raw_record"))


@pytest.mark.parametrize("alteration", ["unknown_run", "stored_value", "dq_evidence"])
def test_restart_refuses_changed_durable_state_before_processing(tmp_path, monkeypatch, alteration):
    value = manifest()
    baseline = owned_rows(value)
    baseline["ops.data_quality_events"] = [{"ingestion_run_id": value["run_id"], "event_id": 7,
                                             "after_value": "corrected"}]
    value["pg_state"] = runner.digest(baseline)
    changed = deepcopy(baseline)
    if alteration == "unknown_run":
        changed["analytics.orders"][0]["ingestion_run_id"] = str(uuid4())
    elif alteration == "stored_value":
        changed["analytics.orders"][0]["order_status"] = "changed"
    else:
        changed["ops.data_quality_events"][0]["after_value"] = "tampered"
    monkeypatch.setattr(runner, "pg_state", lambda connection: changed)
    @contextmanager
    def connect():
        yield object()
    with pytest.raises(runner.PreparationError, match="Unowned|state changed"):
        runner.verify_previous(SimpleNamespace(connect=connect), tmp_path, value)


def test_restart_refuses_initial_nonempty_database(tmp_path, monkeypatch):
    value = manifest()
    monkeypatch.setattr(runner, "pg_state", lambda connection: owned_rows(value))
    @contextmanager
    def connect():
        yield object()
    with pytest.raises(runner.PreparationError, match="must be empty"):
        runner.verify_previous(SimpleNamespace(connect=connect), tmp_path, value)


def test_resume_passes_real_engine_to_native_m4_and_m5_not_rollback_adapter(tmp_path, monkeypatch):
    value = manifest()
    engine = object()
    result = object()
    checkpoint = SimpleNamespace()
    observed = []
    monkeypatch.setattr(runner, "checkpoint_from", lambda metadata: checkpoint)
    monkeypatch.setattr(runner, "ETLRepository", lambda actual:
        observed.append(("repository", actual)) or "native-repository")
    def pipeline(settings, repository):
        assert repository == "native-repository"
        return SimpleNamespace(reconstruct=lambda run: observed.append(("reconstruct", run)) or result)
    monkeypatch.setattr(runner, "ETLPipeline", pipeline)
    def loader(actual):
        observed.append(("loader-engine", actual))
        return SimpleNamespace(load=lambda handoff: observed.append(("handoff", handoff)) or
                               SimpleNamespace(already_loaded=False))
    monkeypatch.setattr(runner, "DataLoader", loader)
    def sqlite_loader(*args):
        def load(run, source, **kwargs):
            assert kwargs["expected_checkpoint"] is checkpoint
            observed.append(("sqlite", run))
            return SimpleNamespace(replay=False)
        return SimpleNamespace(load=load)
    monkeypatch.setattr(runner, "sqlite_loader", sqlite_loader)
    assert runner.load_after_restart(engine, tmp_path, value) == {}
    assert observed[:4] == [("repository", engine), ("reconstruct", UUID(value["run_id"])),
                            ("loader-engine", engine), ("handoff", result)]
    assert observed[-1] == ("sqlite", UUID(value["run_id"]))


def test_completed_run_replay_uses_real_m5_read_only_shortcut(tmp_path):
    from supply_chain_analytics.loading.loader import DataLoader
    result = _offline_m4_fixture(tmp_path, runner.fixture_rows())
    metrics = result.reconciliation
    row = {"status": "ANALYTICS_READY", "source_row_count": metrics.source_rows,
           "accepted_row_count": metrics.accepted_rows, "quarantined_row_count": metrics.quarantined_rows,
           "duplicate_row_count": metrics.removed_duplicate_rows,
           "warning_count": metrics.warning_count, "error_count": metrics.error_count}
    @contextmanager
    def connect():
        yield object()
    def begin():
        pytest.fail("Completed-run M5 replay attempted a write transaction")
    repository = SimpleNamespace(get_run=lambda connection, run: row)
    engine = SimpleNamespace(connect=connect, begin=begin)
    for _ in range(2):
        loaded = DataLoader(engine, repository).load(result)
        assert loaded.already_loaded and loaded.inserted_total == loaded.updated_total == 0
    row["accepted_row_count"] += 1
    with pytest.raises(Exception, match="metadata mismatch"):
        DataLoader(engine, repository).load(result)


def test_child_diagnostic_is_safe_structured_output(tmp_path, monkeypatch):
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        returncode=1, stdout=json.dumps({"safe_error": "Coordinator lock is missing"}),
        stderr="never display raw driver output"))
    with pytest.raises(runner.PreparationError, match="Coordinator lock is missing"):
        runner.launch_child("load", tmp_path / "manifest.json", "fake", 2)


@pytest.mark.parametrize("arguments", [[], ["--execute"],
    ["--execute", "--authorize-cluster", "primary-cluster"],
    ["--child", "load", "--authorize-cluster", runner.SYSTEM_ID]])
def test_live_cli_requires_explicit_authorization_before_any_io(monkeypatch, arguments):
    monkeypatch.setattr(sys, "argv", ["run_restart_parity", *arguments])
    monkeypatch.setattr(runner, "check_head", lambda: pytest.fail("Unauthorized inspection"))
    with pytest.raises(runner.PreparationError, match="approval required"):
        runner.main()
