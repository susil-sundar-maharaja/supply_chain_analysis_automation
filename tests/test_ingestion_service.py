from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from supply_chain_analytics.config.settings import Settings
from supply_chain_analytics.ingestion.errors import (
    ErrorCode,
    RetryableIngestionError,
)
from supply_chain_analytics.ingestion.repository import FileRecord, RunRecord
from supply_chain_analytics.ingestion.service import (
    FileObservation,
    IngestionService,
    sanitize_filename,
)


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def sleep(self, seconds: float) -> None:
        self.value += seconds


class FakeRepository:
    def __init__(self) -> None:
        self.files: dict[str, FileRecord] = {}
        self.runs: dict[UUID, RunRecord] = {}
        self.identifiers: dict[str, UUID] = {}
        self.update_details: dict[UUID, dict[str, Any]] = {}

    def find_file_by_checksum(self, checksum_sha256: str) -> FileRecord | None:
        return self.files.get(checksum_sha256)

    def find_run_by_source_identifier(self, source_identifier: str) -> RunRecord | None:
        run_id = self.identifiers.get(source_identifier)
        return self.runs.get(run_id) if run_id else None

    def create_run(
        self,
        *,
        run_id: UUID,
        source_identifier: str,
        original_filename: str,
        file_id: UUID | None = None,
        status: str = "RECEIVED",
    ) -> RunRecord:
        run = RunRecord(run_id, file_id, source_identifier, original_filename, status)
        self.runs[run_id] = run
        self.identifiers[source_identifier] = run_id
        return run

    def attach_canonical_file(self, **values: Any) -> tuple[FileRecord, bool]:
        checksum = values["checksum_sha256"]
        existing = self.files.get(checksum)
        created = existing is None
        record = existing or FileRecord(
            values["file_id"],
            checksum,
            values["original_filename"],
            values["archived_path"],
            values["file_size_bytes"],
        )
        self.files[checksum] = record
        run = self.runs[values["run_id"]]
        self.runs[run.ingestion_run_id] = replace(
            run, file_id=record.file_id, status="RECEIVED" if created else "DUPLICATE"
        )
        return record, created

    def update_run(self, run_id: UUID, **values: Any) -> None:
        run = self.runs[run_id]
        self.runs[run_id] = replace(
            run,
            status=values["status"],
            file_id=values.get("file_id", run.file_id),
        )
        self.update_details[run_id] = values

    def list_unresolved_folder_runs(self) -> list[RunRecord]:
        return [run for run in self.runs.values() if run.status == "RECEIVED"]


@pytest.fixture
def ingestion(tmp_path: Path) -> tuple[IngestionService, FakeRepository, Settings]:
    settings = Settings(
        _env_file=None,
        input_folder=tmp_path / "inbox",
        archive_folder=tmp_path / "archive",
        rejected_folder=tmp_path / "rejected",
        log_folder=tmp_path / "logs",
        file_stability_interval_seconds=1,
        file_stability_required_checks=3,
        file_stability_timeout_seconds=10,
        max_input_file_size_bytes=100,
    )
    repository = FakeRepository()
    clock = FakeClock()
    service = IngestionService(
        settings, repository, sleeper=clock.sleep, clock=clock
    )
    service.ensure_directories()
    return service, repository, settings


def write_input(settings: Settings, name: str, content: bytes = b"a,b\n1,2\n") -> Path:
    path = settings.input_folder / name
    path.write_bytes(content)
    return path


def test_new_csv_is_archived_and_ready(ingestion: Any) -> None:
    service, repository, settings = ingestion
    source = write_input(settings, "orders.csv")
    result = service.process(source)

    assert result.status == "RECEIVED"
    assert result.ready_for_future_etl
    assert not source.exists()
    archive = next(settings.archive_folder.rglob("*.csv"))
    assert archive.read_bytes() == b"a,b\n1,2\n"
    assert result.checksum_sha256 in archive.name
    assert len(repository.files) == len(repository.runs) == 1


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("notes.txt", b"not csv", ErrorCode.UNSUPPORTED_FILE_TYPE),
        ("empty.csv", b"", ErrorCode.EMPTY_FILE),
        ("huge.csv", b"x" * 101, ErrorCode.FILE_TOO_LARGE),
    ],
)
def test_invalid_file_is_rejected_with_reason_sidecar(
    ingestion: Any, name: str, content: bytes, reason: ErrorCode
) -> None:
    service, repository, settings = ingestion
    result = service.process(write_input(settings, name, content))

    assert result.status == "REJECTED"
    sidecar = next(settings.rejected_folder.glob("*.reason.json"))
    payload = json.loads(sidecar.read_text(encoding="utf-8"))
    assert payload["reason_code"] == reason
    assert repository.update_details[result.run_id]["status"] == "REJECTED"


def test_rejected_file_is_copied_into_destination_before_source_removal(
    ingestion: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _, settings = ingestion
    source = write_input(settings, "invalid.txt", b"synthetic invalid input")
    original_replace = os.replace
    copied_file = False

    def observe_replace(src: os.PathLike[str], dst: os.PathLike[str]) -> None:
        nonlocal copied_file
        if Path(dst).suffix == ".txt":
            assert Path(src).parent == settings.rejected_folder
            assert Path(src).read_bytes() == b"synthetic invalid input"
            assert source.exists()
            copied_file = True
        original_replace(src, dst)

    monkeypatch.setattr(os, "replace", observe_replace)
    result = service.process(source)

    assert result.status == "REJECTED"
    assert copied_file
    assert not source.exists()
    rejected = next(settings.rejected_folder.glob("*.txt"))
    assert rejected.read_bytes() == b"synthetic invalid input"


@pytest.mark.parametrize("name", ["copy.tmp", "copy.part", "~$orders.csv", ".gitkeep"])
def test_temporary_noise_is_ignored(ingestion: Any, name: str) -> None:
    service, repository, settings = ingestion
    source = write_input(settings, name)
    assert service.process(source).status == "IGNORED"
    assert source.exists()
    assert not repository.runs


def test_outside_path_is_rejected_without_moving_source(
    ingestion: Any, tmp_path: Path
) -> None:
    service, _, _ = ingestion
    outside = tmp_path / "outside.csv"
    outside.write_bytes(b"x")
    assert service.process(outside).status == "REJECTED"
    assert outside.exists()


def test_symlink_style_candidate_is_rejected_without_os_privileges(
    ingestion: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _, settings = ingestion
    source = write_input(settings, "linked.csv")
    original = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: True if self == source else original(self),
    )
    assert service.process(source).status == "REJECTED"
    assert source.exists()


def test_streaming_sha256_is_correct(ingestion: Any) -> None:
    service, _, settings = ingestion
    content = b"sku,qty\nA,4\n"
    result = service.process(write_input(settings, "stock.csv", content))
    assert result.checksum_sha256 == hashlib.sha256(content).hexdigest()


def test_same_name_and_content_later_is_duplicate(ingestion: Any) -> None:
    service, repository, settings = ingestion
    first_source = write_input(settings, "orders.csv")
    first_mtime_ns = first_source.stat().st_mtime_ns
    first = service.process(first_source)
    second_source = write_input(settings, "orders.csv")
    later_mtime_ns = first_mtime_ns + 1_000_000_000
    os.utime(second_source, ns=(later_mtime_ns, later_mtime_ns))
    second = service.process(second_source)
    assert first.status == "RECEIVED"
    assert second.status == "DUPLICATE"
    assert not second.ready_for_future_etl
    assert len(repository.files) == 1
    assert len(repository.runs) == 2


def test_same_content_different_name_is_duplicate(ingestion: Any) -> None:
    service, repository, settings = ingestion
    first = service.process(write_input(settings, "one.csv", b"same"))
    second = service.process(write_input(settings, "two.csv", b"same"))
    assert (first.status, second.status) == ("RECEIVED", "DUPLICATE")
    assert repository.runs[second.run_id].original_filename == "two.csv"
    assert len(repository.files) == 1


def test_same_name_different_content_creates_new_file(ingestion: Any) -> None:
    service, repository, settings = ingestion
    first = service.process(write_input(settings, "orders.csv", b"first"))
    second = service.process(write_input(settings, "orders.csv", b"second"))
    assert first.status == second.status == "RECEIVED"
    assert first.file_id != second.file_id
    assert len(repository.files) == 2


def test_existing_archive_is_reused_and_missing_archive_is_repaired(
    ingestion: Any
) -> None:
    service, _, settings = ingestion
    first = service.process(write_input(settings, "one.csv", b"same"))
    archive = service._archive_path(first.archived_path)
    archive.unlink()
    second = service.process(write_input(settings, "two.csv", b"same"))
    assert second.status == "DUPLICATE"
    assert archive.read_bytes() == b"same"


def test_archive_integrity_conflict_fails_and_retains_source(ingestion: Any) -> None:
    service, repository, settings = ingestion
    first = service.process(write_input(settings, "one.csv", b"same"))
    service._archive_path(first.archived_path).write_bytes(b"evil")
    source = write_input(settings, "two.csv", b"same")
    with pytest.raises(RetryableIngestionError) as caught:
        service.process(source)
    assert caught.value.code == ErrorCode.ARCHIVE_INTEGRITY_FAILURE
    assert source.exists()
    failed = list(repository.runs.values())[-1]
    assert failed.status == "FAILED"


def test_archive_failure_marks_failed_and_retains_source(
    ingestion: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, repository, settings = ingestion
    source = write_input(settings, "orders.csv")

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("simulated")

    monkeypatch.setattr(service, "_copy_to_canonical_archive", fail)
    with pytest.raises(RetryableIngestionError):
        service.process(source)
    assert source.exists()
    assert next(iter(repository.runs.values())).status == "FAILED"


def test_database_failure_leaves_source(ingestion: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    service, repository, settings = ingestion
    source = write_input(settings, "orders.csv")
    monkeypatch.setattr(
        repository,
        "find_run_by_source_identifier",
        lambda _identity: (_ for _ in ()).throw(RuntimeError("database down")),
    )
    with pytest.raises(RuntimeError, match="database down"):
        service.process(source)
    assert source.exists()


def test_mutation_during_hash_restarts_stability(ingestion: Any) -> None:
    service, _, settings = ingestion
    source = write_input(settings, "orders.csv")
    original = service._hash_with_post_stat
    calls = 0

    def changing(path: Path) -> tuple[str, FileObservation]:
        nonlocal calls
        calls += 1
        digest, observation = original(path)
        if calls == 1:
            return digest, FileObservation(observation.size + 1, observation.mtime_ns + 1)
        return digest, observation

    service._hash_with_post_stat = changing  # type: ignore[method-assign]
    assert service.process(source).status == "RECEIVED"
    assert calls == 2


def test_persistently_changing_file_times_out_without_real_sleep(
    ingestion: Any
) -> None:
    service, repository, settings = ingestion
    source = write_input(settings, "orders.csv")
    counter = 0
    real_stat = source.stat()

    def changing_stat(_path: Path) -> Any:
        nonlocal counter
        counter += 1
        return SimpleNamespace(
            st_mode=real_stat.st_mode,
            st_size=real_stat.st_size,
            st_mtime_ns=real_stat.st_mtime_ns + counter,
            st_file_attributes=0,
        )

    service.stat_reader = changing_stat
    result = service.process(source)
    assert result.status == "REJECTED"
    assert next(iter(repository.update_details.values()))["failure_code"] == ErrorCode.FILE_UNSTABLE


def test_persistently_unreadable_file_is_rejected_without_real_sleep(
    ingestion: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, repository, settings = ingestion
    source = write_input(settings, "orders.csv")

    def unreadable(_path: Path) -> tuple[str, FileObservation]:
        raise PermissionError("locked")

    monkeypatch.setattr(service, "_hash_with_post_stat", unreadable)
    result = service.process(source)
    assert result.status == "REJECTED"
    assert next(iter(repository.update_details.values()))["failure_code"] == ErrorCode.FILE_UNREADABLE


def test_repeated_same_physical_receipt_resumes_without_new_run(ingestion: Any) -> None:
    service, repository, settings = ingestion
    source = write_input(settings, "orders.csv")
    observation = FileObservation(source.stat().st_size, source.stat().st_mtime_ns)
    checksum = hashlib.sha256(source.read_bytes()).hexdigest()
    identity = service._source_identifier(source, observation, checksum)
    run = repository.create_run(
        run_id=UUID("00000000-0000-0000-0000-000000000001"),
        source_identifier=identity,
        original_filename=source.name,
    )
    result = service.process(source)
    assert result.run_id == run.ingestion_run_id
    assert len(repository.runs) == 1


def test_crash_after_archive_before_attachment_is_reconciled(ingestion: Any) -> None:
    service, repository, settings = ingestion
    source = write_input(settings, "orders.csv")
    observation = FileObservation(source.stat().st_size, source.stat().st_mtime_ns)
    checksum = hashlib.sha256(source.read_bytes()).hexdigest()
    identity = service._source_identifier(source, observation, checksum)
    run = repository.create_run(
        run_id=UUID("00000000-0000-0000-0000-000000000002"),
        source_identifier=identity,
        original_filename=source.name,
    )
    service._archive_new(source, checksum, observation.size)
    result = service.process(source)
    assert result.run_id == run.ingestion_run_id
    assert result.status == "RECEIVED"
    assert len(repository.runs) == 1


def test_committed_receipt_with_inbox_residue_is_cleanup_only(
    ingestion: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, repository, settings = ingestion
    source = write_input(settings, "orders.csv")
    monkeypatch.setattr(service, "_remove_inbox_copy", lambda *_args: None)
    first = service.process(source)
    assert source.exists()
    monkeypatch.undo()
    second = service.process(source)
    assert second.run_id == first.run_id
    assert second.status == "RECEIVED"
    assert not source.exists()
    assert len(repository.runs) == 1


def test_sanitize_filename_handles_windows_names() -> None:
    assert sanitize_filename("../CON.csv").startswith("_CON")
    assert sanitize_filename('bad<name>?.CSV') == "bad_name__.csv"
    assert len(sanitize_filename("x" * 200 + ".csv")) <= 100
