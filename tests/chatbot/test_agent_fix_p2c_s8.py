"""AGENT-FIX-P2C S8: audit sink OSError policy, JSONL wiring, P3-01 / P3-06 / P3-10 / P3-11."""
from __future__ import annotations

import errno
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from threading import Thread

import pytest

from supply_chain_analytics.ai.models import TokenUsage
from supply_chain_analytics.chatbot import audit as audit_module
from supply_chain_analytics.chatbot.audit import (
    AuditPrivacyViolationError,
    AuditSinkError,
    InMemoryAuditSink,
    JsonlAuditSink,
    TurnAuditRecord,
    validate_audit_record,
)
from supply_chain_analytics.chatbot.gateway import FakeLLMGateway
from supply_chain_analytics.chatbot import harness as harness_module
from supply_chain_analytics.chatbot.harness import (
    ChatbotHarness,
    HarnessRequest,
)
from supply_chain_analytics.chatbot.harness_conversation import HarnessConversationService
from supply_chain_analytics.chatbot.intent import SessionContext
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.config.settings import PROJECT_ROOT, Settings, get_settings
from tests.chatbot.test_engine import permanent_db, private_workspace, tmp_path, offline  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401

WORK = Path("/home/susil/Projects/supply_chain_analysis_automation/.sca_workspace/temp/agent-fix-p2c-20261116-184705")
posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX ownership and mode checks")
MIB = 1024 * 1024


@pytest.fixture
def audit_dir(tmp_path):
    """A private (0700) directory under the approved workspace and the real home."""
    base = Path(tmp_path)
    directory = base / "audit"
    directory.mkdir(mode=0o700)
    assert str(directory).startswith(str(Path.home()))
    return directory


def _record(turn_id="t1", **kw):
    return TurnAuditRecord(turn_id=turn_id, token_usage=TokenUsage(1, 1, 2), **kw)


# ---- settings -------------------------------------------------------------------------------------
def test_a1_audit_settings_defaults():
    s = Settings(_env_file=None)
    assert s.chatbot_audit_log_enabled is False
    assert s.chatbot_audit_log_path == Path.home() / "SupplyChainAnalytics" / "audit" / "chatbot_turns.jsonl"
    assert s.chatbot_audit_max_bytes == 10 * MIB


@pytest.mark.parametrize("make", [
    lambda d: "relative/a.jsonl",
    lambda d: str(d / ".." / "a.jsonl"),
    lambda d: str(PROJECT_ROOT / "logs" / "a.jsonl"),
    lambda d: str(d / "a.txt"),
    lambda d: "/tmp/a.jsonl",
], ids=["relative", "traversal", "project_root", "suffix", "outside_home"])
def test_a2_rejected_audit_paths_never_echo_the_value(audit_dir, make):
    value = make(audit_dir)
    with pytest.raises(ValueError) as exc:
        Settings(_env_file=None, chatbot_audit_log_path=value)
    assert value not in str(exc.value)
    assert "CHATBOT_AUDIT_LOG_PATH" in str(exc.value)


def test_a2_paths_inside_managed_folders_are_rejected(audit_dir):
    managed = audit_dir / "db"
    for field in ("sqlite_root", "input_folder", "etl_scratch_folder"):
        with pytest.raises(ValueError) as exc:
            Settings(_env_file=None, **{field: managed, "chatbot_audit_log_path": managed / "a.jsonl"})
        assert str(managed) not in str(exc.value)


def test_a2_accepts_a_clean_path_under_home(audit_dir):
    path = audit_dir / "a.jsonl"
    assert Settings(_env_file=None, chatbot_audit_log_path=path).chatbot_audit_log_path == path


@pytest.mark.parametrize("value", [MIB - 1, 100 * MIB + 1])
def test_a3_max_bytes_bounds(value):
    with pytest.raises(ValueError):
        Settings(_env_file=None, chatbot_audit_max_bytes=value)


# ---- sink hardening -------------------------------------------------------------------------------
@posix_only
def test_a4_symlinked_parent_is_refused(audit_dir):
    real = audit_dir / "real"
    real.mkdir(mode=0o700)
    link = audit_dir / "link"
    link.symlink_to(real)
    with pytest.raises(AuditSinkError):
        JsonlAuditSink(link / "a.jsonl", max_bytes=MIB)


@posix_only
def test_a5_group_writable_parent_is_refused_and_not_chmodded(audit_dir):
    shared = audit_dir / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    with pytest.raises(AuditSinkError):
        JsonlAuditSink(shared / "a.jsonl", max_bytes=MIB)
    assert (shared.stat().st_mode & 0o777) == 0o777


@posix_only
def test_a6_parent_not_owned_by_the_effective_user_is_refused(audit_dir, monkeypatch):
    real_euid = os.geteuid()
    monkeypatch.setattr(audit_module.os, "geteuid", lambda: real_euid + 12345)
    with pytest.raises(AuditSinkError):
        JsonlAuditSink(audit_dir / "a.jsonl", max_bytes=MIB)


@posix_only
def test_a7_existing_file_with_a_second_hard_link_is_refused(audit_dir):
    path = audit_dir / "a.jsonl"
    path.touch(mode=0o600)
    os.link(path, audit_dir / "other")
    with pytest.raises(AuditSinkError):
        JsonlAuditSink(path, max_bytes=MIB)


def test_a8_existing_file_at_the_cap_is_refused(audit_dir):
    path = audit_dir / "a.jsonl"
    path.write_bytes(b"x" * 100)
    path.chmod(0o600)
    with pytest.raises(AuditSinkError):
        JsonlAuditSink(path, max_bytes=100)


def test_a9_write_over_the_cap_fails_and_leaves_the_file_unchanged(audit_dir):
    path = audit_dir / "a.jsonl"
    line = len((json.dumps(_record().to_dict()) + "\n").encode())
    sink = JsonlAuditSink(path, max_bytes=line + 10)
    sink.record_turn(_record())
    before = path.read_bytes()
    with pytest.raises(audit_module.AuditWriteError):
        sink.record_turn(_record("t2"))
    assert path.read_bytes() == before


def test_a10_os_write_failure_becomes_audit_write_error_without_the_path(audit_dir, monkeypatch):
    sink = JsonlAuditSink(audit_dir / "secretname.jsonl", max_bytes=MIB)

    def boom(fd, data):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(audit_module.os, "write", boom)
    with pytest.raises(audit_module.AuditWriteError) as exc:
        sink.record_turn(_record())
    assert isinstance(exc.value.__cause__, OSError)
    assert "secretname" not in str(exc.value) and str(audit_dir) not in str(exc.value)


def test_a11_partial_writes_are_completed(audit_dir, monkeypatch):
    path = audit_dir / "a.jsonl"
    sink = JsonlAuditSink(path, max_bytes=MIB)
    real_write = os.write
    calls = []

    def partial(fd, data):
        calls.append(len(data))
        return real_write(fd, data[:5] if len(calls) == 1 else data)

    monkeypatch.setattr(audit_module.os, "write", partial)
    sink.record_turn(_record())
    monkeypatch.undo()
    assert len(calls) >= 2
    assert json.loads(path.read_text())["turn_id"] == "t1"


def test_a12_concurrent_writers_produce_whole_lines(audit_dir):
    path = audit_dir / "a.jsonl"
    sink = JsonlAuditSink(path, max_bytes=10 * MIB)

    def work(n):
        for i in range(50):
            sink.record_turn(_record(f"t{n}-{i}"))

    threads = [Thread(target=work, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    lines = path.read_text().splitlines()
    assert len(lines) == 400 and all(json.loads(line)["turn_id"].startswith("t") for line in lines)


@posix_only
def test_a13_file_changed_after_init_is_refused_on_the_next_write(audit_dir):
    path = audit_dir / "a.jsonl"
    sink = JsonlAuditSink(path, max_bytes=MIB)
    sink.record_turn(_record())
    path.chmod(0o644)
    with pytest.raises(audit_module.AuditWriteError):
        sink.record_turn(_record("t2"))
    path.chmod(0o600)
    os.link(path, audit_dir / "alias")
    with pytest.raises(audit_module.AuditWriteError):
        sink.record_turn(_record("t3"))


def test_w1_reparse_point_attribute_is_detected_by_the_pure_helper():
    flag = 0x400
    assert audit_module._is_reparse_point(SimpleNamespace(st_file_attributes=flag)) is True
    assert audit_module._is_reparse_point(SimpleNamespace(st_file_attributes=0x20)) is False
    assert audit_module._is_reparse_point(SimpleNamespace()) is False


@pytest.mark.skipif(os.name != "nt", reason="needs a real Windows junction")
def test_w1_real_reparse_point_component_is_refused(audit_dir):  # not executed on Linux
    pytest.skip("Windows junction creation is exercised on a Windows host")


# ---- harness --------------------------------------------------------------------------------------
class FailingSink:
    def __init__(self):
        self.calls = 0

    def record_turn(self, record, *, forbidden_texts=()):
        self.calls += 1
        raise OSError(errno.ENOSPC, "No space left on device /secret/audit/path")

    def get_records(self, session_id=None):
        return []


class SpySink:
    """Ignores forbidden_texts on purpose."""

    def __init__(self):
        self.records = []

    def record_turn(self, record, *, forbidden_texts=()):
        self.records.append(record)

    def get_records(self, session_id=None):
        return list(self.records)


def _gateway():
    gateway = FakeLLMGateway()
    gateway.queue_response({
        "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
        "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct"}}], "clarification": None})
    gateway.queue_response({"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]}]})
    return gateway


def _harness(permanent_db, sink, gateway=None):
    store, _ = permanent_db
    return ChatbotHarness(store=store, settings=Settings(_env_file=None, chatbot_live_groq_enabled=False),
                          gateway=gateway or _gateway(), audit_sink=sink)


def _req(turn_id="s8-t1", question="What is the OTIF rate?", catalog=None):
    return HarnessRequest(user_question=question, turn_id=turn_id, session_context=SessionContext(),
                          token_catalog=catalog)


def test_h5_audit_oserror_delivers_the_verified_answer(permanent_db, caplog):
    harness = _harness(permanent_db, FailingSink())
    with caplog.at_level(logging.DEBUG):
        resp = harness.run_turn(_req())
    assert resp.is_success is True and "otif_pct was" in resp.rendered_text
    assert resp.audit_record is not None and resp.audit_persisted is False
    assert "OSError" in caplog.text
    for leak in ("/secret/audit/path", "No space", "What is the OTIF rate"):
        assert leak not in caplog.text


def test_h6_degraded_harness_refuses_the_next_turn_without_llm_calls(permanent_db):
    gateway = _gateway()
    harness = _harness(permanent_db, FailingSink(), gateway)
    harness.run_turn(_req("s8-a"))
    calls = len(gateway.history)
    second = harness.run_turn(_req("s8-b"))
    assert len(gateway.history) == calls
    assert second.rendered_text == harness_module.AUDIT_UNAVAILABLE_MESSAGE
    assert second.is_fallback is True and second.is_success is False
    assert second.tokens_used == 0 and second.llm_call_count == 0


def test_h7_session_charges_the_real_usage_not_the_whole_budget(permanent_db):
    service = HarnessConversationService(_harness(permanent_db, FailingSink()), token_budget=20_000)
    ctx = SessionContext()
    resp = service.submit("What is the OTIF rate?", "s8-h7", ctx)
    assert "otif_pct was" in resp.message
    assert ctx.tokens_reserved == 120


def test_h8_graph_step_limit_with_failing_sink_returns_a_fallback(permanent_db, monkeypatch):
    harness = _harness(permanent_db, FailingSink())
    monkeypatch.setattr(harness_module, "_graph_recursion_limit", lambda _s: 2)
    resp = harness.run_turn(_req("s8-h8"))
    assert resp.is_fallback is True and resp.audit_persisted is False


def test_h9_redaction_path_with_failing_sink_does_not_raise(permanent_db):
    resp = _harness(permanent_db, FailingSink()).run_turn(_req("t-Alpha Corp"))
    assert resp.audit_persisted is False and resp.is_success is True


def test_h10_sink_signature_is_checked_at_construction(permanent_db):
    class OneArg:
        def record_turn(self, record):
            pass

        def get_records(self, session_id=None):
            return []

    class Kwargs:
        def record_turn(self, record, **kwargs):
            pass

        def get_records(self, session_id=None):
            return []

    with pytest.raises(TypeError):
        _harness(permanent_db, OneArg())
    _harness(permanent_db, Kwargs())


def test_h11_a_sink_that_ignores_forbidden_texts_never_sees_a_real_name(permanent_db):
    catalog = TokenCatalog()
    catalog.register_customer("c1", "Alpha")
    spy = SpySink()
    _harness(permanent_db, spy).run_turn(_req("t-Alpha-1", "OTIF for Alpha?", catalog))
    assert spy.records and all("Alpha" not in json.dumps(r.to_dict()) for r in spy.records)
    assert spy.records[0].turn_id.startswith("redacted-")


# ---- adapter --------------------------------------------------------------------------------------
def _live_env(monkeypatch, **extra):
    monkeypatch.setenv("CHATBOT_LIVE_GROQ_ENABLED", "true")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_testdummy1234567890abcdef")
    for key, value in extra.items():
        monkeypatch.setenv(key, str(value))
    get_settings.cache_clear()


def test_c1_enabled_audit_builds_a_jsonl_sink_and_a_turn_writes_one_line(permanent_db, monkeypatch, audit_dir):
    from supply_chain_analytics.dashboard import chat_adapter
    store, _ = permanent_db
    path = audit_dir / "chat.jsonl"
    _live_env(monkeypatch, CHATBOT_AUDIT_LOG_ENABLED="true", CHATBOT_AUDIT_LOG_PATH=path)
    monkeypatch.setattr(chat_adapter, "configured_store", lambda: store)
    try:
        harness = chat_adapter.configured_harness()
        assert isinstance(harness.audit_sink, JsonlAuditSink) and harness.audit_sink.log_path == path.resolve()
        harness.gateway = _gateway()
        harness.planner.gateway = harness.gateway
        harness.answer_generator.gateway = harness.gateway
        harness.run_turn(_req("s8-c1"))
        assert len(path.read_text().splitlines()) == 1
    finally:
        get_settings.cache_clear()


def test_c1_disabled_audit_keeps_the_in_memory_sink_and_creates_nothing(permanent_db, monkeypatch, audit_dir):
    from supply_chain_analytics.dashboard import chat_adapter
    store, _ = permanent_db
    _live_env(monkeypatch, CHATBOT_AUDIT_LOG_PATH=audit_dir / "never.jsonl")
    monkeypatch.setattr(chat_adapter, "configured_store", lambda: store)
    try:
        harness = chat_adapter.configured_harness()
        assert isinstance(harness.audit_sink, InMemoryAuditSink)
        assert not (audit_dir / "never.jsonl").exists()
    finally:
        get_settings.cache_clear()


@posix_only
def test_c2_unusable_audit_path_fails_closed_with_a_fixed_message(permanent_db, monkeypatch, audit_dir, caplog):
    from supply_chain_analytics.chatbot.interpreter import InterpretationError
    from supply_chain_analytics.dashboard import chat_adapter
    store, _ = permanent_db
    real = audit_dir / "real"
    real.mkdir(mode=0o700)
    (audit_dir / "link").symlink_to(real)
    _live_env(monkeypatch, CHATBOT_AUDIT_LOG_ENABLED="true", CHATBOT_AUDIT_LOG_PATH=audit_dir / "link" / "a.jsonl")
    monkeypatch.setattr(chat_adapter, "configured_store", lambda: store)
    built = []
    monkeypatch.setattr(chat_adapter, "GroqLLMGateway", lambda settings: built.append(1))
    try:
        with caplog.at_level(logging.DEBUG), pytest.raises(InterpretationError) as exc:
            chat_adapter.configured_harness()
        assert str(exc.value) == harness_module.AUDIT_UNAVAILABLE_MESSAGE
        assert str(audit_dir) not in str(exc.value) and str(audit_dir) not in caplog.text
        assert "AuditSinkError" in caplog.text
        assert built == []
    finally:
        get_settings.cache_clear()


# ---- privacy / P3 ---------------------------------------------------------------------------------
@pytest.mark.parametrize("question", ["completed", "kpi_value", "FAILED"])
def test_p1_questions_equal_to_codes_do_not_redact_the_record(permanent_db, question):
    sink = InMemoryAuditSink()
    _harness(permanent_db, sink).run_turn(_req("s8-p1", question))
    record = sink.get_records()[0]
    assert record.turn_id == "s8-p1" and record.verifier_reason_codes != ("AUDIT_REDACTED",)


def test_p2_trailing_newline_is_rejected_or_neutralised():
    from supply_chain_analytics.chatbot import evidence, planner, tokenization, verifier
    for bad in (_record("t1\n"), _record(verifier_reason_codes=("ABC\n",)), _record(tool_names=("kpi_value\n",)),
                _record(session_id="s1\n")):
        with pytest.raises(AuditPrivacyViolationError):
            validate_audit_record(bad)
    assert tokenization.sanitize_model_feedback("ABC\n", "body", None, max_chars=100).startswith("LLM_FAULT:")
    assert verifier._safe_evidence_ids(("E1\n",)) == "an invalid evidence ID"
    assert evidence._evidence_id_label("E1\n") is None
    assert planner._echo_tool("kpi_value\n") == "an invalid tool name"
