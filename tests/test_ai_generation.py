"""Offline M8-B prompt and Groq adapter tests; no external requests."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from groq import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError
from pydantic import SecretStr

from supply_chain_analytics.ai import service as ai_service
from supply_chain_analytics.ai.models import (
    EvidenceContractError, EvidenceItem, EvidenceSnapshot, GenerationRequestIdentity, SafeErrorCode,
    canonical_json,
)
from supply_chain_analytics.ai.prompts import (
    OUTPUT_JSON_SCHEMA, OUTPUT_SCHEMA_VERSION, PROMPT_VERSION, RESPONSE_FORMAT,
    DiagnosticStage, EvidenceValidationError, OutputValidationError, build_messages,
    validate_evidence, validate_response,
)
from supply_chain_analytics.ai.provider import (
    GroqProvider, MissingGroqKey, ProviderFailure,
)
from supply_chain_analytics.kpi.models import AnalyticsFilters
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
    return sdk_response(json.dumps(payload or insight()), **kwargs)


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
    item = schema["$defs"]["finding"]
    assert item["additionalProperties"] is False
    assert set(item["properties"]) == set(item["required"]) == {
        "title", "observation", "evidence_ids", "uncertainty", "suggested_check",
    }
    assert RESPONSE_FORMAT["json_schema"]["strict"] is True
    assert validate_response(json.dumps(insight()), make_snapshot()).positive_signals == ()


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
    for field in OUTPUT_JSON_SCHEMA["$defs"]["finding"]["required"]:
        assert field in instruction
    for requirement in (
        "one finding", "arrays that may be empty", "two findings per optional category",
        "Title and observation must be nonblank", "uncertainty must be nonblank",
        "one or two distinct evidence IDs", "copied exactly", "Never invent facts",
        "80 characters for title", "250 for observation", "120 for uncertainty",
        "120 for suggested_check", "below 2048 UTF-8 bytes", "at most 16 KiB",
        "digits, numeric claims", "named calendar dates", "relative date words",
        "weekday names", "month names", "only when supported by the cited evidence",
        "concise and qualitative",
    ):
        assert requirement in instruction


def test_prompt_version_changes_request_identity_without_schema_change():
    snapshot = make_snapshot()
    assert PROMPT_VERSION == ai_service.PROMPT_VERSION == "m8b-prompt-v2"
    assert OUTPUT_SCHEMA_VERSION == ai_service.OUTPUT_SCHEMA_VERSION == "m8b-output-v1"
    current = GenerationRequestIdentity.for_snapshot(
        snapshot, model_id="openai/gpt-oss-20b", prompt_version=PROMPT_VERSION,
        schema_version=OUTPUT_SCHEMA_VERSION,
    )
    previous = GenerationRequestIdentity.for_snapshot(
        snapshot, model_id="openai/gpt-oss-20b", prompt_version="m8b-prompt-v1",
        schema_version=OUTPUT_SCHEMA_VERSION,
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


def test_provider_request_and_usage_are_exact_and_offline():
    snapshot = make_snapshot()
    usage = SimpleNamespace(prompt_tokens=11, completion_tokens=7, total_tokens=18)
    provider, completions = fake_provider(response(usage=usage))
    result = provider.generate(snapshot)
    assert result.output.executive_summary.title == "Delivery signal"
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
    response({**insight(), "risks": [finding(evidence_ids=["unknown"])]}),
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
    (response({**insight(), "other": []}), DiagnosticStage.SCHEMA_VALIDATION_FAILURE),
    (response(insight(executive_summary=finding(evidence_ids=["unknown"]))),
     DiagnosticStage.UNKNOWN_EVIDENCE_ID),
    (response(insight(executive_summary=finding(evidence_ids=["kpi:otif_pct"] * 2))),
     DiagnosticStage.DUPLICATE_EVIDENCE_ID),
    (response(insight(executive_summary=finding(observation="OTIF is 50%"))),
     DiagnosticStage.UNSUPPORTED_NUMERIC_CLAIM),
    (response(insight(executive_summary=finding(observation="Delivery changed in January"))),
     DiagnosticStage.UNSUPPORTED_DATE_CLAIM),
    (response(insight(executive_summary=finding(observation="Delivery took hours"))),
     DiagnosticStage.UNSUPPORTED_UNIT_CLAIM),
    (response(insight(possible_drivers=[finding()])),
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


def test_matching_numeric_evidence_does_not_weaken_prose_policy():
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
    with pytest.raises(OutputValidationError) as failure:
        validate_response(json.dumps(insight(executive_summary=finding(
            observation="OTIF is 50%",
        ))), matching)
    assert failure.value.stage == DiagnosticStage.UNSUPPORTED_NUMERIC_CLAIM
    assert validate_response(json.dumps(insight()), matching).executive_summary.title
