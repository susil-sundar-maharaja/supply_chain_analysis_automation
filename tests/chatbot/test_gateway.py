"""Tests for AGENT-M2 LLMGateway, FakeLLMGateway, and Turn Caps."""
from __future__ import annotations

import json
import socket
from typing import Any
from unittest.mock import MagicMock
import pytest
from pydantic import SecretStr

from supply_chain_analytics.ai.models import TokenUsage
from supply_chain_analytics.chatbot.gateway import (
    FakeLLMGateway,
    GatewayError,
    GatewayTransportError,
    GroqLLMGateway,
    LiveGroqDisabledError,
    LLMRequest,
    LLMResponse,
    TurnBudgetExceededError,
    TurnContext,
)
from supply_chain_analytics.config.settings import Settings


def _mock_completion(content: str, usage: tuple[int, int, int] | None = (50, 20, 70)) -> MagicMock:
    """Well-formed fake SDK completion: one choice, finish_reason stop, no refusal/tool calls."""
    completion = MagicMock()
    completion.choices = [MagicMock()]
    completion.choices[0].finish_reason = "stop"
    completion.choices[0].message.content = content
    completion.choices[0].message.refusal = None
    completion.choices[0].message.tool_calls = None
    if usage is None:
        completion.usage = None
    else:
        completion.usage.prompt_tokens, completion.usage.completion_tokens, completion.usage.total_tokens = usage
    return completion


def test_turn_budget_tracker_enforces_cap() -> None:
    tracker = TurnContext(turn_id="turn-1", max_llm_calls=6)
    for _ in range(6):
        tracker.record_call()
    assert tracker.llm_call_count == 6

    # 7th call must raise TurnBudgetExceededError
    with pytest.raises(TurnBudgetExceededError, match="hard cap of 6"):
        tracker.record_call()


def test_turn_budget_tracker_transport_retries_count_toward_cap() -> None:
    tracker = TurnContext(turn_id="turn-2", max_llm_calls=6)
    tracker.record_call()  # 1
    tracker.record_transport_retry()  # 2
    tracker.record_call()  # 3
    tracker.record_transport_retry()  # 4
    tracker.record_call()  # 5
    tracker.record_transport_retry()  # 6
    assert tracker.llm_call_count == 6
    assert tracker.transport_retries == 3

    # Exceeding budget on call or retry
    with pytest.raises(TurnBudgetExceededError):
        tracker.record_call()


def test_fake_gateway_zero_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    # Ensure any attempt to open a network socket fails immediately
    def _forbidden_socket(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Network socket access is strictly forbidden in FakeLLMGateway tests")

    monkeypatch.setattr(socket, "socket", _forbidden_socket)

    fake_response = {"plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct"}}]}
    gateway = FakeLLMGateway(default_canned_response=fake_response)

    request = LLMRequest(
        role="planner",
        messages=[{"role": "user", "content": "What is OTIF?"}],
        response_schema={"type": "object"},
    )
    turn_ctx = TurnContext(turn_id="turn-socket-test", max_llm_calls=6)
    response = gateway.generate(request, turn_ctx)

    assert response.role == "planner"
    assert response.parsed_json == fake_response
    assert response.token_usage.total_tokens > 0
    assert turn_ctx.llm_call_count == 1
    assert len(gateway.history) == 1


def test_fake_gateway_enforces_turn_cap() -> None:
    gateway = FakeLLMGateway(default_canned_response={"status": "ok"})
    request = LLMRequest(
        role="planner",
        messages=[{"role": "user", "content": "Question"}],
        response_schema={"type": "object"},
    )
    turn_ctx = TurnContext(turn_id="turn-cap-test", max_llm_calls=6)

    # 6 calls succeed
    for _ in range(6):
        gateway.generate(request, turn_ctx)

    assert turn_ctx.llm_call_count == 6

    # 7th call must be blocked
    with pytest.raises(TurnBudgetExceededError):
        gateway.generate(request, turn_ctx)


def test_fake_gateway_canned_sequence_and_errors() -> None:
    gateway = FakeLLMGateway()
    gateway.queue_response({"step": 1})
    gateway.queue_error(GatewayTransportError("Simulated 429"))
    gateway.queue_response({"step": 2})

    turn_ctx = TurnContext(turn_id="turn-queue-test", max_llm_calls=6)
    req = LLMRequest(role="planner", messages=[], response_schema={})

    r1 = gateway.generate(req, turn_ctx)
    assert r1.parsed_json == {"step": 1}

    with pytest.raises(GatewayTransportError, match="Simulated 429"):
        gateway.generate(req, turn_ctx)

    r2 = gateway.generate(req, turn_ctx)
    assert r2.parsed_json == {"step": 2}


def test_groq_gateway_live_disabled_fails_closed() -> None:
    # CHATBOT_LIVE_GROQ_ENABLED=False must never call Groq
    settings = Settings(
        _env_file=None,
        chatbot_live_groq_enabled=False,
        groq_api_key=SecretStr("test-key"),
    )
    gateway = GroqLLMGateway(settings=settings)
    turn_ctx = TurnContext(turn_id="turn-gate", max_llm_calls=6)
    req = LLMRequest(role="planner", messages=[], response_schema={})

    with pytest.raises(LiveGroqDisabledError, match="Live Groq dispatch is disabled"):
        gateway.generate(req, turn_ctx)

    assert turn_ctx.llm_call_count == 0


def test_groq_gateway_transport_retries_429(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(
        _env_file=None,
        chatbot_live_groq_enabled=True,
        groq_api_key=SecretStr("test-key"),
    )
    mock_client = MagicMock()
    mock_sleep = MagicMock()

    # Import groq errors
    from groq import RateLimitError
    import httpx

    req_headers = httpx.Headers({"Retry-After": "2"})
    resp_429 = httpx.Response(429, headers=req_headers, request=httpx.Request("POST", "https://api.groq.com"))
    err_429 = RateLimitError(message="Rate limit", response=resp_429, body={"error": "rate_limit"})

    # Setup mock client to fail once with 429, then succeed
    mock_success = _mock_completion(json.dumps({"plan": []}), (50, 20, 70))

    mock_client.chat.completions.create.side_effect = [err_429, mock_success]

    gateway = GroqLLMGateway(settings=settings, client=mock_client, allow_test_client=True, sleep=mock_sleep)
    turn_ctx = TurnContext(turn_id="turn-retry-429", max_llm_calls=6)
    req = LLMRequest(role="planner", messages=[], response_schema={})

    res = gateway.generate(req, turn_ctx)
    assert res.parsed_json == {"plan": []}
    assert turn_ctx.llm_call_count == 2  # initial + 1 retry counted
    assert turn_ctx.transport_retries == 1
    mock_sleep.assert_called_once_with(2.0)


def test_groq_gateway_transport_429_exceeding_threshold_fails_immediately() -> None:
    settings = Settings(
        _env_file=None,
        chatbot_live_groq_enabled=True,
        groq_api_key=SecretStr("test-key"),
    )
    mock_client = MagicMock()
    from groq import RateLimitError
    import httpx

    # Retry-After > 5.0 seconds
    req_headers = httpx.Headers({"Retry-After": "10"})
    resp_429 = httpx.Response(429, headers=req_headers, request=httpx.Request("POST", "https://api.groq.com"))
    err_429 = RateLimitError(message="Rate limit", response=resp_429, body={"error": "rate_limit"})

    mock_client.chat.completions.create.side_effect = err_429

    gateway = GroqLLMGateway(settings=settings, client=mock_client, allow_test_client=True)
    turn_ctx = TurnContext(turn_id="turn-429-high", max_llm_calls=6)
    req = LLMRequest(role="planner", messages=[], response_schema={})

    with pytest.raises(GatewayTransportError, match="Retry-After exceeds threshold"):
        gateway.generate(req, turn_ctx)

    assert turn_ctx.llm_call_count == 1  # only 1 attempt, zero retries


def test_groq_gateway_transport_retries_5xx() -> None:
    settings = Settings(
        _env_file=None,
        chatbot_live_groq_enabled=True,
        groq_api_key=SecretStr("test-key"),
    )
    mock_client = MagicMock()
    mock_sleep = MagicMock()
    from groq import APIStatusError
    import httpx

    resp_500 = httpx.Response(500, request=httpx.Request("POST", "https://api.groq.com"))
    err_500 = APIStatusError(message="Server error", response=resp_500, body={"error": "server_error"})

    mock_success = _mock_completion(json.dumps({"answer": "ok"}), (30, 10, 40))

    mock_client.chat.completions.create.side_effect = [err_500, mock_success]

    gateway = GroqLLMGateway(settings=settings, client=mock_client, allow_test_client=True, sleep=mock_sleep)
    turn_ctx = TurnContext(turn_id="turn-5xx", max_llm_calls=6)
    req = LLMRequest(role="answer", messages=[], response_schema={})

    res = gateway.generate(req, turn_ctx)
    assert res.parsed_json == {"answer": "ok"}
    assert turn_ctx.llm_call_count == 2
    assert turn_ctx.transport_retries == 1
    mock_sleep.assert_called_once()


def test_groq_gateway_no_retry_on_timeout() -> None:
    settings = Settings(
        _env_file=None,
        chatbot_live_groq_enabled=True,
        groq_api_key=SecretStr("test-key"),
    )
    mock_client = MagicMock()
    from groq import APITimeoutError
    import httpx

    err_timeout = APITimeoutError(request=httpx.Request("POST", "https://api.groq.com"))
    mock_client.chat.completions.create.side_effect = err_timeout

    gateway = GroqLLMGateway(settings=settings, client=mock_client, allow_test_client=True)
    turn_ctx = TurnContext(turn_id="turn-timeout", max_llm_calls=6)
    req = LLMRequest(role="planner", messages=[], response_schema={})

    with pytest.raises(GatewayTransportError, match="timed out"):
        gateway.generate(req, turn_ctx)

    assert turn_ctx.llm_call_count == 1
    assert turn_ctx.transport_retries == 0


def test_groq_gateway_turn_cap_aborts_during_retry() -> None:
    settings = Settings(
        _env_file=None,
        chatbot_live_groq_enabled=True,
        groq_api_key=SecretStr("test-key"),
    )
    mock_client = MagicMock()
    from groq import APIStatusError
    import httpx

    resp_503 = httpx.Response(503, request=httpx.Request("POST", "https://api.groq.com"))
    err_503 = APIStatusError(message="Service Unavailable", response=resp_503, body={"error": "503"})
    mock_client.chat.completions.create.side_effect = err_503

    gateway = GroqLLMGateway(settings=settings, client=mock_client, allow_test_client=True)
    # Start at 5 calls (out of 6 max). Initial call is 6th call. The retry would be 7th -> must raise TurnBudgetExceededError!
    turn_ctx = TurnContext(turn_id="turn-cap-retry", max_llm_calls=6, llm_call_count=5)
    req = LLMRequest(role="planner", messages=[], response_schema={})

    with pytest.raises(TurnBudgetExceededError):
        gateway.generate(req, turn_ctx)


# --- AGENT-FIX-P0: per-turn token usage accounting ---

def test_turn_context_record_usage_sums_reports() -> None:
    ctx = TurnContext(turn_id="u1")
    ctx.record_call()
    ctx.record_usage(TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15))
    ctx.record_call()
    ctx.record_usage(TokenUsage(prompt_tokens=7, completion_tokens=3, total_tokens=10))
    assert (ctx.prompt_tokens_used, ctx.completion_tokens_used, ctx.tokens_used) == (17, 8, 25)
    assert ctx.usage_reports == 2
    assert ctx.usage_known is True


def test_turn_context_missing_usage_report_makes_usage_unknown() -> None:
    ctx = TurnContext(turn_id="u2")
    ctx.record_call()
    ctx.record_usage(None)
    assert ctx.usage_reports == 0
    assert ctx.usage_known is False


def test_turn_context_transport_retry_does_not_make_usage_unknown() -> None:
    ctx = TurnContext(turn_id="u3")
    ctx.record_call()
    ctx.record_transport_retry()
    ctx.record_usage(TokenUsage(prompt_tokens=4, completion_tokens=2, total_tokens=6))
    assert ctx.llm_call_count == 2
    assert ctx.usage_known is True


def test_fake_gateway_records_usage_on_turn_context() -> None:
    gateway = FakeLLMGateway(default_canned_response={"ok": True})
    ctx = TurnContext(turn_id="u4")
    gateway.generate(LLMRequest(role="planner", messages=[], response_schema={}), ctx)
    assert ctx.tokens_used == 60 and ctx.usage_known is True


def _groq_settings() -> Settings:
    return Settings(_env_file=None, chatbot_live_groq_enabled=True, groq_api_key=SecretStr("test-key"))


def test_groq_gateway_records_reported_usage() -> None:
    client = MagicMock()
    client.chat.completions.create.return_value = _mock_completion(json.dumps({"plan": []}), (50, 20, 70))
    ctx = TurnContext(turn_id="u5")
    GroqLLMGateway(settings=_groq_settings(), client=client, allow_test_client=True).generate(
        LLMRequest(role="planner", messages=[], response_schema={}), ctx)
    assert (ctx.prompt_tokens_used, ctx.completion_tokens_used, ctx.tokens_used) == (50, 20, 70)
    assert ctx.usage_known is True


def test_groq_gateway_missing_usage_marks_turn_usage_unknown() -> None:
    client = MagicMock()
    client.chat.completions.create.return_value = _mock_completion(json.dumps({"plan": []}), None)
    ctx = TurnContext(turn_id="u6")
    GroqLLMGateway(settings=_groq_settings(), client=client, allow_test_client=True).generate(
        LLMRequest(role="planner", messages=[], response_schema={}), ctx)
    assert ctx.llm_call_count == 1
    assert ctx.usage_known is False


# --- AGENT-FIX-P1 / P1-A: live gateway transport hardening (ported from GroqIntentInterpreter) ---

import logging
import ssl

import httpx

import supply_chain_analytics.chatbot.gateway as gateway_mod

_SECRET = "gsk-fixture-secret-never-leak-0123456789"
_PINNED_URL = "https://api.groq.com/openai/v1/chat/completions"
_STRICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "statements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"statement_code": {"type": "string"}},
                "required": ["statement_code"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["statements"],
    "additionalProperties": False,
}
# Mirrors the planner's free-form ``args`` object: not strict-mode compatible.
_FREE_FORM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "plan": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"tool": {"type": "string"}, "args": {"type": "object"}},
                "required": ["tool", "args"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["plan"],
    "additionalProperties": False,
}


@pytest.fixture
def clean_groq_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("GROQ_BASE_URL", "GROQ_CUSTOM_HEADERS"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _live_settings(key: str | None = _SECRET) -> Settings:
    return Settings(
        _env_file=None,
        chatbot_live_groq_enabled=True,
        groq_api_key=SecretStr(key) if key is not None else None,
    )


def _completion(content: dict[str, Any] | None = None) -> httpx.Response:
    return httpx.Response(200, json={
        "id": "synthetic-response", "object": "chat.completion", "created": 1,
        "model": "openai/gpt-oss-20b",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(content or {"statements": []})}}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
    })


def _recording_transport(handler=None) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request) if handler else _completion()

    return httpx.MockTransport(handle), seen


def _forbid_groq_construction(monkeypatch: pytest.MonkeyPatch) -> None:
    import groq

    def _forbidden(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("groq.Groq must not be constructed")

    monkeypatch.setattr(groq, "Groq", _forbidden)


def _answer_request(schema: dict[str, Any] = _STRICT_SCHEMA) -> LLMRequest:
    return LLMRequest(
        role="answer",
        messages=[{"role": "user", "content": "token-only prompt"}],
        response_schema=schema,
    )


@pytest.mark.parametrize("url", (
    "https://example.invalid/openai/v1/chat/completions",
    "http://api.groq.com/openai/v1/chat/completions",
    "https://api.groq.com:8443/openai/v1/chat/completions",
    "https://api.groq.com/openai/v1/models",
    "https://api.groq.com/openai/v1/chat/completions?debug=1",
))
def test_pinned_transport_rejects_off_endpoint_requests_before_send(url: str) -> None:
    seen: list[httpx.Request] = []
    transport = gateway_mod.PinnedGroqTransport(httpx.MockTransport(lambda r: seen.append(r)))
    with pytest.raises(httpx.TransportError, match="destination"):
        transport.handle_request(httpx.Request("POST", url))
    assert not seen and transport.attempts == 0


def test_pinned_transport_constants_match_groq_completions_endpoint() -> None:
    assert gateway_mod.GROQ_ENDPOINT == "https://api.groq.com"
    assert gateway_mod.GROQ_COMPLETIONS_PATH == "/openai/v1/chat/completions"


def test_groq_gateway_sends_pinned_request_once_and_parses(clean_groq_env) -> None:
    transport, seen = _recording_transport(lambda r: _completion({"statements": [{"statement_code": "X"}]}))
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport)
    ctx = TurnContext(turn_id="p1a-pinned")

    response = gateway.generate(_answer_request(), ctx)

    assert response.parsed_json == {"statements": [{"statement_code": "X"}]}
    assert len(seen) == 1 and gateway.physical_attempts == 1
    assert str(seen[0].url) == _PINNED_URL
    assert seen[0].method == "POST"
    assert seen[0].headers["authorization"] == f"Bearer {_SECRET}"
    assert ctx.llm_call_count == 1 and ctx.tokens_used == 30 and ctx.usage_known is True


def test_groq_gateway_body_uses_strict_json_schema_and_no_tools(clean_groq_env) -> None:
    transport, seen = _recording_transport()
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport)

    gateway.generate(_answer_request(), TurnContext(turn_id="p1a-body"))

    body = json.loads(seen[0].content)
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "chatbot_answer_v1", "strict": True, "schema": _STRICT_SCHEMA},
    }
    assert body["tool_choice"] == "none"
    assert "tools" not in body and "functions" not in body
    # CHAT-FIX-1: gpt-oss reasoning must stay low so the JSON fits the PRD completion caps.
    assert set(body) == {"model", "messages", "response_format", "tool_choice", "max_tokens", "reasoning_effort"}
    assert body["reasoning_effort"] == "low"
    assert body["messages"] == [{"role": "user", "content": "token-only prompt"}]
    assert _SECRET not in seen[0].content.decode()


def test_groq_gateway_non_strict_compatible_schema_uses_best_effort_json_schema(clean_groq_env) -> None:
    transport, seen = _recording_transport(lambda r: _completion({"plan": []}))
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport)
    request = LLMRequest(role="planner", messages=[{"role": "user", "content": "q"}],
                         response_schema=_FREE_FORM_SCHEMA)

    gateway.generate(request, TurnContext(turn_id="p1a-nonstrict"))

    assert json.loads(seen[0].content)["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "chatbot_planner_v1", "strict": False, "schema": _FREE_FORM_SCHEMA},
    }


@pytest.mark.parametrize("name", ("GROQ_BASE_URL", "GROQ_CUSTOM_HEADERS"))
def test_groq_gateway_rejects_sdk_env_overrides_before_client_creation(
    clean_groq_env, name: str
) -> None:
    env_value = "https://unsafe-test-only.example.invalid"
    clean_groq_env.setenv(name, env_value)
    _forbid_groq_construction(clean_groq_env)
    transport, seen = _recording_transport()
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport)
    ctx = TurnContext(turn_id="p1a-env")

    with pytest.raises(GatewayError, match="transport configuration") as error:
        gateway.generate(_answer_request(), ctx)

    assert env_value not in str(error.value) and _SECRET not in str(error.value)
    assert not seen and ctx.llm_call_count == 0


@pytest.mark.parametrize("name", ("GROQ_BASE_URL", "GROQ_CUSTOM_HEADERS"))
def test_groq_gateway_env_override_fails_closed_even_with_injected_client(
    clean_groq_env, name: str
) -> None:
    clean_groq_env.setenv(name, "unsafe-test-only")
    client = MagicMock()
    gateway = GroqLLMGateway(settings=_live_settings(), client=client, allow_test_client=True)

    with pytest.raises(GatewayError, match="transport configuration"):
        gateway.generate(_answer_request(), TurnContext(turn_id="p1a-env-inj"))

    client.chat.completions.create.assert_not_called()


def test_groq_gateway_ignores_ambient_proxy_environment(clean_groq_env) -> None:
    for name in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        clean_groq_env.setenv(name, "http://127.0.0.1:1")
    clean_groq_env.setenv("SSL_CERT_FILE", "/missing-test-only-certificate.pem")
    transport, seen = _recording_transport()
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport)

    gateway.generate(_answer_request(), TurnContext(turn_id="p1a-proxy"))

    assert len(seen) == 1 and str(seen[0].url) == _PINNED_URL
    http_client = gateway._client._client
    assert http_client.trust_env is False
    assert http_client.follow_redirects is False
    assert gateway._client.max_retries == 0


def test_groq_gateway_default_transport_verifies_tls_without_network(clean_groq_env) -> None:
    clean_groq_env.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    clean_groq_env.setenv("SSL_CERT_FILE", "/missing-test-only-certificate.pem")
    gateway = GroqLLMGateway(settings=_live_settings())

    client = gateway._get_client()
    try:
        context = gateway._transport.delegate._pool._ssl_context
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True
        assert client._client.trust_env is False
        assert client._client.follow_redirects is False
        assert client.max_retries == 0
        assert gateway.physical_attempts == 0
    finally:
        client.close()


def test_groq_gateway_does_not_follow_redirects(clean_groq_env) -> None:
    transport, seen = _recording_transport(
        lambda r: httpx.Response(307, headers={"location": "https://example.invalid/elsewhere"}))
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport, sleep=MagicMock())
    ctx = TurnContext(turn_id="p1a-redirect")

    with pytest.raises(GatewayTransportError) as error:
        gateway.generate(_answer_request(), ctx)

    assert len(seen) == 1 and gateway.physical_attempts == 1
    assert "example.invalid" not in str(error.value) and _SECRET not in str(error.value)
    assert ctx.llm_call_count == 1 and ctx.transport_retries == 0


def test_groq_gateway_5xx_is_retried_once_by_gateway_not_by_sdk(clean_groq_env) -> None:
    transport, seen = _recording_transport(lambda r: httpx.Response(503, json={"error": "busy"}))
    sleep = MagicMock()
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport, sleep=sleep)
    ctx = TurnContext(turn_id="p1a-503")

    with pytest.raises(GatewayTransportError, match="HTTP 503"):
        gateway.generate(_answer_request(), ctx)

    assert len(seen) == 2 and gateway.physical_attempts == 2
    assert ctx.llm_call_count == 2 and ctx.transport_retries == 1
    sleep.assert_called_once()


def _raise_with_secret(request: httpx.Request) -> httpx.Response:
    raise RuntimeError(f"private provider body {_SECRET}")


@pytest.mark.parametrize("handler", (
    _raise_with_secret,
    lambda r: httpx.Response(401, json={"error": {"message": f"Invalid API Key {_SECRET}"}}),
    lambda r: httpx.Response(200, text=f"not json {_SECRET}"),
), ids=("transport-exception", "status-error-echo", "invalid-json-echo"))
def test_groq_gateway_never_leaks_api_key_in_errors_or_logs(clean_groq_env, caplog, handler) -> None:
    transport, seen = _recording_transport(handler)
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport, sleep=MagicMock())

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(GatewayError) as error:
            gateway.generate(_answer_request(), TurnContext(turn_id="p1a-leak"))

    assert len(seen) == 1
    for text in (str(error.value), repr(error.value), repr(gateway), caplog.text):
        assert _SECRET not in text
        assert "private provider body" not in text


def test_groq_gateway_missing_api_key_fails_closed_without_client(clean_groq_env) -> None:
    _forbid_groq_construction(clean_groq_env)
    gateway = GroqLLMGateway(settings=_live_settings(key=None))

    with pytest.raises(GatewayError, match="not configured"):
        gateway.generate(_answer_request(), TurnContext(turn_id="p1a-nokey"))


def test_groq_gateway_live_disabled_never_builds_client_or_sends(clean_groq_env) -> None:
    clean_groq_env.setenv("GROQ_BASE_URL", "https://unsafe-test-only.example.invalid")
    _forbid_groq_construction(clean_groq_env)
    transport, seen = _recording_transport()
    settings = Settings(_env_file=None, chatbot_live_groq_enabled=False, groq_api_key=SecretStr(_SECRET))
    gateway = GroqLLMGateway(settings=settings, transport=transport)
    ctx = TurnContext(turn_id="p1a-disabled")

    with pytest.raises(LiveGroqDisabledError):
        gateway.generate(_answer_request(), ctx)

    assert not seen and ctx.llm_call_count == 0 and gateway.physical_attempts == 0


def test_groq_gateway_sanitized_transport_timeout_is_still_a_timeout_without_retry(clean_groq_env) -> None:
    def _timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"slow {_SECRET}", request=request)

    transport, seen = _recording_transport(_timeout)
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport, sleep=MagicMock())
    ctx = TurnContext(turn_id="p1a-timeout")

    with pytest.raises(GatewayTransportError, match="timed out") as error:
        gateway.generate(_answer_request(), ctx)

    assert _SECRET not in str(error.value)
    assert len(seen) == 1 and ctx.llm_call_count == 1 and ctx.transport_retries == 0


# --- AGENT-FIX-P1 / P1-A2: completion rejection states and usage-first accounting ---

from supply_chain_analytics.chatbot.gateway import GatewaySchemaError

_REFUSAL_TEXT = "private refusal text"


def _body(*, choices: list[dict[str, Any]] | None = None, usage: dict[str, int] | None = None,
          drop_usage: bool = False, **message_changes: Any) -> dict[str, Any]:
    message = {"role": "assistant", "content": json.dumps({"statements": []})}
    message.update(message_changes)
    body: dict[str, Any] = {
        "id": "synthetic-response", "object": "chat.completion", "created": 1,
        "model": "openai/gpt-oss-20b",
        "choices": choices if choices is not None else [
            {"index": 0, "finish_reason": "stop", "message": message}],
        "usage": usage or {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
    }
    if drop_usage:
        body.pop("usage")
    return body


def _stop_choice(index: int = 0) -> dict[str, Any]:
    return {"index": index, "finish_reason": "stop",
            "message": {"role": "assistant", "content": json.dumps({"statements": []})}}


_REJECTED_BODIES = {
    "no-choices": _body(choices=[]),
    "two-choices": _body(choices=[_stop_choice(0), _stop_choice(1)]),
    "finish-length": _body(choices=[{**_stop_choice(), "finish_reason": "length"}]),
    "finish-content-filter": _body(choices=[{**_stop_choice(), "finish_reason": "content_filter"}]),
    "refusal": _body(refusal=f"{_REFUSAL_TEXT} {_SECRET}"),
    "tool-calls": _body(tool_calls=[{"id": "synthetic-call", "type": "function",
                                     "function": {"name": "forbidden", "arguments": "{}"}}]),
    "content-missing": _body(content=None),
    "content-empty": _body(content="   "),
    "content-not-json": _body(content=f"{_REFUSAL_TEXT} {_SECRET}"),
    "content-not-object": _body(content=json.dumps(["a", "b"])),
}


@pytest.mark.parametrize("state", sorted(_REJECTED_BODIES))
def test_groq_gateway_rejects_unusable_completion_after_charging_known_usage(
    clean_groq_env, caplog, state: str
) -> None:
    transport, seen = _recording_transport(lambda r: httpx.Response(200, json=_REJECTED_BODIES[state]))
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport)
    ctx = TurnContext(turn_id=f"p1a2-{state}")

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(GatewaySchemaError) as error:
            gateway.generate(_answer_request(), ctx)

    assert len(seen) == 1 and ctx.llm_call_count == 1
    # Known usage is charged even though the completion is rejected.
    assert (ctx.prompt_tokens_used, ctx.completion_tokens_used, ctx.tokens_used) == (20, 10, 30)
    assert ctx.usage_known is True
    for text in (str(error.value), repr(error.value), caplog.text):
        assert _SECRET not in text and _REFUSAL_TEXT not in text


@pytest.mark.parametrize("usage", (
    {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 12},
    {"prompt_tokens": -1, "completion_tokens": 1, "total_tokens": 0},
    None,
), ids=("sum-mismatch", "negative", "missing"))
def test_groq_gateway_inconsistent_or_missing_usage_marks_turn_usage_unknown(
    clean_groq_env, usage: dict[str, int] | None
) -> None:
    body = _body(usage=usage) if usage is not None else _body(drop_usage=True)
    transport, _ = _recording_transport(lambda r: httpx.Response(200, json=body))
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport)
    ctx = TurnContext(turn_id="p1a2-usage")

    response = gateway.generate(_answer_request(), ctx)

    assert response.parsed_json == {"statements": []}
    assert ctx.usage_known is False
    assert (ctx.prompt_tokens_used, ctx.completion_tokens_used, ctx.tokens_used) == (0, 0, 0)


def test_groq_gateway_inconsistent_usage_on_rejected_completion_is_unknown_not_charged(clean_groq_env) -> None:
    body = _body(content=None, usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 12})
    transport, _ = _recording_transport(lambda r: httpx.Response(200, json=body))
    ctx = TurnContext(turn_id="p1a2-bad-usage-rejected")

    with pytest.raises(GatewaySchemaError):
        GroqLLMGateway(settings=_live_settings(), transport=transport).generate(_answer_request(), ctx)

    assert ctx.usage_known is False and ctx.tokens_used == 0


# Harness integration: a GatewaySchemaError inside the planner or answer path ends in a safe fallback.

_HARNESS_KPI_PLAN = {
    "interpretation": {"intent": "kpi_value", "entities": {"kpi_key": "otif_pct"}, "missing_required": []},
    "plan": [{"tool": "kpi_value", "args": {"kpi_key": "otif_pct"}}],
    "clarification": None,
}


class _RoleRoutingGateway:
    """Planner role -> canned fake; every other role -> the real GroqLLMGateway under test."""

    def __init__(self, planner: Any, other: Any) -> None:
        self._planner, self._other = planner, other

    def generate(self, request: LLMRequest, turn_context: TurnContext) -> LLMResponse:
        target = self._planner if request.role == "planner" else self._other
        return target.generate(request, turn_context)


def _harness(gateway: Any, monkeypatch: pytest.MonkeyPatch, *, with_evidence: bool):
    from decimal import Decimal

    from supply_chain_analytics.chatbot.evidence import EvidenceStore, TurnEvidenceRecord
    from supply_chain_analytics.chatbot.executor import PlanExecutionResult
    from supply_chain_analytics.chatbot.harness import ChatbotHarness

    harness = ChatbotHarness(engine=MagicMock(), settings=_live_settings(), gateway=gateway)
    if with_evidence:
        record = TurnEvidenceRecord(
            evidence_id="E1", turn_id="t", source_step=0, source_tool="kpi_value",
            metric_name="otif_pct", value=Decimal("50"), unit="percent", kpi_key="otif_pct",
        )
        monkeypatch.setattr(harness.executor, "execute_plan",
                            lambda input_data: PlanExecutionResult(is_success=True))
        monkeypatch.setattr(harness.evidence_builder, "build",
                            lambda *args, **kwargs: EvidenceStore(records=(record,)))
    return harness


def _harness_request(turn_id: str):
    from supply_chain_analytics.chatbot.harness import HarnessRequest
    from supply_chain_analytics.chatbot.intent import SessionContext

    return HarnessRequest(user_question="What is the OTIF rate?", turn_id=turn_id,
                          session_context=SessionContext(), known_customers={}, known_carriers={})


@pytest.mark.parametrize("state", ("refusal", "finish-length", "content-not-json"))
def test_harness_planner_path_gateway_schema_error_ends_in_safe_fallback(
    clean_groq_env, monkeypatch, state: str
) -> None:
    # AGENT-FIX-P2A item 17: a rejected completion is an LLM fault retried within the plan budget (1 + 2 calls).
    from supply_chain_analytics.chatbot.harness import PLAN_RETRY_FALLBACK

    transport, seen = _recording_transport(lambda r: httpx.Response(200, json=_REJECTED_BODIES[state]))
    gateway = GroqLLMGateway(settings=_live_settings(), transport=transport)

    response = _harness(gateway, monkeypatch, with_evidence=False).run_turn(_harness_request("p1a2-h-plan"))

    assert response.is_fallback is True and response.is_success is False
    assert response.rendered_text == PLAN_RETRY_FALLBACK
    assert _SECRET not in response.rendered_text and _REFUSAL_TEXT not in response.rendered_text
    assert len(seen) == 3 and response.llm_call_count == 3
    assert response.token_usage_known is True


@pytest.mark.parametrize("state", ("refusal", "tool-calls", "content-missing"))
def test_harness_answer_path_gateway_schema_error_ends_in_safe_fallback(
    clean_groq_env, monkeypatch, state: str
) -> None:
    # AGENT-FIX-P2A item 17: a rejected completion is retried within the answer budget (1 + 2 calls).
    from supply_chain_analytics.chatbot.verifier import CANNOT_CONFIRM_FALLBACK

    transport, seen = _recording_transport(lambda r: httpx.Response(200, json=_REJECTED_BODIES[state]))
    live = GroqLLMGateway(settings=_live_settings(), transport=transport)
    gateway = _RoleRoutingGateway(FakeLLMGateway(canned_responses=[_HARNESS_KPI_PLAN]), live)

    response = _harness(gateway, monkeypatch, with_evidence=True).run_turn(_harness_request("p1a2-h-ans"))

    assert response.is_fallback is True and response.is_success is False
    assert response.rendered_text == CANNOT_CONFIRM_FALLBACK
    assert _SECRET not in response.rendered_text and _REFUSAL_TEXT not in response.rendered_text
    assert len(seen) == 3 and response.llm_call_count == 4


def test_groq_gateway_omits_reasoning_effort_for_non_reasoning_models(clean_groq_env) -> None:
    transport, seen = _recording_transport()
    settings = _live_settings().model_copy(update={"chatbot_model_id": "llama-3.3-70b-versatile"})
    GroqLLMGateway(settings=settings, transport=transport).generate(_answer_request(), TurnContext(turn_id="cf1-model"))
    assert "reasoning_effort" not in json.loads(seen[0].content)


def test_reasoning_effort_setting_defaults_low_and_validates() -> None:
    assert Settings(_env_file=None).chatbot_reasoning_effort == "low"
    assert Settings(_env_file=None, CHATBOT_REASONING_EFFORT="medium").chatbot_reasoning_effort == "medium"
    with pytest.raises(ValueError):
        Settings(_env_file=None, CHATBOT_REASONING_EFFORT="max")
