"""Shared LLM gateway for the chatbot runtime agent harness.

PRD §16.5 requirement 1 & 2:
"Every LLM call goes through one shared LLMGateway; LangGraph nodes never import
or call the Groq SDK. Model openai/gpt-oss-20b; JSON-schema structured output;
tool_choice=none; no native function calling. Timeout 20 s and M8 transport retry
rules are unchanged (one retry on 429 only when Retry-After is 5 s or less,
one retry on 5xx, no retry on timeout or connection error). Planner max completion
512 tokens; Answer max completion 1024 tokens. CHATBOT_LIVE_GROQ_ENABLED=False
means zero Groq calls: the existing local interpreter remains the offline fallback...
Ordinary tests use a fake gateway, no sockets."
"Per-turn budgets. Hard cap of 6 LLM calls per turn (Planner 1 + 2 retries,
Answer 1 + 2 retries; transport retries count against the cap), enforced in the
gateway from per-turn counters in graph state."
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import os
import time
from typing import Any, Callable, Protocol, Sequence

import httpx

from supply_chain_analytics.ai.models import TokenUsage
from supply_chain_analytics.config.settings import Settings, get_settings

GROQ_ENDPOINT = "https://api.groq.com"
GROQ_COMPLETIONS_PATH = "/openai/v1/chat/completions"
_GROQ_HOST = "api.groq.com"
_SDK_OVERRIDE_ENV_VARS = ("GROQ_BASE_URL", "GROQ_CUSTOM_HEADERS")


class GatewayError(Exception):
    """Base exception for all gateway operations."""


class TurnBudgetExceededError(GatewayError):
    """Raised when the hard cap of LLM calls in a single turn is exceeded."""


class ToolBudgetExceededError(GatewayError):
    """Raised when the hard cap of tool steps in a single turn is exceeded."""


class LiveGroqDisabledError(GatewayError):
    """Raised when live Groq dispatch is attempted while CHATBOT_LIVE_GROQ_ENABLED=False."""


class GatewayTransportError(GatewayError):
    """Sanitized transport or provider failure (no raw credentials or socket objects)."""


class GatewaySchemaError(GatewayError):
    """Response from provider does not match the requested JSON schema."""


@dataclass(slots=True)
class TurnContext:
    """Per-turn execution context tracking turn ID, LLM call, and tool step budgets."""

    turn_id: str
    max_llm_calls: int = 6
    llm_call_count: int = 0
    transport_retries: int = 0
    max_tool_steps: int = 8
    tool_step_count: int = 0
    prompt_tokens_used: int = 0
    completion_tokens_used: int = 0
    tokens_used: int = 0
    usage_reports: int = 0

    @property
    def usage_known(self) -> bool:
        """True when every billable provider attempt reported its token usage."""
        return self.usage_reports >= self.llm_call_count - self.transport_retries

    def record_usage(self, usage: TokenUsage | None) -> None:
        """Accumulate provider-reported usage; None means the provider reported none (unknown)."""
        if usage is None:
            return
        self.prompt_tokens_used += usage.prompt_tokens
        self.completion_tokens_used += usage.completion_tokens
        self.tokens_used += usage.total_tokens
        self.usage_reports += 1

    def record_call(self) -> None:
        """Record an initial LLM call attempt and enforce the turn cap."""
        if self.llm_call_count >= self.max_llm_calls:
            raise TurnBudgetExceededError(
                f"Turn hard cap of {self.max_llm_calls} LLM calls exceeded."
            )
        self.llm_call_count += 1

    def record_transport_retry(self) -> None:
        """Record a transport retry, counting it toward the turn cap."""
        if self.llm_call_count >= self.max_llm_calls:
            raise TurnBudgetExceededError(
                f"Turn hard cap of {self.max_llm_calls} LLM calls exceeded during transport retry."
            )
        self.llm_call_count += 1
        self.transport_retries += 1

    def record_tool_step(self) -> None:
        """Record a tool step execution, enforcing the turn hard cap (max 8 tool steps)."""
        if self.tool_step_count >= self.max_tool_steps:
            raise ToolBudgetExceededError(
                f"Turn hard cap of {self.max_tool_steps} tool steps exceeded."
            )
        self.tool_step_count += 1


@dataclass(frozen=True, slots=True)
class LLMRequest:
    """Structured request payload passed to LLMGateway."""

    role: str
    messages: Sequence[dict[str, str]]
    response_schema: dict[str, Any]
    max_completion_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """Structured response returned by LLMGateway."""

    role: str
    parsed_json: dict[str, Any]
    raw_text: str
    token_usage: TokenUsage


class LLMGateway(Protocol):
    """Protocol for LLM gateway dispatch across the agent harness."""

    def generate(self, request: LLMRequest, turn_context: TurnContext) -> LLMResponse:
        """Execute a structured completion request subject to turn budget."""
        ...


def _parse_retry_after(header: str | None, max_wait: float = 5.0) -> float | None:
    if header is None:
        return None
    try:
        wait = float(header)
    except ValueError:
        try:
            when = parsedate_to_datetime(header)
            if when.tzinfo is None:
                return None
            wait = (when - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError):
            return None
    if 0 <= wait <= max_wait:
        return wait
    return None


class FakeLLMGateway:
    """Zero-socket, deterministic in-memory gateway for offline tests.

    Enforces turn budgets and tracks call history without network dependencies.
    """

    def __init__(
        self,
        default_canned_response: dict[str, Any] | None = None,
        *,
        default_tokens: TokenUsage | None = None,
        canned_responses: Sequence[dict[str, Any]] | None = None,
    ) -> None:
        self.default_canned_response = default_canned_response or {}
        self.default_tokens = default_tokens or TokenUsage(prompt_tokens=40, completion_tokens=20, total_tokens=60)
        self._queue: list[dict[str, Any] | Exception] = list(canned_responses or [])
        self.history: list[tuple[LLMRequest, TurnContext]] = []

    def queue_response(self, response_data: dict[str, Any]) -> None:
        """Queue a specific canned response for the next call."""
        self._queue.append(response_data)

    def queue_error(self, exc: Exception) -> None:
        """Queue an exception to be raised on the next call."""
        self._queue.append(exc)

    def generate(self, request: LLMRequest, turn_context: TurnContext) -> LLMResponse:
        turn_context.record_call()
        # Snapshot: callers (the Planner) keep mutating their messages list and the live turn context.
        snapshot = LLMRequest(
            role=request.role,
            messages=tuple(dict(m) for m in request.messages),
            response_schema=copy.deepcopy(request.response_schema),
            max_completion_tokens=request.max_completion_tokens,
        )
        self.history.append((snapshot, replace(turn_context)))

        if self._queue:
            item = self._queue.pop(0)
            if isinstance(item, Exception):
                raise item
            parsed = item
        else:
            parsed = dict(self.default_canned_response)

        raw = json.dumps(parsed)
        turn_context.record_usage(self.default_tokens)
        return LLMResponse(
            role=request.role,
            parsed_json=parsed,
            raw_text=raw,
            token_usage=self.default_tokens,
        )


class PinnedGroqTransport(httpx.BaseTransport):
    """Count sends and fail closed if an SDK request leaves the pinned endpoint."""

    def __init__(self, delegate: httpx.BaseTransport) -> None:
        self.delegate = delegate
        self.attempts = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if (url.scheme != "https" or url.host != _GROQ_HOST or
                url.port not in (None, 443) or url.path != GROQ_COMPLETIONS_PATH or url.query):
            raise httpx.TransportError("The Groq destination is not allowed.")
        self.attempts += 1
        # Constant messages so delegate failure text never reaches SDK debug logs.
        try:
            return self.delegate.handle_request(request)
        except httpx.TimeoutException:
            raise httpx.TimeoutException("The Groq request timed out.") from None
        except Exception:
            raise httpx.TransportError("The Groq transport failed.") from None

    def close(self) -> None:
        self.delegate.close()


def _reject_sdk_env_overrides() -> None:
    """Fail closed when ambient SDK settings could redirect or decorate requests."""
    if any(name in os.environ for name in _SDK_OVERRIDE_ENV_VARS):
        raise GatewayError("Unsupported Groq transport configuration.")


def _is_strict_compatible(node: Any, *, root: bool = True) -> bool:
    """True when every object closes additionalProperties and requires all its properties."""
    if isinstance(node, list):
        return all(_is_strict_compatible(item, root=False) for item in node)
    if not isinstance(node, dict):
        return True
    types = node.get("type")
    types = types if isinstance(types, list) else [types]
    is_object = "object" in types or "properties" in node
    if root and not is_object:
        return False
    if is_object:
        properties = node.get("properties", {})
        if node.get("additionalProperties") is not False:
            return False
        if not set(properties).issubset(node.get("required", [])):
            return False
    return all(_is_strict_compatible(value, root=False) for value in node.values())


def _reported_usage(usage: Any) -> TokenUsage | None:
    """Provider usage when present and self-consistent; None (unknown) otherwise."""
    if usage is None:
        return None
    counts = tuple(getattr(usage, name, None) for name in ("prompt_tokens", "completion_tokens", "total_tokens"))
    if any(type(value) is not int or value < 0 for value in counts):
        return None
    prompt, completion, total = counts
    if prompt + completion != total:
        return None
    return TokenUsage(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total)


def _accepted_content(completion: Any) -> str:
    """Return the single stopped, non-refused, tool-free completion text or fail closed."""
    choices = getattr(completion, "choices", None) or []
    if len(choices) != 1:
        raise GatewaySchemaError("Provider returned an unexpected number of choices.")
    choice = choices[0]
    if getattr(choice, "finish_reason", None) != "stop":
        raise GatewaySchemaError("Provider completion was incomplete.")
    message = getattr(choice, "message", None)
    if getattr(message, "refusal", None):
        raise GatewaySchemaError("Provider completion was refused.")
    if getattr(message, "tool_calls", None):
        raise GatewaySchemaError("Provider completion contained tool calls.")
    content = getattr(message, "content", None)
    if not isinstance(content, str) or not content.strip():
        raise GatewaySchemaError("Provider completion was empty.")
    return content


class GroqLLMGateway:
    """Hardened Groq API gateway enforcing turn budgets and transport safety.

    ``client`` injection is TEST-ONLY: an injected client bypasses PinnedGroqTransport (endpoint pinning,
    DNS/TLS checks). It is refused while ``chatbot_live_groq_enabled`` is True unless the caller passes the
    explicit ``allow_test_client=True`` flag, which production code must never set.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
        allow_test_client: bool = False,
    ) -> None:
        self.settings = settings or get_settings()
        if client is not None and self.settings.chatbot_live_groq_enabled and not allow_test_client:
            raise GatewayError(
                "An injected client bypasses the pinned transport and is refused while live Groq is enabled."
            )
        self._client = client
        self._sleep = sleep
        self._delegate_transport = transport
        self._transport: PinnedGroqTransport | None = None
        self.max_retry_wait_seconds = 5.0

    @property
    def physical_attempts(self) -> int:
        """HTTP sends that passed the pinned transport (0 for an injected client)."""
        return self._transport.attempts if self._transport is not None else 0

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        key = self.settings.groq_api_key
        if key is None or not key.get_secret_value().strip():
            raise GatewayError("Groq API key is not configured.")
        _reject_sdk_env_overrides()
        from groq import Groq
        timeout = self.settings.chatbot_request_timeout_seconds
        delegate = self._delegate_transport or httpx.HTTPTransport(
            verify=True, trust_env=False, retries=0,
        )
        self._transport = PinnedGroqTransport(delegate)
        http_client = httpx.Client(
            transport=self._transport, verify=True, trust_env=False,
            follow_redirects=False, timeout=timeout,
        )
        self._client = Groq(
            api_key=key.get_secret_value(),
            base_url=GROQ_ENDPOINT,
            timeout=timeout,
            max_retries=0,
            http_client=http_client,
        )
        return self._client

    def generate(self, request: LLMRequest, turn_context: TurnContext) -> LLMResponse:
        if not self.settings.chatbot_live_groq_enabled:
            raise LiveGroqDisabledError(
                "Live Groq dispatch is disabled (CHATBOT_LIVE_GROQ_ENABLED=False). "
                "Use FakeLLMGateway for tests or local offline fallback."
            )
        _reject_sdk_env_overrides()

        from groq import APIConnectionError, APIStatusError, APITimeoutError, RateLimitError

        # Initial call enforces budget
        turn_context.record_call()

        client = self._get_client()
        model_id = self.settings.chatbot_model_id

        # Completion tokens boundary
        if request.max_completion_tokens is not None:
            max_tokens = request.max_completion_tokens
        elif request.role == "planner":
            max_tokens = self.settings.chatbot_planner_max_completion_tokens
        else:
            max_tokens = self.settings.chatbot_answer_max_completion_tokens

        call_kwargs: dict[str, Any] = {
            "model": model_id,
            "messages": list(request.messages),
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": f"chatbot_{request.role}_v1",
                    # Strict decoding only when the schema satisfies strict-mode rules;
                    # otherwise best-effort schema guidance (code validation still applies).
                    "strict": _is_strict_compatible(request.response_schema),
                    "schema": request.response_schema,
                },
            },
            "tool_choice": "none",
            "max_tokens": max_tokens,
        }
        if model_id.startswith("openai/gpt-oss"):
            # Reasoning tokens share max_tokens; high effort leaves no room for the JSON (CHAT-FIX-1).
            call_kwargs["reasoning_effort"] = self.settings.chatbot_reasoning_effort

        attempt = 0
        while True:
            attempt += 1
            try:
                completion = client.chat.completions.create(**call_kwargs)
                break
            except RateLimitError as exc:
                if attempt > 1:
                    raise GatewayTransportError("Rate limit exceeded on retry.") from None
                retry_header = exc.response.headers.get("Retry-After") if exc.response is not None else None
                wait = _parse_retry_after(retry_header, self.max_retry_wait_seconds)
                if wait is None:
                    raise GatewayTransportError("Rate limit exceeded; Retry-After exceeds threshold.") from None
                # Transport retry counts toward per-turn hard cap
                turn_context.record_transport_retry()
                self._sleep(wait)
            except APIStatusError as exc:
                status = exc.status_code if exc.status_code is not None else 500
                if status >= 500 and attempt == 1:
                    # Transport retry counts toward per-turn hard cap
                    turn_context.record_transport_retry()
                    self._sleep(1.0)
                else:
                    raise GatewayTransportError(f"Provider status error HTTP {status}.") from None
            except APITimeoutError:
                # Zero retries on timeout
                raise GatewayTransportError("Provider request timed out.") from None
            except APIConnectionError:
                # Zero retries on connection error
                raise GatewayTransportError("Provider connection failed.") from None
            except Exception as exc:
                raise GatewayTransportError("Unexpected provider failure.") from None

        # Charge known usage before any rejection so a refused completion still costs budget.
        reported = _reported_usage(getattr(completion, "usage", None))
        turn_context.record_usage(reported)

        content = _accepted_content(completion)
        try:
            parsed = json.loads(content)
        except Exception:
            raise GatewaySchemaError("Provider returned invalid JSON payload.") from None
        if not isinstance(parsed, dict):
            raise GatewaySchemaError("Provider returned invalid JSON payload.")

        return LLMResponse(
            role=request.role,
            parsed_json=parsed,
            raw_text=content,
            token_usage=reported or TokenUsage(prompt_tokens=0, completion_tokens=0, total_tokens=0),
        )
