"""Tests for AGENT-M2 Privacy-Safe Audit Record."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
import pytest

from supply_chain_analytics.chatbot.audit import (
    AuditPrivacyViolationError,
    InMemoryAuditSink,
    JsonlAuditSink,
    TurnAuditRecord,
    assert_privacy_safe,
)
from supply_chain_analytics.ai.models import TokenUsage


def test_turn_audit_record_creation_and_defaults() -> None:
    now = datetime.now(timezone.utc)
    record = TurnAuditRecord(
        turn_id="turn-123",
        session_id="session-abc",
        timestamp=now,
        llm_call_count=2,
        tool_names=("kpi_value", "carrier_metrics"),
        plan_retry_count=1,
        answer_retry_count=0,
        verifier_reason_codes=("CLAIM_EVIDENCE_MISMATCH",),
        token_usage=TokenUsage(prompt_tokens=150, completion_tokens=50, total_tokens=200),
        duration_ms=420.5,
        status="COMPLETED",
    )
    assert record.turn_id == "turn-123"
    assert record.session_id == "session-abc"
    assert record.llm_call_count == 2
    assert record.tool_names == ("kpi_value", "carrier_metrics")
    assert record.plan_retry_count == 1
    assert record.answer_retry_count == 0
    assert record.verifier_reason_codes == ("CLAIM_EVIDENCE_MISMATCH",)
    assert record.token_usage.total_tokens == 200
    assert record.duration_ms == 420.5
    assert record.status == "COMPLETED"


def test_turn_audit_record_has_no_sensitive_fields() -> None:
    forbidden_field_substrings = (
        "question", "prompt", "raw", "text", "customer", "carrier", "entity", "input", "output", "name"
    )
    record_fields = set(TurnAuditRecord.__dataclass_fields__.keys())
    for f in record_fields:
        for forbidden in forbidden_field_substrings:
            assert forbidden != f.lower(), f"Audit record contains prohibited sensitive field: {f}"


def test_assert_privacy_safe_detects_leaks() -> None:
    record = TurnAuditRecord(
        turn_id="turn-1",
        verifier_reason_codes=("UNKNOWN_TOOL",),
    )
    # Safe check with non-matching strings passes
    assert_privacy_safe(record, ["Acme Corp", "What is OTIF for Acme?", "secret_prompt"])

    # If any forbidden string (e.g. customer name) accidentally appears in turn_id, reason code, etc., it fails
    leaky_record = TurnAuditRecord(
        turn_id="turn-Acme Corp",
    )
    with pytest.raises(AuditPrivacyViolationError):
        assert_privacy_safe(leaky_record, ["Acme Corp"])


def test_in_memory_audit_sink() -> None:
    sink = InMemoryAuditSink()
    rec1 = TurnAuditRecord(turn_id="t1", session_id="s1", llm_call_count=1)
    rec2 = TurnAuditRecord(turn_id="t2", session_id="s2", llm_call_count=3)
    sink.record_turn(rec1)
    sink.record_turn(rec2)

    assert len(sink.get_records()) == 2
    assert len(sink.get_records(session_id="s1")) == 1
    assert sink.get_records(session_id="s1")[0].turn_id == "t1"


def test_jsonl_audit_sink(tmp_path: Path) -> None:
    log_file = tmp_path / "audit.jsonl"
    sink = JsonlAuditSink(log_file)
    record = TurnAuditRecord(
        turn_id="t-100",
        session_id="s-100",
        llm_call_count=4,
        tool_names=("kpi_value",),
        verifier_reason_codes=("NO_DATA",),
        token_usage=TokenUsage(prompt_tokens=100, completion_tokens=30, total_tokens=130),
    )
    sink.record_turn(record)

    assert log_file.exists()
    lines = log_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    data = json.loads(lines[0])
    assert data["turn_id"] == "t-100"
    assert data["session_id"] == "s-100"
    assert data["llm_call_count"] == 4
    assert data["tool_names"] == ["kpi_value"]
    assert data["token_usage"]["total_tokens"] == 130
    assert "question" not in data
    assert "prompt" not in data
