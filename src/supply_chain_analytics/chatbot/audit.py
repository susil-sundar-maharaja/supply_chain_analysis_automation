"""Privacy-safe audit logging for chatbot runtime turns.

PRD §16.5 requirement 8:
"Each turn writes a privacy-safe audit record (turn ID, call counts, tool names,
retry counts, verifier reason codes, token usage); question text, real names and
raw LLM output are not stored."
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import threading
from typing import Any, Iterable, Protocol

from supply_chain_analytics.ai.models import TokenUsage


class AuditPrivacyViolationError(ValueError):
    """Raised when an audit record or sink encounters forbidden sensitive strings."""


class AuditSinkError(RuntimeError):
    """Raised when an audit log path is unsafe (symlink, non-regular file, group/world accessible)."""


class AuditWriteError(AuditSinkError, OSError):
    """Raised when one audit record could not be written (I/O failure, size cap, or the file changed)."""


AUDIT_STATUSES = frozenset({"COMPLETED", "FAILED", "REJECTED", "ABORTED"})
_REASON_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MIN_FORBIDDEN_NAME_CHARS = 3


@dataclass(frozen=True, slots=True)
class TurnAuditRecord:
    """Privacy-safe operational audit record for a single chatbot interaction turn.

    Notice: Under PRD §16.5, user questions, real customer/carrier names, prompts,
    and raw LLM completions are strictly excluded from audit records.
    """
    turn_id: str
    session_id: str | None = None
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    llm_call_count: int = 0
    tool_names: tuple[str, ...] = ()
    plan_retry_count: int = 0
    answer_retry_count: int = 0
    verifier_reason_codes: tuple[str, ...] = ()
    token_usage: TokenUsage = field(default_factory=lambda: TokenUsage(0, 0, 0))
    duration_ms: float | None = None
    status: str = "COMPLETED"

    def to_dict(self) -> dict[str, Any]:
        """Convert record to a JSON-serializable dictionary."""
        return {
            "turn_id": self.turn_id,
            "session_id": self.session_id,
            "timestamp": self.timestamp.isoformat(),
            "llm_call_count": self.llm_call_count,
            "tool_names": list(self.tool_names),
            "plan_retry_count": self.plan_retry_count,
            "answer_retry_count": self.answer_retry_count,
            "verifier_reason_codes": list(self.verifier_reason_codes),
            "token_usage": {
                "prompt_tokens": self.token_usage.prompt_tokens,
                "completion_tokens": self.token_usage.completion_tokens,
                "total_tokens": self.token_usage.total_tokens,
            },
            "duration_ms": self.duration_ms,
            "status": self.status,
        }


def validate_audit_record(record: TurnAuditRecord) -> None:
    """Reject records whose free-form fields could carry text: every field must be a closed, code-shaped value."""
    if record.status not in AUDIT_STATUSES:
        raise AuditPrivacyViolationError("Audit record status is not an approved status.")
    if not isinstance(record.turn_id, str) or not _ID_RE.fullmatch(record.turn_id):
        raise AuditPrivacyViolationError("Audit record turn_id is not an identifier.")
    if record.session_id is not None and (not isinstance(record.session_id, str) or not _ID_RE.fullmatch(record.session_id)):
        raise AuditPrivacyViolationError("Audit record session_id is not an identifier.")
    for code in record.verifier_reason_codes:
        if not isinstance(code, str) or not _REASON_CODE_RE.fullmatch(code):
            raise AuditPrivacyViolationError("Audit record reason code is not a code.")
    for tool in record.tool_names:
        if not isinstance(tool, str) or not _TOOL_NAME_RE.fullmatch(tool):
            raise AuditPrivacyViolationError("Audit record tool name is not a tool identifier.")


def _string_values(value: Any):
    """Yield every string value (never mapping keys) in a JSON-like structure."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _string_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _string_values(item)


def assert_privacy_safe(record: TurnAuditRecord, forbidden_texts: Iterable[str]) -> None:
    """Validate that no string value of the audit record contains forbidden sensitive text.

    Names (3+ characters) are matched as case-insensitive whole words; multi-word texts such as a user
    question are also matched as case-sensitive substrings. JSON keys are never scanned.

    Args:
        record: The TurnAuditRecord to check.
        forbidden_texts: Strings that must not appear (e.g. raw question, real entity names).
    """
    # Only the free identifier fields can carry text; every other field is validated against a closed set
    # (status, reason codes, tool names) or is code-generated (timestamp, counters).
    values = [v for v in (record.turn_id, record.session_id) if isinstance(v, str)]
    for text in forbidden_texts:
        stripped = text.strip()
        if len(stripped) < _MIN_FORBIDDEN_NAME_CHARS:
            continue
        word_pattern = re.compile(rf"(?<!\w){re.escape(stripped)}(?!\w)", re.IGNORECASE)
        is_phrase = any(ch.isspace() for ch in stripped)
        for value in values:
            if word_pattern.search(value) or (is_phrase and stripped in value):
                raise AuditPrivacyViolationError(
                    "Privacy-safe audit record contains forbidden sensitive text."
                )


def _checked(record: TurnAuditRecord, forbidden_texts: Iterable[str]) -> None:
    validate_audit_record(record)
    assert_privacy_safe(record, forbidden_texts)


class AuditRecorder(Protocol):
    """Interface for writing and querying privacy-safe audit records."""

    def record_turn(self, record: TurnAuditRecord, *, forbidden_texts: Iterable[str] = ()) -> None:
        """Persist a single turn audit record after validating it against ``forbidden_texts``.

        Implementations must accept ``forbidden_texts`` (keyword) or ``**kwargs``; the harness checks this at
        construction and also runs the privacy check itself before calling the sink.
        """
        ...

    def get_records(self, session_id: str | None = None) -> list[TurnAuditRecord]:
        """Retrieve stored audit records, optionally filtered by session_id."""
        ...


class InMemoryAuditSink:
    """In-memory audit recorder for testing and non-persisted sessions."""

    def __init__(self) -> None:
        self._records: list[TurnAuditRecord] = []

    def record_turn(self, record: TurnAuditRecord, *, forbidden_texts: Iterable[str] = ()) -> None:
        _checked(record, forbidden_texts)
        self._records.append(record)

    def get_records(self, session_id: str | None = None) -> list[TurnAuditRecord]:
        if session_id is None:
            return list(self._records)
        return [r for r in self._records if r.session_id == session_id]


_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
DEFAULT_AUDIT_MAX_BYTES = 10 * 1024 * 1024
_WRITE_LOCKS: dict[str, threading.Lock] = {}
_WRITE_LOCKS_GUARD = threading.Lock()


def _is_reparse_point(info: Any) -> bool:
    """True for a Windows reparse point (junction or symlink) given an lstat result."""
    return bool(getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT)


def _is_link_like(path: Path) -> bool:
    """True when the path itself is a symbolic link, junction or reparse point (a missing path is not)."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or _is_reparse_point(info)


def _lock_for(path: Path) -> threading.Lock:
    with _WRITE_LOCKS_GUARD:
        return _WRITE_LOCKS.setdefault(str(path), threading.Lock())


def _file_is_private(info: os.stat_result) -> bool:
    """Regular, single-linked, and (POSIX) owned by the user and closed to group and others."""
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return False
    if os.name != "nt" and (info.st_mode & 0o077 or info.st_uid != os.geteuid()):
        return False
    return True


class JsonlAuditSink:
    """File-backed audit recorder writing JSON-Lines to a private (0600) log file.

    The parent chain from the user home to the log folder must contain no link or reparse point; on POSIX the
    log folder must be owned by the user and closed to group/other writes. A write that would pass ``max_bytes``
    fails (no rotation, no deletion). Windows DACLs are not verified.
    """

    def __init__(self, log_path: Path | str, *, max_bytes: int = DEFAULT_AUDIT_MAX_BYTES) -> None:
        raw = Path(log_path)
        self.max_bytes = max_bytes
        raw.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._check_parent_chain(raw.parent)
        if _is_link_like(raw):
            raise AuditSinkError("Audit log path must not be a symbolic link or junction.")
        if os.path.lexists(raw):
            info = os.lstat(raw)
            if not stat.S_ISREG(info.st_mode):
                raise AuditSinkError("Audit log path must be a regular file.")
            if info.st_nlink != 1:
                raise AuditSinkError("Audit log file must not have additional hard links.")
            if os.name != "nt" and info.st_mode & 0o077:
                raise AuditSinkError("Audit log file must not be accessible to group or others.")
            if info.st_size >= max_bytes:
                raise AuditSinkError("Audit log file has reached its size limit.")
        self.log_path = raw.resolve()
        self._lock = _lock_for(self.log_path)

    @staticmethod
    def _check_parent_chain(parent: Path) -> None:
        home = Path.home()
        if parent.is_relative_to(home):
            chain = []
            current = home
            for part in parent.relative_to(home).parts:
                current = current / part
                chain.append(current)
        else:
            chain = [parent]
        for component in chain:
            if _is_link_like(component):
                raise AuditSinkError("Audit log folder must not contain a symbolic link or junction.")
        info = os.lstat(parent)
        if not stat.S_ISDIR(info.st_mode):
            raise AuditSinkError("Audit log folder is not a directory.")
        if os.name != "nt" and (info.st_uid != os.geteuid() or info.st_mode & 0o022):
            raise AuditSinkError("Audit log folder must be owned by the user and not writable by others.")

    def record_turn(self, record: TurnAuditRecord, *, forbidden_texts: Iterable[str] = ()) -> None:
        _checked(record, forbidden_texts)
        payload = (json.dumps(record.to_dict()) + "\n").encode("utf-8")
        flags = (
            os.O_WRONLY | os.O_APPEND | os.O_CREAT
            | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        )
        try:
            with self._lock:
                fd = os.open(self.log_path, flags, 0o600)
                try:
                    info = os.fstat(fd)
                    if not _file_is_private(info):
                        raise AuditWriteError("Audit record could not be written.")
                    if info.st_size + len(payload) > self.max_bytes:
                        raise AuditWriteError("Audit record could not be written.")
                    view = memoryview(payload)
                    while view:
                        written = os.write(fd, view)
                        view = view[written:]
                finally:
                    os.close(fd)
        except AuditWriteError:
            raise
        except OSError as exc:
            raise AuditWriteError("Audit record could not be written.") from exc

    def get_records(self, session_id: str | None = None) -> list[TurnAuditRecord]:
        if not self.log_path.exists():
            return []
        records: list[TurnAuditRecord] = []
        with open(self.log_path, "r", encoding="utf-8") as f:
            for line in f:
                stripped = line.strip()
                if not stripped:
                    continue
                data = json.loads(stripped)
                tu_data = data.get("token_usage", {})
                rec = TurnAuditRecord(
                    turn_id=data["turn_id"],
                    session_id=data.get("session_id"),
                    timestamp=datetime.fromisoformat(data["timestamp"]),
                    llm_call_count=data.get("llm_call_count", 0),
                    tool_names=tuple(data.get("tool_names", ())),
                    plan_retry_count=data.get("plan_retry_count", 0),
                    answer_retry_count=data.get("answer_retry_count", 0),
                    verifier_reason_codes=tuple(data.get("verifier_reason_codes", ())),
                    token_usage=TokenUsage(
                        prompt_tokens=tu_data.get("prompt_tokens", 0),
                        completion_tokens=tu_data.get("completion_tokens", 0),
                        total_tokens=tu_data.get("total_tokens", 0),
                    ),
                    duration_ms=data.get("duration_ms"),
                    status=data.get("status", "COMPLETED"),
                )
                if session_id is None or rec.session_id == session_id:
                    records.append(rec)
        return records
