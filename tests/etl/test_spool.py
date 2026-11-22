from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pandas as pd
import pytest
from pydantic import ValidationError

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.etl.models import ETLTechnicalError
from supply_chain_analytics.etl.schemas import CANONICAL_COLUMNS, CoercionResult, normalize_and_coerce
from supply_chain_analytics.etl import spool
from supply_chain_analytics.etl.spool import ScratchWorkspace


def test_v2_logical_record_boundary_includes_encoded_newline(tmp_path: Path) -> None:
    header = b"first,second\r\n"
    exact = b"1," + b"x" * (64 * 1024 - 4) + b"\r\n"
    path = tmp_path / "boundary.csv"
    path.write_bytes(header + exact)
    spool.validate_v2_csv_record_bytes(path)
    path.write_bytes(header + exact[:-2] + b"x\r\n")
    with pytest.raises(ETLTechnicalError) as caught:
        spool.validate_v2_csv_record_bytes(path)
    assert caught.value.code == "CSV_RECORD_TOO_LARGE"
    assert "record 2" in caught.value.safe_message


def test_v2_size_scan_handles_bom_quotes_unicode_and_newlines(tmp_path: Path) -> None:
    path = tmp_path / "quoted.csv"
    data = (b"\xef\xbb\xbfleft,right\r\n"
            + '"a,\n""café""",value\n'.encode("utf-8")
            + b"plain,value\r"
            + b"last,value\r\n")
    path.write_bytes(data)
    spool.validate_v2_csv_record_bytes(path, max_record_bytes=32)
    with pytest.raises(ETLTechnicalError) as caught:
        spool.validate_v2_csv_record_bytes(path, max_record_bytes=20)
    assert caught.value.code == "CSV_RECORD_TOO_LARGE"
    assert "record 2" in caught.value.safe_message


def test_v2_size_scan_uses_bounded_reads_without_retaining_records() -> None:
    class BoundedBytes(io.BytesIO):
        def __init__(self, data: bytes) -> None:
            super().__init__(data)
            self.read_sizes: list[int] = []

        def read(self, size: int = -1) -> bytes:
            self.read_sizes.append(size)
            assert 0 < size <= 64 * 1024
            return super().read(size)

    stream = BoundedBytes((b"x" * 32_000 + b"\n") * 3)
    class Source:
        def open(self, mode: str):
            assert mode == "rb"
            return stream

    spool.validate_v2_csv_record_bytes(Source())
    assert len(stream.read_sizes) >= 2


def test_checkpoint_evidence_uses_covering_index_and_preserves_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, _ = _create(tmp_path, monkeypatch)
    try:
        from supply_chain_analytics.etl.batch_checkpoint import process_mask_order
        workspace.set_mask_order(process_mask_order())
        workspace.finish(allow_empty=True)
        assert workspace.stage_checkpoint_bytes("event", iter((b"z", b"a", b"a"))) == 3
        assert list(workspace.iter_checkpoint_bytes("event")) == [b"a", b"a", b"z"]
        with workspace.dq_session() as db:
            plan = db.execute(
                "EXPLAIN QUERY PLAN SELECT canonical_bytes FROM checkpoint_evidence "
                "INDEXED BY checkpoint_evidence_order WHERE record_kind = 'event' "
                "ORDER BY record_kind, canonical_bytes, sequence_id"
            ).fetchall()
            assert any("checkpoint_evidence_order" in str(row) for row in plan)
            assert not any("TEMP B-TREE" in str(row).upper() for row in plan)
        with pytest.raises(ETLTechnicalError, match="already staged"):
            workspace.stage_checkpoint_bytes("event", iter((b"again",)))
    finally:
        workspace.close()


def _create(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, chunk_rows: int = 5_000):
    # Functional tests use a local test root; ACL behavior is covered separately.
    monkeypatch.setattr(spool, "_prepare_root", lambda root: Path(root))
    monkeypatch.setattr(spool, "_acl", lambda *args, **kwargs: None)
    monkeypatch.setattr(spool, "_verify_ntfs", lambda path: None)
    run_id = uuid4()
    workspace = ScratchWorkspace.create(
        root=tmp_path,
        run_id=run_id,
        archive_identity="archive/test.csv",
        archive_sha256="a" * 64,
        archive_size_bytes=10,
        chunk_rows=chunk_rows,
    )
    return workspace, run_id


def test_settings_have_positive_chunk_size_and_private_default() -> None:
    settings = Settings(_env_file=None)
    assert settings.etl_source_chunk_rows == 5_000
    assert settings.etl_scratch_folder == Path(__file__).resolve().parents[2] / "storage" / "scratch"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, etl_source_chunk_rows=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, etl_scratch_folder=Path(".tmp/scratch"))


def test_exact_raw_typed_and_invalid_mask_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_factory
) -> None:
    raw = raw_factory(5_001)
    raw.at[5_001, "ordered_quantity"] = "bad"
    raw.at[5_002, "order_date"] = "bad-date"
    raw.at[5_002, "customer_name"] = "  First   Last  "
    raw.at[5_001, "delay_reason"] = ""
    first, second = raw.iloc[:5_000], raw.iloc[5_000:]
    workspace, _ = _create(tmp_path, monkeypatch)
    try:
        workspace.append_chunk(first, normalize_and_coerce(first))
        workspace.append_chunk(second, normalize_and_coerce(second))
        assert workspace.row_count == 5_001
        workspace.finish()
        assert workspace.state == "COMPLETE"
        chunks = list(workspace.iter_chunks(read_rows=1_000))
        assert len(chunks) == 6
        assert all(len(part[0]) <= 1_000 for part in chunks)
        reconstructed_raw = pd.concat([part[0] for part in chunks])
        pd.testing.assert_frame_equal(reconstructed_raw, raw)
        assert reconstructed_raw.at[5_001, "delay_reason"] == ""
        expected = pd.concat(
            [normalize_and_coerce(first).dataframe, normalize_and_coerce(second).dataframe]
        )
        pd.testing.assert_frame_equal(pd.concat([part[1].dataframe for part in chunks]), expected)
        for column in normalize_and_coerce(first).invalid_type_masks:
            actual = pd.concat([part[1].invalid_type_masks[column] for part in chunks])
            expected_mask = pd.concat([
                normalize_and_coerce(first).invalid_type_masks[column],
                normalize_and_coerce(second).invalid_type_masks[column],
            ])
            assert actual.name == column
            assert actual.index.name == "source_row_number"
            assert actual.dtype == expected_mask.dtype
            pd.testing.assert_series_equal(actual, expected_mask)
    finally:
        workspace.close()


def test_mask_chunk_dtype_and_nullability_are_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_factory
) -> None:
    raw = raw_factory(3)
    first, second = raw.iloc[:2], raw.iloc[2:]
    first_result = normalize_and_coerce(first)
    original_second = normalize_and_coerce(second)
    nullable_mask = original_second.invalid_type_masks["transit_time_hours"].astype("boolean")
    nullable_mask.iloc[0] = pd.NA
    second_result = CoercionResult(
        original_second.dataframe,
        {**original_second.invalid_type_masks, "transit_time_hours": nullable_mask},
    )
    workspace, _ = _create(tmp_path, monkeypatch, chunk_rows=5)
    try:
        workspace.append_chunk(first, first_result)
        workspace.append_chunk(second, second_result)
        chunks = list(workspace.iter_chunks(read_rows=5))
        assert [len(part[0]) for part in chunks] == [2, 1]
        pd.testing.assert_series_equal(
            chunks[0][1].invalid_type_masks["transit_time_hours"],
            first_result.invalid_type_masks["transit_time_hours"],
        )
        pd.testing.assert_series_equal(
            chunks[1][1].invalid_type_masks["transit_time_hours"], nullable_mask,
        )
    finally:
        workspace.close()


def test_chunk_transaction_rolls_back_after_partial_insert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_factory
) -> None:
    raw = raw_factory(2).astype(object)
    typed = normalize_and_coerce(raw)
    raw.at[3, "customer_name"] = 123
    workspace, _ = _create(tmp_path, monkeypatch)
    try:
        with pytest.raises(ValueError, match="Raw CSV values"):
            workspace.append_chunk(raw, typed)
        assert workspace.row_count == 0
        assert workspace._connection.execute("SELECT COUNT(*) FROM raw_rows").fetchone()[0] == 0
        assert workspace._connection.execute("SELECT COUNT(*) FROM mask_chunks").fetchone()[0] == 0
        assert workspace.state == "INCOMPLETE"
    finally:
        workspace.close()


def test_reopen_verifies_identity_and_incomplete_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_rows: pd.DataFrame
) -> None:
    workspace, run_id = _create(tmp_path, monkeypatch)
    path = workspace.path
    workspace.append_chunk(raw_rows, normalize_and_coerce(raw_rows))
    workspace.close()
    with pytest.raises(ETLTechnicalError):
        ScratchWorkspace.open_existing(
            path, root=tmp_path, run_id=uuid4(), archive_identity="archive/test.csv",
            archive_sha256="a" * 64, archive_size_bytes=10,
        )
    reopened = ScratchWorkspace.open_existing(
        path, root=tmp_path, run_id=run_id, archive_identity="archive/test.csv",
        archive_sha256="a" * 64, archive_size_bytes=10,
    )
    reconstructed = next(reopened.iter_chunks())[1].invalid_type_masks
    expected = normalize_and_coerce(raw_rows).invalid_type_masks
    for column in expected:
        pd.testing.assert_series_equal(reconstructed[column], expected[column])
    reopened.discard_owned(require_incomplete=True)
    assert not path.exists()
    assert not path.parent.exists()


def test_completed_workspace_refuses_incomplete_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_rows: pd.DataFrame
) -> None:
    workspace, _ = _create(tmp_path, monkeypatch)
    try:
        workspace.append_chunk(raw_rows, normalize_and_coerce(raw_rows))
        workspace.finish()
        with pytest.raises(ETLTechnicalError, match="Completed scratch"):
            workspace.discard_owned(require_incomplete=True)
    finally:
        workspace.close()


def test_bounded_append_and_read_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_factory
) -> None:
    workspace, _ = _create(tmp_path, monkeypatch, chunk_rows=2)
    try:
        raw = raw_factory(3)
        with pytest.raises(ValueError, match="chunk size"):
            workspace.append_chunk(raw, normalize_and_coerce(raw))
        with pytest.raises(ValueError, match="read_rows"):
            list(workspace.iter_chunks(read_rows=3))
        assert workspace.row_count == 0
    finally:
        workspace.close()


def test_dq_schema_and_mask_order_survive_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_rows: pd.DataFrame,
) -> None:
    workspace, run_id = _create(tmp_path, monkeypatch, chunk_rows=2)
    first, second = raw_rows.iloc[:2], raw_rows.iloc[2:]
    expected_order = tuple(normalize_and_coerce(first).invalid_type_masks)
    path = workspace.path
    try:
        workspace.append_chunk(first, normalize_and_coerce(first))
        workspace.append_chunk(second, normalize_and_coerce(second))
        workspace.finish()
        with workspace.dq_session() as db:
            assert db.execute("PRAGMA temp_store").fetchone()[0] == 1
            assert db.execute("SELECT schema_version FROM workspace_meta").fetchone()[0] == 4
            assert tuple(row[0] for row in db.execute(
                "SELECT column_name FROM dq_mask_order ORDER BY ordinal"
            )) == expected_order
            assert db.execute("SELECT COUNT(*) FROM dq_work").fetchone()[0] == len(raw_rows)
            indexes = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )}
            assert {"dq_event_order", "dq_peer_order", "dq_work_order_id", "checkpoint_evidence_order"} <= indexes
    finally:
        workspace.close()
    reopened = ScratchWorkspace.open_existing(
        path, root=tmp_path, run_id=run_id,
        archive_identity="archive/test.csv", archive_sha256="a" * 64,
        archive_size_bytes=10, chunk_rows=2,
    )
    try:
        assert tuple(next(reopened.iter_chunks())[1].invalid_type_masks) == expected_order
    finally:
        reopened.close()


@pytest.mark.parametrize("old_version", [2, 3])
def test_old_dq_scratch_schema_rejected_without_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old_version: int,
) -> None:
    workspace, run_id = _create(tmp_path, monkeypatch)
    path = workspace.path
    workspace.close()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE workspace_meta SET schema_version = ?", (old_version,))
    with pytest.raises(ETLTechnicalError) as caught:
        ScratchWorkspace.open_existing(
            path, root=tmp_path, run_id=run_id,
            archive_identity="archive/test.csv", archive_sha256="a" * 64,
            archive_size_bytes=10,
        )
    assert caught.value.code == "SCRATCH_OPEN_FAILED"
    assert path.exists()


def test_later_chunk_mask_order_change_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_rows: pd.DataFrame,
) -> None:
    workspace, _ = _create(tmp_path, monkeypatch, chunk_rows=2)
    first, second = raw_rows.iloc[:2], raw_rows.iloc[2:]
    try:
        workspace.append_chunk(first, normalize_and_coerce(first))
        normalized = normalize_and_coerce(second)
        reordered = CoercionResult(
            normalized.dataframe,
            dict(reversed(tuple(normalized.invalid_type_masks.items()))),
        )
        with pytest.raises(ValueError, match="order changed"):
            workspace.append_chunk(second, reordered)
        assert workspace.row_count == len(first)
        assert workspace._connection.execute("SELECT COUNT(*) FROM dq_work").fetchone()[0] == len(first)
    finally:
        workspace.close()


def test_dq_session_rejects_foreign_sidecar_before_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_rows: pd.DataFrame,
) -> None:
    workspace, _ = _create(tmp_path, monkeypatch)
    workspace.append_chunk(raw_rows, normalize_and_coerce(raw_rows))
    workspace.finish()
    sidecar = Path(str(workspace.path) + "-journal")
    sidecar.write_bytes(b"foreign")
    original_acl = spool._acl

    def deny_sidecar(path: Path, **kwargs: object) -> None:
        targets = (path,) if isinstance(path, Path) else tuple(target for target, _ in path)
        if sidecar in targets:
            raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Sidecar ACL is unsafe")

    monkeypatch.setattr(spool, "_acl", deny_sidecar)
    try:
        with pytest.raises(ETLTechnicalError) as caught:
            with workspace.dq_session(write=True) as db:
                db.execute("UPDATE dq_meta SET state = 'PROCESSING'")
        assert caught.value.code == "SCRATCH_ACL_UNSAFE"
        assert sidecar.read_bytes() == b"foreign"
    finally:
        sidecar.unlink()
        monkeypatch.setattr(spool, "_acl", original_acl)
        workspace.close()


def test_dq_session_rejects_unbounded_memory_sqlite_temp_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_rows: pd.DataFrame,
) -> None:
    workspace, _ = _create(tmp_path, monkeypatch)
    try:
        workspace.append_chunk(raw_rows, normalize_and_coerce(raw_rows))
        workspace.finish()
        workspace._connection.execute("PRAGMA temp_store=MEMORY")
        with pytest.raises(ETLTechnicalError) as caught:
            with workspace.dq_session(write=True):
                pass
        assert caught.value.code == "SCRATCH_TEMP_UNSAFE"
        assert workspace._connection.execute("SELECT state FROM dq_meta").fetchone()[0] == "EMPTY"
    finally:
        workspace.close()


def test_foreign_path_and_symlink_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ETLTechnicalError):
        spool._safe_component(Path("relative/scratch"))
    with pytest.raises(ETLTechnicalError):
        spool._safe_component(tmp_path / ".." / "outside")
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("Windows symlink creation is unavailable")
    with pytest.raises(ETLTechnicalError, match="reparse"):
        spool._safe_component(link / "scratch")


def test_reparse_attribute_rejects_junction_without_link_privilege(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    junction = tmp_path / "junction"
    junction.mkdir()
    original_lstat = Path.lstat

    def marked_lstat(path: Path):
        if path == junction:
            return SimpleNamespace(st_mode=0, st_file_attributes=0x400)
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", marked_lstat)
    with pytest.raises(ETLTechnicalError, match="reparse"):
        spool._safe_component(junction / "workspace.sqlite3")


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL integration")
def test_permission_failure_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def unavailable(*args: object) -> None:
        raise OSError("simulated Windows API failure")

    monkeypatch.setattr(spool, "_windows_acl_api", unavailable)
    with pytest.raises(ETLTechnicalError) as caught:
        spool._acl(tmp_path)
    assert caught.value.code == "SCRATCH_ACL_UNAVAILABLE"


def test_insufficient_disk_fails_before_file_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(spool, "_prepare_root", lambda root: Path(root))

    class Disk:
        free = 1

    monkeypatch.setattr(spool.shutil, "disk_usage", lambda path: Disk())
    with pytest.raises(ETLTechnicalError) as caught:
        ScratchWorkspace.create(
            root=tmp_path, run_id=uuid4(), archive_identity="archive/test.csv",
            archive_sha256="a" * 64, archive_size_bytes=10,
        )
    assert caught.value.code == "SCRATCH_DISK_LOW"
    assert not list(tmp_path.iterdir())


def test_sqlite_write_failure_keeps_chunk_uncommitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_rows: pd.DataFrame
) -> None:
    workspace, _ = _create(tmp_path, monkeypatch)
    try:
        workspace._connection.execute("PRAGMA query_only=ON")
        with pytest.raises(ETLTechnicalError) as caught:
            workspace.append_chunk(raw_rows, normalize_and_coerce(raw_rows))
        assert caught.value.code == "SCRATCH_WRITE_FAILED"
        assert workspace.row_count == 0
        assert workspace.state == "INCOMPLETE"
    finally:
        workspace.close()


def test_unverified_sqlite_sidecar_blocks_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_rows: pd.DataFrame
) -> None:
    workspace, _ = _create(tmp_path, monkeypatch)
    sidecar = Path(str(workspace.path) + "-journal")
    sidecar.write_bytes(b"foreign")
    original = sidecar.stat()

    def deny_sidecar(path: Path, **kwargs: object) -> None:
        targets = (path,) if isinstance(path, Path) else tuple(target for target, _ in path)
        if sidecar in targets:
            raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Sidecar ACL is unsafe")

    original_acl = spool._acl
    monkeypatch.setattr(spool, "_acl", deny_sidecar)
    try:
        with pytest.raises(ETLTechnicalError) as caught:
            workspace.append_chunk(raw_rows, normalize_and_coerce(raw_rows))
        assert caught.value.code == "SCRATCH_ACL_UNSAFE"
        with pytest.raises(ETLTechnicalError) as metadata_error:
            _ = workspace.row_count
        assert metadata_error.value.code == "SCRATCH_ACL_UNSAFE"
        assert sidecar.read_bytes() == b"foreign"
        after = sidecar.stat()
        assert (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) == (
            original.st_dev, original.st_ino, original.st_size, original.st_mtime_ns
        )
        sidecar.unlink()
        monkeypatch.setattr(spool, "_acl", original_acl)
        assert workspace.row_count == 0
        workspace.append_chunk(raw_rows, normalize_and_coerce(raw_rows))
        assert workspace.row_count == len(raw_rows)
    finally:
        sidecar.unlink(missing_ok=True)
        workspace.close()


def test_owned_sqlite_journal_is_accepted_during_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, _ = _create(tmp_path, monkeypatch)
    try:
        workspace._connection.execute("BEGIN IMMEDIATE")
        workspace._connection.execute("UPDATE workspace_meta SET row_count = row_count + 1")
        assert Path(str(workspace.path) + "-journal").exists()
        workspace._verify_files()
        workspace._connection.rollback()
    finally:
        workspace.close()


def test_foreign_sidecar_blocks_all_sqlite_entry_points(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_rows: pd.DataFrame
) -> None:
    workspace, _ = _create(tmp_path, monkeypatch)
    sidecar = Path(str(workspace.path) + "-journal")
    sidecar.write_bytes(b"foreign")

    def deny_sidecar(path: Path, **kwargs: object) -> None:
        targets = (path,) if isinstance(path, Path) else tuple(target for target, _ in path)
        if sidecar in targets:
            raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Sidecar ACL is unsafe")

    monkeypatch.setattr(spool, "_acl", deny_sidecar)
    try:
        for operation in (
            lambda: workspace.state,
            lambda: workspace.row_count,
            workspace.finish,
            lambda: list(workspace.iter_chunks()),
            workspace.discard_owned,
            workspace.close,
        ):
            with pytest.raises(ETLTechnicalError) as caught:
                operation()
            assert caught.value.code == "SCRATCH_ACL_UNSAFE"
        assert sidecar.read_bytes() == b"foreign"
        assert workspace.path.exists()
    finally:
        sidecar.unlink(missing_ok=True)
        workspace.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL integration")
def test_workspace_boundary_checks_every_target_without_powershell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_acl = spool._acl
    workspace, _ = _create(tmp_path, monkeypatch)
    sidecar = Path(str(workspace.path) + "-journal")
    sidecar.write_bytes(b"owned")
    launches: list[object] = []
    verified: list[tuple[Path, str]] = []

    def record_launch(*args: object, **kwargs: object) -> SimpleNamespace:
        launches.append(args)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(spool, "_acl", real_acl)
    monkeypatch.setattr(spool, "_verify_acl_handle", lambda path, action: verified.append((path, action)))
    monkeypatch.setattr(spool.subprocess, "run", record_launch)
    try:
        workspace._verify_files()
        assert launches == []
        assert verified == [
            (tmp_path.parent, "parent"),
            (tmp_path, "verify"),
            (workspace.path.parent, "verify"),
            (workspace.path, "verify"),
            (sidecar, "verify"),
        ]
    finally:
        monkeypatch.setattr(spool, "_acl", lambda *args, **kwargs: None)
        sidecar.unlink()
        workspace.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL integration")
def test_batched_acl_failure_and_midcheck_foreign_file_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_acl = spool._acl
    workspace, _ = _create(tmp_path, monkeypatch)
    monkeypatch.setattr(spool, "_acl", real_acl)
    foreign = workspace.path.parent / "unexpected.txt"
    try:
        def deny(*args: object) -> None:
            raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Simulated unsafe DACL")

        monkeypatch.setattr(spool, "_verify_acl_handle", deny)
        with pytest.raises(ETLTechnicalError) as rejected:
            _ = workspace.state
        assert rejected.value.code == "SCRATCH_ACL_UNSAFE"

        def add_foreign(*args: object) -> None:
            foreign.write_bytes(b"foreign")

        monkeypatch.setattr(spool, "_verify_acl_handle", add_foreign)
        with pytest.raises(ETLTechnicalError) as changed:
            _ = workspace.state
        assert changed.value.code == "SCRATCH_PATH_INVALID"
        assert foreign.read_bytes() == b"foreign"
    finally:
        foreign.unlink(missing_ok=True)
        monkeypatch.setattr(spool, "_acl", lambda *args, **kwargs: None)
        workspace.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL integration")
def test_batched_acl_rejects_file_identity_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace, _ = _create(tmp_path, monkeypatch)
    real_snapshot = spool._security_snapshot
    calls = 0

    def changed_snapshot(path: Path) -> tuple[tuple[str, int, int], ...]:
        nonlocal calls
        calls += 1
        snapshot = real_snapshot(path)
        if calls == 2:
            return tuple(
                (name, device, inode + 1 if name == str(workspace.path) else inode)
                for name, device, inode in snapshot
            )
        return snapshot

    monkeypatch.setattr(spool, "_security_snapshot", changed_snapshot)
    try:
        with pytest.raises(ETLTechnicalError) as changed:
            _ = workspace.state
        assert changed.value.code == "SCRATCH_IDENTITY_MISMATCH"
    finally:
        monkeypatch.setattr(spool, "_security_snapshot", real_snapshot)
        workspace.close()


def test_unexpected_sibling_blocks_reopen_without_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, run_id = _create(tmp_path, monkeypatch)
    path = workspace.path
    workspace.close()
    foreign = path.parent / "unexpected.txt"
    foreign.write_text("foreign", encoding="utf-8")
    with pytest.raises(ETLTechnicalError) as caught:
        ScratchWorkspace.open_existing(
            path, root=tmp_path, run_id=run_id, archive_identity="archive/test.csv",
            archive_sha256="a" * 64, archive_size_bytes=10,
        )
    assert caught.value.code == "SCRATCH_PATH_INVALID"
    assert foreign.read_text(encoding="utf-8") == "foreign"
    assert path.exists()


def test_corrupt_workspace_fails_closed_without_deleting_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, run_id = _create(tmp_path, monkeypatch)
    path = workspace.path
    workspace.close()
    path.write_bytes(b"corrupt")
    with pytest.raises(ETLTechnicalError) as caught:
        ScratchWorkspace.open_existing(
            path, root=tmp_path, run_id=run_id, archive_identity="archive/test.csv",
            archive_sha256="a" * 64, archive_size_bytes=10,
        )
    assert caught.value.code == "SCRATCH_OPEN_FAILED"
    assert path.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL integration")
def test_windows_acl_can_secure_and_verify_new_directory(tmp_path: Path) -> None:
    private = tmp_path / "private"
    private.mkdir()
    spool._acl(private, secure=True)
    spool._acl(private)
    owned_file = private / "owned.sqlite3-journal"
    owned_file.write_bytes(b"owned")
    spool._acl(owned_file)
    spool._acl(((private, "verify"), (owned_file, "verify")))
    # A separate process reads the persisted Windows ACL without calling _acl.
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    probe = r"""
$ErrorActionPreference = 'Stop'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$allowed = @($user, 'S-1-5-18', 'S-1-5-32-544')
$acl = [IO.Directory]::GetAccessControl($env:SCA_SCRATCH_ACL_TARGET)
if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $user) { exit 1 }
if (-not $acl.AreAccessRulesProtected) { exit 2 }
foreach ($checked in @($acl, [IO.File]::GetAccessControl($env:SCA_SCRATCH_ACL_SIDECAR))) {
    if ($checked.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $user) { exit 3 }
    $userFull = $false
    foreach ($rule in $checked.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.IdentityReference.Value -notin $allowed) { exit 4 }
        if ($rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow) { exit 5 }
        if ($rule.IdentityReference.Value -eq $user -and
            ($rule.FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -eq
            [Security.AccessControl.FileSystemRights]::FullControl) { $userFull = $true }
    }
    if (-not $userFull) { exit 6 }
}
"""
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", probe],
        env={**os.environ, "SCA_SCRATCH_ACL_TARGET": str(private),
             "SCA_SCRATCH_ACL_SIDECAR": str(owned_file)},
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr


def _legacy_acl_verdict(target: Path) -> bool:
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", spool._ACL_SCRIPT],
        env={**os.environ, "SCA_SCRATCH_ACL_CHECKS": json.dumps(
            [{"path": str(target), "action": "verify"}]
        )},
        capture_output=True, text=True, timeout=30, check=False,
    )
    return result.returncode == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL integration")
def test_win32_acl_matches_legacy_for_valid_and_rejected_rules(tmp_path: Path) -> None:
    private = tmp_path / "private"
    private.mkdir()
    spool._acl(private, secure=True)
    assert _legacy_acl_verdict(private)
    spool._acl(private)
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    mutations = (
        "$acl.SetAccessRuleProtection($false, $true)",
        "$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new("
        "[Security.Principal.SecurityIdentifier]::new('S-1-1-0'), "
        "[Security.AccessControl.FileSystemRights]::Traverse, "
        "[Security.AccessControl.AccessControlType]::Allow))",
        "$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new("
        "[Security.Principal.SecurityIdentifier]::new('S-1-1-0'), "
        "[Security.AccessControl.FileSystemRights]::WriteData, "
        "[Security.AccessControl.AccessControlType]::Deny))",
    )
    for mutation in mutations:
        try:
            result = subprocess.run(
                [str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                 "$ErrorActionPreference='Stop'; "
                 "$acl=[IO.Directory]::GetAccessControl($env:SCA_TEST_TARGET); "
                 f"{mutation}; "
                 "[IO.Directory]::SetAccessControl($env:SCA_TEST_TARGET,$acl)"],
                env={**os.environ, "SCA_TEST_TARGET": str(private)},
                capture_output=True, text=True, timeout=30, check=False,
            )
            assert result.returncode == 0, result.stderr
            assert not _legacy_acl_verdict(private)
            with pytest.raises(ETLTechnicalError) as caught:
                spool._acl(private)
            assert caught.value.code == "SCRATCH_ACL_UNSAFE"
        finally:
            spool._acl(private, secure=True)


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL integration")
def test_win32_acl_rejects_wrong_owner_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    private = tmp_path / "private"
    private.mkdir()
    spool._acl(private, secure=True)
    monkeypatch.setattr(spool, "_win32_user_sid", lambda *args: "S-1-5-21-0")
    with pytest.raises(ETLTechnicalError) as caught:
        spool._acl(private)
    assert caught.value.code == "SCRATCH_ACL_UNSAFE"


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL integration")
def test_win32_acl_detects_path_substitution_during_handle_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    private = tmp_path / "private"
    private.mkdir()
    spool._acl(private, secure=True)
    target = private / "workspace.sqlite3"
    moved = private / "original.sqlite3"
    target.write_bytes(b"original")
    original_sid = spool._win32_sid
    calls = 0

    def substitute(sid: int, kernel: object, security: object) -> str:
        nonlocal calls
        calls += 1
        if calls == 2:  # Owner read occurs after the first handle opens.
            target.rename(moved)
            target.write_bytes(b"replacement")
        return original_sid(sid, kernel, security)

    monkeypatch.setattr(spool, "_win32_sid", substitute)
    with pytest.raises(ETLTechnicalError) as caught:
        spool._acl(target)
    assert caught.value.code == "SCRATCH_IDENTITY_MISMATCH"


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL integration")
def test_only_new_directory_security_launches_powershell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    private = tmp_path / "private"
    private.mkdir()
    original_run = subprocess.run
    launches: list[object] = []

    def counted_run(*args: object, **kwargs: object):
        launches.append(args)
        return original_run(*args, **kwargs)

    monkeypatch.setattr(spool.subprocess, "run", counted_run)
    spool._acl(private, secure=True)
    spool._acl(private)
    spool._acl(((private, "verify"), (private, "verify")))
    assert len(launches) == 1


def test_explicit_schemas_cover_all_canonical_values() -> None:
    assert len(CANONICAL_COLUMNS) == 69
    assert spool._RAW_COLUMNS_SQL.count("TEXT NOT NULL") == 69
    assert sum(spool._TYPED_COLUMNS_SQL.count(f'"{column}"') for column in CANONICAL_COLUMNS) == 69
