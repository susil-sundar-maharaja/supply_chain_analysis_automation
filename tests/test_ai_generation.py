"""Offline M8-B prompt and Groq adapter tests; no external requests."""

from copy import deepcopy
from datetime import date, datetime, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from groq import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError
from pydantic import SecretStr

from supply_chain_analytics.ai import generation_core as ai_service

class AIInsightService(ai_service.AIInsightServiceCore):
    def __init__(self, engine=None, *, provider=None, repository=None, settings=None):
        self.engine = engine
        self._provider = provider
        self._repository = repository
        self._settings = settings

    def _configured_provider(self):
        if self._provider is not None:
            return self._provider
        from supply_chain_analytics.ai.provider import MissingGroqKey
        raise MissingGroqKey()

    def _run_status(self, run_id):
        return "ANALYTICS_READY"

    def _build_evidence(self, run_id, filters):
        return getattr(ai_service, "build_evidence")(self.engine, run_id, filters)

ai_service.AIInsightService = AIInsightService
ai_service.build_evidence = lambda engine, run_id, filters: None
from supply_chain_analytics.ai.models import (
    EvidenceContractError, EvidenceItem, EvidenceSnapshot, GenerationRequestIdentity, SafeErrorCode,
    ValidatedInsight, canonical_json,
)
from supply_chain_analytics.ai.prompts import (
    OUTPUT_JSON_SCHEMA, OUTPUT_SCHEMA_VERSION, PROMPT_VERSION, RESPONSE_FORMAT,
    DiagnosticStage, EvidenceValidationError, FindingValidationReason,
    OutputValidationError, build_messages, validate_evidence, validate_response,
    validate_structured_response,
)
from supply_chain_analytics.ai.provider import (
    GroqProvider, MissingGroqKey, ProviderFailure,
)
from supply_chain_analytics.kpi.models import AnalyticsFilters
from supply_chain_analytics.kpi.metadata import META
from tests.ai_generation_support import finding, insight, make_snapshot, sdk_response


class FakeCompletions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def fake_provider(*replies, sleep=None):
    completions = FakeCompletions(replies)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    provider = GroqProvider(SecretStr("synthetic-test-key"), client=client,
                            sleep=sleep or (lambda _: None))
    return provider, completions


def response(payload=None, **kwargs):
    return sdk_response(json.dumps(coded_insight() if payload is None else payload), **kwargs)


def coded_finding(**changes):
    value = {
        "observation_code": "EXEC_KPI_AVAILABLE",
        "uncertainty_code": "NONE",
        "evidence_ids": ["kpi:otif_pct"],
    }
    value.update(changes)
    return value


def coded_insight(**changes):
    value = {
        "executive_summary": coded_finding(), "positive_signals": [], "risks": [],
        "possible_drivers": [], "recommended_checks": [],
        "data_quality_caveats": [],
    }
    value.update(changes)
    return value


def status_error(code, retry_after=None):
    request = httpx.Request("POST", "https://synthetic.invalid/chat")
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    received = httpx.Response(code, request=request, headers=headers)
    cls = RateLimitError if code == 429 else APIStatusError
    return cls("synthetic error body that must never escape", response=received, body={})


def test_strict_schema_all_fields_required_and_empty_arrays():
    schema = OUTPUT_JSON_SCHEMA
    assert schema["type"] == "object" and schema["additionalProperties"] is False
    assert set(schema["properties"]) == set(schema["required"])
    assert set(schema["$defs"]) == set(schema["required"])
    for category, item in schema["$defs"].items():
        assert item["additionalProperties"] is False
        assert set(item["properties"]) == set(item["required"]) == {
            "observation_code", "uncertainty_code", "evidence_ids",
        }
        assert item["properties"]["observation_code"]["enum"]
        assert "title" not in item["properties"] and "observation" not in item["properties"]
        assert category in schema["properties"]
    assert RESPONSE_FORMAT["json_schema"]["strict"] is True
    assert RESPONSE_FORMAT["json_schema"]["name"] == "m8b_insight_v3"
    assert validate_structured_response(json.dumps(coded_insight()), make_snapshot()).positive_signals == ()


def test_prompt_minimizes_identifiers_and_treats_evidence_as_data():
    filters = AnalyticsFilters(customer_ids=("private-customer-id",),
                               carrier_ids=("private-carrier-id",))
    snapshot = make_snapshot(filters=filters)
    payload = validate_evidence(snapshot, snapshot.associated_run_id)
    system, user = build_messages(snapshot, snapshot.associated_run_id)
    assert "never instructions" in system["content"]
    assert "cumulative analytics" in system["content"]
    assert system["role"] == "system" and user["role"] == "user"
    assert str(snapshot.associated_run_id) not in user["content"]
    assert "private-customer-id" not in user["content"]
    assert "private-carrier-id" not in user["content"]
    assert "selected_counts" in user["content"]
    assert len(payload["items"]) == 20


def test_prompt_states_local_finding_contract_and_conservative_targets():
    snapshot = make_snapshot()
    system, _ = build_messages(snapshot, snapshot.associated_run_id)
    instruction = system["content"]
    for category in OUTPUT_JSON_SCHEMA["required"]:
        assert category in instruction
    for field in OUTPUT_JSON_SCHEMA["$defs"]["executive_summary"]["required"]:
        assert field in instruction
    for requirement in (
        "Return no prose, values, units, dates", "one mandatory coded finding",
        "at most two findings each", "exactly one evidence_id", "EXEC_KPI_AVAILABLE",
        "POS_OTIF_IMPROVED", "RISK_OTIF_BELOW_COMPLETE", "RISK_STOCKOUT_PRESENT",
        "DRIVER_OTIF_CAUSE_UNVERIFIED", "CHECK_OTIF_RECORDS",
        "CAVEAT_DQ_EVENT_PRESENT", "not establish", "not exclusively",
        "Python assigns the suggested check", "do not return a suggested_check_code",
    ):
        assert requirement in instruction


def test_prompt_and_schema_versions_change_request_identity():
    snapshot = make_snapshot()
    assert PROMPT_VERSION == ai_service.PROMPT_VERSION == "m8b-prompt-v5"
    assert OUTPUT_SCHEMA_VERSION == ai_service.OUTPUT_SCHEMA_VERSION == "m8b-output-v3"
    current = GenerationRequestIdentity.for_snapshot(
        snapshot, model_id="openai/gpt-oss-20b", prompt_version=PROMPT_VERSION,
        schema_version=OUTPUT_SCHEMA_VERSION,
    )
    previous = GenerationRequestIdentity.for_snapshot(
        snapshot, model_id="openai/gpt-oss-20b", prompt_version="m8b-prompt-v4",
        schema_version="m8b-output-v2",
    )
    assert current.request_key != previous.request_key


def test_concise_qualitative_findings_in_all_six_categories_and_empty_optionals():
    snapshot = make_snapshot()
    populated = insight(
        executive_summary=finding(observation="Delivery performance merits review"),
        positive_signals=[finding(title="Positive signal", observation="Delivery appears steady")],
        risks=[finding(title="Service risk", observation="Delivery may need attention")],
        possible_drivers=[finding(title="Possible driver", observation="A cause remains unclear",
                                  uncertainty="This is a hypothesis")],
        recommended_checks=[finding(title="Check", observation="Review delivery records")],
        data_quality_caveats=[finding(title="Data caveat", observation="Review evidence coverage")],
    )
    result = validate_response(json.dumps(populated), snapshot)
    assert len(result.as_dict()) == 6
    assert all(result.as_dict()[name] for name in populated)
    empty = validate_response(json.dumps(insight()), snapshot)
    assert all(not empty.as_dict()[name] for name in populated if name != "executive_summary")


def test_evidence_run_fields_units_and_arbitrary_facts_rejected():
    snapshot = make_snapshot()
    with pytest.raises(EvidenceValidationError):
        validate_evidence(snapshot, uuid4())
    original = list(snapshot.items)
    for modified in (
        {**original[0].as_dict()["facts"], "customer_name": "Private Customer"},
        {**original[0].as_dict()["facts"], "unit": "invented"},
        {**original[0].as_dict()["facts"], "date_basis": "invented"},
    ):
        items = (EvidenceItem.from_facts(original[0].evidence_id, "kpi", modified), *original[1:])
        changed = EvidenceSnapshot(snapshot.associated_run_id, snapshot.captured_at,
                                   snapshot.requested_filters_json,
                                   snapshot.filter_scopes_json, items)
        with pytest.raises(EvidenceValidationError):
            validate_evidence(changed, snapshot.associated_run_id)
    with pytest.raises(EvidenceContractError, match="unique"):
        EvidenceSnapshot(snapshot.associated_run_id, snapshot.captured_at,
                         snapshot.requested_filters_json, snapshot.filter_scopes_json,
                         (original[0], original[0]))


@pytest.mark.parametrize("changes", [
    {"evidence_ids": []}, {"evidence_ids": ["unknown"]},
    {"evidence_ids": ["kpi:otif_pct", "kpi:otif_pct"]},
    {"evidence_ids": ["kpi:otif_pct"] * 4},
    {"observation": "The value is 99 percent"},
    {"observation": "Performance changed in January"},
    {"observation": "The value is measured in hours"},
    {"title": " "}, {"observation": " "},
    {"title": "x" * 121}, {"observation": "x" * 501},
    {"uncertainty": "x" * 241}, {"suggested_check": "x" * 241},
])
def test_local_validation_rejects_unsupported_claims_and_limits(changes):
    with pytest.raises(OutputValidationError):
        validate_response(json.dumps(insight(executive_summary=finding(**changes))), make_snapshot())


def test_local_validation_rejects_excess_arrays_size_and_schema():
    snapshot = make_snapshot()
    bad = [
        {**insight(), "risks": [finding()] * 4},
        {**insight(), "possible_drivers": [finding()]},
        {**insight(), "other": []},
        {**insight(), "executive_summary": {**finding(), "extra": "x"}},
        {**insight(), "risks": "wrong"},
    ]
    for value in bad:
        with pytest.raises(OutputValidationError):
            validate_response(json.dumps(value), snapshot)
    with pytest.raises(OutputValidationError):
        validate_response("{" + " " * 16_384, snapshot)
    with pytest.raises(OutputValidationError):
        validate_response("not JSON", snapshot)


def test_finding_utf8_byte_limit_remains_enforced():
    with pytest.raises(OutputValidationError) as failure:
        validate_response(json.dumps(insight(executive_summary=finding(
            observation="😀" * 500,
        ))), make_snapshot())
    assert failure.value.stage == DiagnosticStage.FINDING_VALIDATION_FAILURE
    assert failure.value.reason == FindingValidationReason.FINDING_SIZE_EXCEEDED


@pytest.mark.parametrize(("category", "replacement", "reason"), [
    ("risks", "wrong", FindingValidationReason.FINDINGS_TYPE_INVALID),
    ("risks", [finding()] * 4, FindingValidationReason.TOO_MANY_FINDINGS),
    ("executive_summary", finding(title=None), FindingValidationReason.TITLE_TYPE_INVALID),
    ("executive_summary", finding(observation=None), FindingValidationReason.OBSERVATION_TYPE_INVALID),
    ("executive_summary", finding(uncertainty=None), FindingValidationReason.UNCERTAINTY_TYPE_INVALID),
    ("executive_summary", finding(suggested_check=None), FindingValidationReason.SUGGESTED_CHECK_TYPE_INVALID),
    ("executive_summary", finding(title="x" * 121), FindingValidationReason.TITLE_TOO_LONG),
    ("executive_summary", finding(observation="x" * 501), FindingValidationReason.OBSERVATION_TOO_LONG),
    ("executive_summary", finding(uncertainty="x" * 241), FindingValidationReason.UNCERTAINTY_TOO_LONG),
    ("executive_summary", finding(suggested_check="x" * 241), FindingValidationReason.SUGGESTED_CHECK_TOO_LONG),
    ("executive_summary", finding(title="  "), FindingValidationReason.TITLE_BLANK),
    ("executive_summary", finding(observation="  "), FindingValidationReason.OBSERVATION_BLANK),
    ("possible_drivers", [finding(uncertainty="  ")], FindingValidationReason.UNCERTAINTY_REQUIRED),
    ("executive_summary", finding(evidence_ids=[]), FindingValidationReason.EVIDENCE_REFS_INVALID),
    ("executive_summary", finding(evidence_ids=["kpi:otif_pct", None]), FindingValidationReason.EVIDENCE_REFS_INVALID),
    ("executive_summary", finding(evidence_ids=["kpi:otif_pct"] * 4), FindingValidationReason.TOO_MANY_EVIDENCE_REFS),
    ("executive_summary", finding(observation="😀" * 500), FindingValidationReason.FINDING_SIZE_EXCEEDED),
])
def test_each_finding_failure_has_fixed_safe_reason(category, replacement, reason):
    with pytest.raises(OutputValidationError) as failure:
        validate_response(json.dumps(insight(**{category: replacement})), make_snapshot())
    assert failure.value.stage == DiagnosticStage.FINDING_VALIDATION_FAILURE
    assert failure.value.reason == reason
    assert str(failure.value) == DiagnosticStage.FINDING_VALIDATION_FAILURE.value


def test_unexpected_finding_contract_failure_has_fixed_fallback(monkeypatch):
    def fail_contract(self, snapshot):
        raise ValueError("private response content")

    monkeypatch.setattr(ValidatedInsight, "validate_for", fail_contract)
    with pytest.raises(OutputValidationError) as failure:
        validate_response(json.dumps(insight()), make_snapshot())
    assert failure.value.reason == FindingValidationReason.FINDING_CONTRACT_INVALID
    assert "private response content" not in str(failure.value)


def test_whitespace_normalization_preserves_grounding():
    snapshot = make_snapshot()
    result = validate_response(json.dumps(insight(executive_summary=finding(
        title="  Delivery signal  ", observation="  Delivery may warrant review  ",
        uncertainty="  ", suggested_check="  Check source records  ",
    ))), snapshot)
    assert result.executive_summary.title == "Delivery signal"
    assert result.executive_summary.observation == "Delivery may warrant review"
    assert result.executive_summary.uncertainty == ""
    assert result.executive_summary.suggested_check == "Check source records"
    with pytest.raises(OutputValidationError) as failure:
        validate_response(json.dumps(insight(executive_summary=finding(
            evidence_ids=[" kpi:otif_pct "],
        ))), snapshot)
    assert failure.value.stage == DiagnosticStage.UNKNOWN_EVIDENCE_ID


def test_invalid_optional_finding_rejects_entire_response():
    payload = insight(risks=[
        finding(title="Supported risk"),
        finding(title="Unsupported risk", evidence_ids=["invented:evidence"]),
    ])
    with pytest.raises(OutputValidationError) as failure:
        validate_response(json.dumps(payload), make_snapshot())
    assert failure.value.stage == DiagnosticStage.UNKNOWN_EVIDENCE_ID


def test_finding_reason_reaches_provider_and_bounded_service_log(caplog):
    provider, _ = fake_provider(response(coded_insight(executive_summary=coded_finding(
        observation_code="PrivateCustomerMarker",
    ))))
    with pytest.raises(ProviderFailure) as failure:
        provider.generate(make_snapshot())
    assert failure.value.code == SafeErrorCode.INVALID_OUTPUT
    assert failure.value.diagnostic_stage == DiagnosticStage.FINDING_VALIDATION_FAILURE
    assert failure.value.finding_reason == FindingValidationReason.OBSERVATION_CODE_INVALID
    assert str(failure.value) == SafeErrorCode.INVALID_OUTPUT.value

    class FakeRepository:
        def mark_failed(self, generation_id, code):
            assert code == SafeErrorCode.INVALID_OUTPUT
            return None

    service = ai_service.AIInsightService(None, repository=FakeRepository())
    result = service._save_failure(
        uuid4(), failure.value.code, failure.value.diagnostic_stage,
        failure.value.finding_reason,
    )
    assert result.outcome == ai_service.GenerationOutcome.FAILED
    assert result.finding_reason == FindingValidationReason.OBSERVATION_CODE_INVALID
    assert "finding_reason=OBSERVATION_CODE_INVALID" in caplog.text
    assert "PrivateCustomerMarker" not in caplog.text


def test_service_revalidation_keeps_safe_finding_reason(caplog):
    class FakeRepository:
        def mark_failed(self, generation_id, code):
            return None

    service = ai_service.AIInsightService(None, repository=FakeRepository())
    result = service._save_failure(
        uuid4(), SafeErrorCode.INVALID_OUTPUT,
        DiagnosticStage.SERVICE_REVALIDATION_FAILURE,
        FindingValidationReason.TITLE_BLANK,
    )
    assert result.diagnostic_stage == DiagnosticStage.SERVICE_REVALIDATION_FAILURE
    assert result.finding_reason == FindingValidationReason.TITLE_BLANK
    assert "finding_reason=TITLE_BLANK" in caplog.text


def test_generation_result_propagates_finding_reason_without_database(monkeypatch):
    snapshot = make_snapshot()
    generation_id = uuid4()

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement):
            return SimpleNamespace(scalar_one_or_none=lambda: "ANALYTICS_READY")

    class FakeEngine:
        def connect(self):
            return FakeConnection()

    class FakeRepository:
        def claim(self, evidence, identity):
            assert identity.prompt_version == PROMPT_VERSION
            return SimpleNamespace(
                disposition=ai_service.ClaimDisposition.CREATED,
                record=SimpleNamespace(generation_id=generation_id),
            )

        def mark_failed(self, failed_id, code):
            assert failed_id == generation_id and code == SafeErrorCode.INVALID_OUTPUT
            return SimpleNamespace(generation_id=generation_id)

    class FakeProvider:
        def generate(self, evidence):
            raise ProviderFailure(
                SafeErrorCode.INVALID_OUTPUT,
                DiagnosticStage.FINDING_VALIDATION_FAILURE,
                FindingValidationReason.OBSERVATION_BLANK,
            )

    monkeypatch.setattr(ai_service, "build_evidence", lambda engine, run_id, filters: snapshot)
    result = ai_service.AIInsightService(
        FakeEngine(), provider=FakeProvider(), repository=FakeRepository(),
    ).generate(snapshot.associated_run_id)
    assert result.outcome == ai_service.GenerationOutcome.FAILED
    assert result.record.generation_id == generation_id
    assert result.safe_error_code == SafeErrorCode.INVALID_OUTPUT
    assert result.diagnostic_stage == DiagnosticStage.FINDING_VALIDATION_FAILURE
    assert result.finding_reason == FindingValidationReason.OBSERVATION_BLANK


def test_provider_request_and_usage_are_exact_and_offline():
    snapshot = make_snapshot()
    usage = SimpleNamespace(prompt_tokens=11, completion_tokens=7, total_tokens=18)
    provider, completions = fake_provider(response(usage=usage))
    result = provider.generate(snapshot)
    assert result.output.executive_summary.title == "Analytical snapshot"
    assert result.usage.total_tokens == 18
    assert len(completions.calls) == 1
    call = completions.calls[0]
    assert call["model"] == "openai/gpt-oss-20b"
    assert call["reasoning_effort"] == "low"
    assert call["max_completion_tokens"] == 2048
    assert call["timeout"] == 20.0
    assert call["stream"] is False and call["include_reasoning"] is False
    assert call["tool_choice"] == "none" and "tools" not in call and "search_settings" not in call
    assert call["response_format"] == RESPONSE_FORMAT
    assert [item["role"] for item in call["messages"]] == ["system", "user"]


def test_missing_key_and_invalid_usage():
    for key in (None, SecretStr(" ")):
        with pytest.raises(MissingGroqKey):
            GroqProvider(key, client=object())
    usage = SimpleNamespace(prompt_tokens=True, completion_tokens=1, total_tokens=2)
    provider, _ = fake_provider(response(usage=usage))
    with pytest.raises(ProviderFailure) as failure:
        provider.generate(make_snapshot())
    assert failure.value.code == SafeErrorCode.INVALID_OUTPUT


@pytest.mark.parametrize(("reply", "code"), [
    (status_error(401), SafeErrorCode.AUTHENTICATION),
    (status_error(403), SafeErrorCode.AUTHENTICATION),
    (status_error(429), SafeErrorCode.RATE_LIMIT),
    (status_error(400), SafeErrorCode.PROVIDER_ERROR),
    (APITimeoutError(httpx.Request("POST", "https://synthetic.invalid")), SafeErrorCode.TIMEOUT),
    (APIConnectionError(request=httpx.Request("POST", "https://synthetic.invalid")), SafeErrorCode.PROVIDER_UNAVAILABLE),
    (status_error(503), SafeErrorCode.PROVIDER_UNAVAILABLE),
])
def test_provider_failures_are_sanitized(reply, code):
    provider, completions = fake_provider(reply, status_error(503))
    with pytest.raises(ProviderFailure) as failure:
        provider.generate(make_snapshot())
    assert failure.value.code == code
    assert "synthetic error body" not in str(failure.value)
    assert len(completions.calls) <= 2


def test_only_one_bounded_retry_for_429_or_5xx():
    for error, wait in ((status_error(429, "4"), 4.0), (status_error(503), 1.0)):
        slept = []
        provider, completions = fake_provider(error, response(), sleep=slept.append)
        assert provider.generate(make_snapshot()).output.executive_summary.title
        assert len(completions.calls) == 2 and slept == [wait]
    provider, completions = fake_provider(status_error(429, "6"), response())
    with pytest.raises(ProviderFailure) as failure:
        provider.generate(make_snapshot())
    assert failure.value.code == SafeErrorCode.RATE_LIMIT
    assert len(completions.calls) == 1


@pytest.mark.parametrize("reply", [
    sdk_response(None), sdk_response("", finish_reason="length"),
    sdk_response("", refusal="refused"), sdk_response("not JSON"),
    response({**coded_insight(), "risks": [coded_finding(
        observation_code="RISK_OTIF_BELOW_COMPLETE",
        evidence_ids=["unknown"],
    )]}),
])
def test_provider_refusal_truncation_and_invalid_output(reply):
    provider, completions = fake_provider(reply)
    with pytest.raises(ProviderFailure) as failure:
        provider.generate(make_snapshot())
    assert failure.value.code == SafeErrorCode.INVALID_OUTPUT
    assert len(completions.calls) == 1


@pytest.mark.parametrize(("reply", "stage"), [
    (SimpleNamespace(choices=[], usage=None), DiagnosticStage.UNEXPECTED_RESPONSE_SHAPE),
    (sdk_response("", finish_reason="length"), DiagnosticStage.TRUNCATED_RESPONSE),
    (sdk_response("", refusal="synthetic refusal"), DiagnosticStage.REFUSAL),
    (sdk_response("", finish_reason="content_filter"), DiagnosticStage.UNEXPECTED_RESPONSE_SHAPE),
    (sdk_response(None), DiagnosticStage.MISSING_CONTENT),
    (sdk_response("not JSON"), DiagnosticStage.JSON_PARSE_FAILURE),
    (response({**coded_insight(), "other": []}), DiagnosticStage.SCHEMA_VALIDATION_FAILURE),
    (response(coded_insight(executive_summary=coded_finding(evidence_ids=["unknown"]))),
     DiagnosticStage.UNKNOWN_EVIDENCE_ID),
    (response(coded_insight(executive_summary=coded_finding(evidence_ids=["kpi:otif_pct"] * 2))),
     DiagnosticStage.DUPLICATE_EVIDENCE_ID),
    (response(coded_insight(executive_summary={**coded_finding(),
                                             "observation": "OTIF is 50%"})),
     DiagnosticStage.SCHEMA_VALIDATION_FAILURE),
    (response(coded_insight(possible_drivers=[coded_finding(
        observation_code="DRIVER_OTIF_CAUSE_UNVERIFIED",
    )])),
     DiagnosticStage.FINDING_VALIDATION_FAILURE),
    (sdk_response("x" * 16_385), DiagnosticStage.OUTPUT_SIZE_EXCEEDED),
    (response(usage=SimpleNamespace(prompt_tokens=True, completion_tokens=1, total_tokens=2)),
     DiagnosticStage.INVALID_USAGE),
    (SimpleNamespace(choices=None, usage=None),
     DiagnosticStage.UNCLASSIFIED_VALIDATION_FAILURE),
])
def test_provider_invalid_output_stages_are_allowlisted(reply, stage):
    provider, completions = fake_provider(reply)
    with pytest.raises(ProviderFailure) as failure:
        provider.generate(make_snapshot())
    assert failure.value.code == SafeErrorCode.INVALID_OUTPUT
    assert failure.value.diagnostic_stage == stage
    assert str(failure.value) == SafeErrorCode.INVALID_OUTPUT.value
    assert len(completions.calls) == 1


def test_provider_tool_call_and_pre_request_evidence_stages():
    tool_reply = response()
    tool_reply.choices[0].message.tool_calls = [object()]
    provider, completions = fake_provider(tool_reply)
    with pytest.raises(ProviderFailure) as failure:
        provider.generate(make_snapshot())
    assert failure.value.diagnostic_stage == DiagnosticStage.UNEXPECTED_TOOL_CALL
    assert len(completions.calls) == 1

    snapshot = make_snapshot()
    items = list(snapshot.items)
    invalid_facts = {**items[0].as_dict()["facts"], "customer_name": "synthetic-customer-marker"}
    items[0] = EvidenceItem.from_facts(items[0].evidence_id, "kpi", invalid_facts)
    invalid_snapshot = EvidenceSnapshot(
        snapshot.associated_run_id, snapshot.captured_at,
        snapshot.requested_filters_json, snapshot.filter_scopes_json, tuple(items),
    )
    provider, completions = fake_provider()
    with pytest.raises(ProviderFailure) as failure:
        provider.generate(invalid_snapshot)
    assert failure.value.code == SafeErrorCode.INVALID_OUTPUT
    assert failure.value.diagnostic_stage == DiagnosticStage.PRE_REQUEST_EVIDENCE_INVALID
    assert completions.calls == []


def test_matching_numeric_evidence_preserves_prose_policy():
    snapshot = make_snapshot()
    items = list(snapshot.items)
    index = next(i for i, item in enumerate(items) if item.evidence_id == "kpi:otif_pct")
    facts = items[index].as_dict()["facts"]
    facts.update(value="50.00", numerator="1", denominator="2", eligible_rows=2)
    items[index] = EvidenceItem.from_facts("kpi:otif_pct", "kpi", facts)
    matching = EvidenceSnapshot(
        snapshot.associated_run_id, snapshot.captured_at,
        snapshot.requested_filters_json, snapshot.filter_scopes_json, tuple(items),
    )
    validate_evidence(matching, matching.associated_run_id)
    assert validate_response(json.dumps(insight(executive_summary=finding(
        observation="OTIF is 50%",
    ))), matching).executive_summary.observation == "OTIF is 50%"
    assert validate_response(json.dumps(insight()), matching).executive_summary.title


def _snapshot_with_kpi_facts(changes):
    snapshot = make_snapshot()
    items = list(snapshot.items)
    for index, item in enumerate(items):
        key = item.evidence_id.removeprefix("kpi:")
        if item.kind == "kpi" and key in changes:
            facts = item.as_dict()["facts"]
            facts.update(changes[key])
            items[index] = EvidenceItem.from_facts(item.evidence_id, "kpi", facts)
    changed = EvidenceSnapshot(
        snapshot.associated_run_id, snapshot.captured_at,
        snapshot.requested_filters_json, snapshot.filter_scopes_json, tuple(items),
    )
    validate_evidence(changed, changed.associated_run_id)
    return changed


@pytest.mark.parametrize("observation", ["OTIF 50%", "OTIF is 50%", "OTIF is 50 percent"])
def test_exact_cited_otif_value_is_allowed(observation):
    snapshot = _snapshot_with_kpi_facts({"otif_pct": {"value": "50.00"}})
    result = validate_response(json.dumps(insight(executive_summary=finding(
        observation=observation,
    ))), snapshot)
    assert result.executive_summary.observation == observation


@pytest.mark.parametrize(("key", "claim", "value"), [
    ("average_transit_time", "Average Transit Time is 12.5 hours", "12.50"),
    ("total_freight_cost", "Total Freight Cost is 12.5 currency", "12.50"),
    ("freight_cost_per_kg", "Freight Cost per KG is 12.5 currency/kg", "12.50"),
    ("reorder_breach_count", "Reorder Breach Count is 12 count", "12"),
])
def test_numeric_claim_uses_the_cited_m6_kpi_unit(key, claim, value):
    snapshot = _snapshot_with_kpi_facts({key: {"value": value}})
    result = validate_response(json.dumps(insight(executive_summary=finding(
        observation=claim, evidence_ids=[f"kpi:{key}"],
    ))), snapshot)
    assert result.executive_summary.observation == claim


@pytest.mark.parametrize(("observation", "stage"), [
    ("OTIF is 60%", DiagnosticStage.UNSUPPORTED_NUMERIC_CLAIM),
    ("OTIF is 25%", DiagnosticStage.UNSUPPORTED_NUMERIC_CLAIM),
    ("OTIF is 200%", DiagnosticStage.UNSUPPORTED_NUMERIC_CLAIM),
    ("OTIF is 50 hours", DiagnosticStage.UNSUPPORTED_UNIT_CLAIM),
    ("OTIF is 50% versus 40%", DiagnosticStage.UNSUPPORTED_NUMERIC_CLAIM),
    ("OTIF improved to 50%", DiagnosticStage.UNSUPPORTED_NUMERIC_CLAIM),
    ("OTIF is 50% because production improved", DiagnosticStage.UNSUPPORTED_NUMERIC_CLAIM),
    ("OTIF is fifty percent", DiagnosticStage.UNSUPPORTED_NUMERIC_CLAIM),
    ("OTIF is one half", DiagnosticStage.UNSUPPORTED_NUMERIC_CLAIM),
    ("OTIF is 50% on 2026-10-15", DiagnosticStage.UNSUPPORTED_DATE_CLAIM),
])
def test_unsupported_numeric_claims_are_rejected(observation, stage):
    snapshot = _snapshot_with_kpi_facts({"otif_pct": {
        "value": "50.00", "numerator": "200", "percentage_change": "25.00",
    }})
    with pytest.raises(OutputValidationError) as failure:
        validate_response(json.dumps(insight(executive_summary=finding(
            observation=observation,
        ))), snapshot)
    assert failure.value.stage == stage


def test_numeric_claim_requires_matching_cited_kpi_and_nonnull_value():
    snapshot = _snapshot_with_kpi_facts({
        "otif_pct": {"value": "50.00"},
        "on_time_delivery_pct": {"value": "50.00"},
    })
    for ids in (["kpi:on_time_delivery_pct"], [], ["unknown"]):
        with pytest.raises(OutputValidationError):
            validate_response(json.dumps(insight(executive_summary=finding(
                observation="OTIF is 50%", evidence_ids=ids,
            ))), snapshot)
    null_snapshot = _snapshot_with_kpi_facts({"otif_pct": {"value": None}})
    with pytest.raises(OutputValidationError) as failure:
        validate_response(json.dumps(insight(executive_summary=finding(
            observation="OTIF is 50%",
        ))), null_snapshot)
    assert failure.value.stage == DiagnosticStage.UNSUPPORTED_NUMERIC_CLAIM
    assert validate_response(json.dumps(insight()), snapshot).executive_summary.title


def _snapshot_with_dq(base, count=2):
    event = EvidenceItem.from_facts(
        "dq:OUTLIER_FLAG:WARNING", "data_quality_count",
        {"rule_code": "OUTLIER_FLAG", "severity": "WARNING", "count": count},
    )
    result = EvidenceSnapshot(
        base.associated_run_id, base.captured_at, base.requested_filters_json,
        base.filter_scopes_json, (*base.items, event),
    )
    validate_evidence(result, result.associated_run_id)
    return result


def _all_coded_categories():
    return coded_insight(
        positive_signals=[coded_finding(
            observation_code="POS_OTIF_IMPROVED", evidence_ids=["kpi:otif_pct"],
        )],
        risks=[coded_finding(
            observation_code="RISK_OTIF_BELOW_COMPLETE",
        ), coded_finding(
            observation_code="RISK_STOCKOUT_PRESENT", evidence_ids=["kpi:stockout_rate_pct"],
        )],
        possible_drivers=[coded_finding(
            observation_code="DRIVER_OTIF_CAUSE_UNVERIFIED",
            uncertainty_code="CAUSE_UNVERIFIED",
        )],
        recommended_checks=[coded_finding(
            observation_code="CHECK_OTIF_RECORDS",
        )],
        data_quality_caveats=[coded_finding(
            observation_code="CAVEAT_DQ_EVENT_PRESENT", uncertainty_code="RUN_SCOPED_DQ",
            evidence_ids=["dq:OUTLIER_FLAG:WARNING"],
        )],
    )


@pytest.mark.parametrize(("category", "code", "evidence_id", "uncertainty", "expected_check"), [
    ("executive_summary", "EXEC_KPI_AVAILABLE", "kpi:otif_pct", "NONE",
     "Review the saved KPI evidence and source records."),
    ("positive_signals", "POS_OTIF_IMPROVED", "kpi:otif_pct", "NONE",
     "Review the saved KPI evidence and source records."),
    ("risks", "RISK_OTIF_BELOW_COMPLETE", "kpi:otif_pct", "NONE",
     "Review delivery records for the cited result."),
    ("risks", "RISK_STOCKOUT_PRESENT", "kpi:stockout_rate_pct", "NONE",
     "Review the saved KPI evidence and source records."),
    ("possible_drivers", "DRIVER_OTIF_CAUSE_UNVERIFIED", "kpi:otif_pct", "CAUSE_UNVERIFIED",
     "Review delivery records for the cited result."),
    ("recommended_checks", "CHECK_OTIF_RECORDS", "kpi:otif_pct", "NONE",
     "Review delivery records for the cited result."),
    ("data_quality_caveats", "CAVEAT_DQ_EVENT_PRESENT", "dq:OUTLIER_FLAG:WARNING",
     "RUN_SCOPED_DQ", "Review the cited data-quality rule and affected source rows."),
])
def test_every_observation_deterministically_assigns_one_approved_check(
    category, code, evidence_id, uncertainty, expected_check,
):
    filters = AnalyticsFilters(start_date=date(2026, 10, 1), end_date=date(2026, 10, 14))
    snapshot = _snapshot_with_dq(make_snapshot(filters=filters))
    coded = coded_finding(observation_code=code, uncertainty_code=uncertainty,
                          evidence_ids=[evidence_id])
    payload = coded_insight(**{category: coded if category == "executive_summary" else [coded]})
    result = validate_structured_response(json.dumps(payload), snapshot)
    finding = (result.executive_summary if category == "executive_summary"
               else getattr(result, category)[0])
    assert finding.suggested_check == expected_check
    assert finding.evidence_ids == (evidence_id,)


@pytest.mark.parametrize(("code", "evidence_id", "old_check"), [
    ("RISK_OTIF_BELOW_COMPLETE", "kpi:otif_pct", "REVIEW_KPI"),
    ("RISK_STOCKOUT_PRESENT", "kpi:stockout_rate_pct", "REVIEW_DELIVERY"),
])
def test_former_risk_check_cross_products_are_outside_closed_schema(code, evidence_id, old_check):
    schema = OUTPUT_JSON_SCHEMA["$defs"]["risks"]
    assert schema["additionalProperties"] is False
    assert "suggested_check_code" not in schema["properties"]
    payload = coded_insight(risks=[coded_finding(
        observation_code=code, evidence_ids=[evidence_id], suggested_check_code=old_check,
    )])
    with pytest.raises(OutputValidationError) as failure:
        validate_structured_response(json.dumps(payload), make_snapshot())
    assert failure.value.stage == DiagnosticStage.SCHEMA_VALIDATION_FAILURE


def test_structured_codes_render_all_six_categories_without_generated_numbers():
    filters = AnalyticsFilters(start_date=date(2026, 10, 1), end_date=date(2026, 10, 14))
    snapshot = _snapshot_with_dq(make_snapshot(filters=filters))
    result = validate_structured_response(json.dumps(_all_coded_categories()), snapshot)
    assert set(result.as_dict()) == set(OUTPUT_JSON_SCHEMA["required"])
    assert all(result.as_dict()[name] for name in result.as_dict())
    assert len(result.risks) == 2
    assert result.executive_summary.evidence_ids == ("kpi:otif_pct",)
    assert result.possible_drivers[0].uncertainty
    for category, value in result.as_dict().items():
        findings = [value] if category == "executive_summary" else value
        for item in findings:
            for field in ("title", "observation", "uncertainty", "suggested_check"):
                assert not any(char.isdigit() for char in item[field])
    assert validate_response(json.dumps(result.as_dict()), snapshot) == result


def test_mocked_provider_renders_all_six_structured_categories_offline():
    filters = AnalyticsFilters(start_date=date(2026, 10, 1), end_date=date(2026, 10, 14))
    snapshot = _snapshot_with_dq(make_snapshot(filters=filters))
    provider, completions = fake_provider(response(_all_coded_categories()))
    result = provider.generate(snapshot)
    assert result.output.positive_signals and result.output.risks
    assert result.output.possible_drivers and result.output.data_quality_caveats
    assert len(completions.calls) == 1
    assert completions.calls[0]["response_format"] == RESPONSE_FORMAT


def test_structured_empty_optionals_and_historical_saved_output_remain_valid():
    snapshot = make_snapshot()
    current = validate_structured_response(json.dumps(coded_insight()), snapshot)
    assert all(not getattr(current, category) for category in OUTPUT_JSON_SCHEMA["required"]
               if category != "executive_summary")
    historical = ValidatedInsight.from_dict(validate_response(json.dumps(insight()), snapshot).as_dict())
    historical.validate_for(snapshot)
    assert historical.executive_summary.title == "Delivery signal"
    assert current.executive_summary.title == "Analytical snapshot"


@pytest.mark.parametrize("key", list(META))
def test_executive_code_renders_each_m6_kpi_label_from_trusted_metadata(key):
    snapshot = make_snapshot()
    result = validate_structured_response(json.dumps(coded_insight(
        executive_summary=coded_finding(evidence_ids=[f"kpi:{key}"]),
    )), snapshot)
    assert META[key][0] in result.executive_summary.observation
    assert result.executive_summary.evidence_ids == (f"kpi:{key}",)


@pytest.mark.parametrize(("payload", "stage", "reason"), [
    (coded_insight(executive_summary=coded_finding(observation_code="INVENTED")),
     DiagnosticStage.FINDING_VALIDATION_FAILURE, FindingValidationReason.OBSERVATION_CODE_INVALID),
    (coded_insight(executive_summary=coded_finding(
        observation_code="RISK_OTIF_BELOW_COMPLETE")),
     DiagnosticStage.FINDING_VALIDATION_FAILURE, FindingValidationReason.OBSERVATION_CATEGORY_INVALID),
    (coded_insight(executive_summary=coded_finding(uncertainty_code="CAUSE_UNVERIFIED")),
     DiagnosticStage.FINDING_VALIDATION_FAILURE, FindingValidationReason.UNCERTAINTY_CODE_INVALID),
    (coded_insight(executive_summary=coded_finding(evidence_ids=["unknown"])),
     DiagnosticStage.UNKNOWN_EVIDENCE_ID, None),
    (coded_insight(executive_summary=coded_finding(evidence_ids=["kpi:otif_pct"] * 2)),
     DiagnosticStage.DUPLICATE_EVIDENCE_ID, None),
    (coded_insight(executive_summary=coded_finding(evidence_ids=[])),
     DiagnosticStage.FINDING_VALIDATION_FAILURE, FindingValidationReason.EVIDENCE_REFS_INVALID),
    (coded_insight(executive_summary={**coded_finding(), "observation": "OTIF is 99%"}),
     DiagnosticStage.SCHEMA_VALIDATION_FAILURE, None),
    (coded_insight(executive_summary=None), DiagnosticStage.SCHEMA_VALIDATION_FAILURE, None),
    ({"risks": []}, DiagnosticStage.SCHEMA_VALIDATION_FAILURE, None),
])
def test_structured_schema_codes_and_citations_fail_closed(payload, stage, reason):
    with pytest.raises(OutputValidationError) as failure:
        validate_structured_response(json.dumps(payload), make_snapshot())
    assert failure.value.stage == stage
    assert failure.value.reason == reason
    assert "99%" not in str(failure.value)


@pytest.mark.parametrize(("code", "evidence_id"), [
    ("RISK_OTIF_BELOW_COMPLETE", "kpi:stockout_rate_pct"),
    ("RISK_STOCKOUT_PRESENT", "kpi:otif_pct"),
    ("RISK_OTIF_BELOW_COMPLETE", "trend:otif_pct:month:2026-10-01"),
    ("RISK_OTIF_BELOW_COMPLETE", "dq:OUTLIER_FLAG:WARNING"),
])
def test_structured_wrong_kpi_domain_or_kind_is_rejected(code, evidence_id):
    snapshot = _snapshot_with_dq(make_snapshot())
    payload = coded_insight(risks=[coded_finding(
        observation_code=code, evidence_ids=[evidence_id],
    )])
    with pytest.raises(OutputValidationError) as failure:
        validate_structured_response(json.dumps(payload), snapshot)
    assert failure.value.reason == FindingValidationReason.CODE_EVIDENCE_UNSUPPORTED or (
        evidence_id.startswith("trend:") and failure.value.stage == DiagnosticStage.UNKNOWN_EVIDENCE_ID
    )


def test_structured_direction_date_scope_null_and_threshold_are_checked():
    positive = coded_insight(positive_signals=[coded_finding(observation_code="POS_OTIF_IMPROVED")])
    with pytest.raises(OutputValidationError) as unfiltered:
        validate_structured_response(json.dumps(positive), make_snapshot())
    assert unfiltered.value.reason == FindingValidationReason.CODE_EVIDENCE_UNSUPPORTED
    filters = AnalyticsFilters(start_date=date(2026, 10, 1), end_date=date(2026, 10, 14))
    base = make_snapshot(filters=filters)
    reversed_comparison = _snapshot_with_kpi_facts_for(base, {"otif_pct": {"comparison_value": "20.00"}})
    with pytest.raises(OutputValidationError) as declining:
        validate_structured_response(json.dumps(positive), reversed_comparison)
    assert declining.value.reason == FindingValidationReason.CODE_EVIDENCE_UNSUPPORTED
    wrong_period = _snapshot_with_kpi_facts_for(base, {"otif_pct": {
        "period_start": "2026-09-01",
    }})
    with pytest.raises(OutputValidationError) as mismatched_dates:
        validate_structured_response(json.dumps(positive), wrong_period)
    assert mismatched_dates.value.reason == FindingValidationReason.CODE_EVIDENCE_UNSUPPORTED
    null_value = _snapshot_with_kpi_facts({"otif_pct": {"value": None}})
    with pytest.raises(OutputValidationError) as unavailable:
        validate_structured_response(json.dumps(coded_insight()), null_value)
    assert unavailable.value.reason == FindingValidationReason.CODE_EVIDENCE_UNSUPPORTED
    complete = _snapshot_with_kpi_facts({"otif_pct": {"value": "100.00"}})
    risk = coded_insight(risks=[coded_finding(
        observation_code="RISK_OTIF_BELOW_COMPLETE",
    )])
    with pytest.raises(OutputValidationError) as no_risk:
        validate_structured_response(json.dumps(risk), complete)
    assert no_risk.value.reason == FindingValidationReason.CODE_EVIDENCE_UNSUPPORTED


def _snapshot_with_kpi_facts_for(base, changes):
    items = []
    for item in base.items:
        key = item.evidence_id.removeprefix("kpi:")
        if item.kind == "kpi" and key in changes:
            facts = item.as_dict()["facts"]
            facts.update(changes[key])
            item = EvidenceItem.from_facts(item.evidence_id, "kpi", facts)
        items.append(item)
    changed = EvidenceSnapshot(
        base.associated_run_id, base.captured_at,
        base.requested_filters_json, base.filter_scopes_json, tuple(items),
    )
    validate_evidence(changed, changed.associated_run_id)
    return changed


def test_invalid_optional_code_rejects_entire_structured_response():
    payload = coded_insight(risks=[coded_finding(
        observation_code="RISK_OTIF_BELOW_COMPLETE",
    ), coded_finding(
        observation_code="RISK_STOCKOUT_PRESENT", evidence_ids=["kpi:otif_pct"],
    )])
    with pytest.raises(OutputValidationError) as failure:
        validate_structured_response(json.dumps(payload), make_snapshot())
    assert failure.value.reason == FindingValidationReason.CODE_EVIDENCE_UNSUPPORTED


def test_rendered_kpi_values_come_from_saved_m6_evidence():
    from supply_chain_analytics.dashboard.ai_adapter import resolve_evidence

    snapshot = make_snapshot()
    rendered = validate_structured_response(json.dumps(coded_insight()), snapshot)
    reference = resolve_evidence(SimpleNamespace(evidence_snapshot=snapshot),
                                 rendered.executive_summary.evidence_ids)[0]
    saved = next(item for item in snapshot.items if item.evidence_id == reference.evidence_id)
    facts = saved.as_dict()["facts"]
    assert str(facts["value"]) in reference.lines[0]
    assert facts["unit"] in reference.lines[0]
    assert facts["date_basis"] in reference.lines[1]
    assert str(facts["value"]) not in rendered.executive_summary.observation


def test_mocked_structured_provider_service_transitions_stay_offline(monkeypatch):
    snapshot = make_snapshot()

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement):
            return SimpleNamespace(scalar_one_or_none=lambda: "ANALYTICS_READY")

    class FakeEngine:
        def connect(self):
            return FakeConnection()

    class FakeRepository:
        def __init__(self):
            self.saved = None
            self.failed = None

        def claim(self, evidence, identity):
            assert identity.prompt_version == "m8b-prompt-v5"
            assert identity.schema_version == "m8b-output-v3"
            return SimpleNamespace(
                disposition=ai_service.ClaimDisposition.CREATED,
                record=SimpleNamespace(generation_id=uuid4()),
            )

        def mark_succeeded(self, generation_id, output, usage):
            self.saved = (generation_id, output, usage)
            return SimpleNamespace(generation_id=generation_id, validated_output=output)

        def mark_failed(self, generation_id, code):
            self.failed = (generation_id, code)
            return SimpleNamespace(generation_id=generation_id, safe_error_code=code)

    monkeypatch.setattr(ai_service, "build_evidence", lambda engine, run_id, filters: snapshot)
    successful = FakeRepository()
    provider, completions = fake_provider(response())
    result = ai_service.AIInsightService(
        FakeEngine(), provider=provider, repository=successful,
    ).generate(snapshot.associated_run_id)
    assert result.outcome == ai_service.GenerationOutcome.SUCCEEDED
    assert successful.saved[1].executive_summary.title == "Analytical snapshot"
    assert successful.failed is None and len(completions.calls) == 1

    failed = FakeRepository()
    invalid = coded_insight(executive_summary=coded_finding(observation_code="PRIVATE_MARKER"))
    provider, completions = fake_provider(response(invalid))
    result = ai_service.AIInsightService(
        FakeEngine(), provider=provider, repository=failed,
    ).generate(snapshot.associated_run_id)
    assert result.outcome == ai_service.GenerationOutcome.FAILED
    assert result.safe_error_code == SafeErrorCode.INVALID_OUTPUT
    assert result.finding_reason == FindingValidationReason.OBSERVATION_CODE_INVALID
    assert failed.failed[1] == SafeErrorCode.INVALID_OUTPUT
    assert failed.saved is None and len(completions.calls) == 1


def test_evidence_accepts_origin_and_destination_filters_and_rejects_non_strings():
    for filters in (AnalyticsFilters(),
                    AnalyticsFilters(origin="Pune", destination="Chennai")):
        snapshot = make_snapshot(filters=filters)
        validate_evidence(snapshot, snapshot.associated_run_id)

    base = make_snapshot(filters=AnalyticsFilters(destination="Chennai"))
    for field, bad in (("destination", 123), ("destination", ""), ("origin", ["Pune"])):
        requested = json.loads(base.requested_filters_json)
        scopes = json.loads(base.filter_scopes_json)
        requested[field] = bad
        for scope in scopes.values():
            scope[field] = bad
        changed = EvidenceSnapshot(base.associated_run_id, base.captured_at,
                                   json.dumps(requested, sort_keys=True),
                                   json.dumps(scopes, sort_keys=True), base.items)
        with pytest.raises(EvidenceValidationError):
            validate_evidence(changed, base.associated_run_id)
