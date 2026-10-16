"""Isolated, bounded Groq Chat Completions adapter for M8-B."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import time
from typing import Any, Callable

from groq import (
    APIConnectionError, APIStatusError, APITimeoutError, Groq, RateLimitError,
)
from pydantic import SecretStr

from supply_chain_analytics.ai.models import (
    EvidenceSnapshot, GenerationContractError, SafeErrorCode, TokenUsage,
    ValidatedInsight,
)
from supply_chain_analytics.ai.prompts import (
    RESPONSE_FORMAT, DiagnosticStage, EvidenceValidationError, FindingValidationReason,
    OutputValidationError,
    build_messages, validate_structured_response,
)


MODEL_ID = "openai/gpt-oss-20b"
REQUEST_TIMEOUT_SECONDS = 20.0
MAX_COMPLETION_TOKENS = 2048
MAX_RETRY_WAIT_SECONDS = 5.0


class MissingGroqKey(RuntimeError):
    """Provider credentials are absent; no generation should be claimed."""


class ProviderFailure(RuntimeError):
    """Sanitized provider outcome; never contains an SDK exception or body."""

    def __init__(
        self, code: SafeErrorCode, diagnostic_stage: DiagnosticStage | None = None,
        finding_reason: FindingValidationReason | None = None,
    ) -> None:
        self.code = code
        self.diagnostic_stage = diagnostic_stage
        self.finding_reason = (
            finding_reason if isinstance(finding_reason, FindingValidationReason) else None
        )
        super().__init__(code.value)


@dataclass(frozen=True, slots=True)
class ProviderResult:
    output: ValidatedInsight
    usage: TokenUsage | None


def _retry_after_seconds(header: str | None) -> float | None:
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
    if 0 <= wait <= MAX_RETRY_WAIT_SECONDS:
        return wait
    return None


class GroqProvider:
    def __init__(
        self, api_key: SecretStr | None, *, client: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        # This is the only M8-B boundary that unwraps the secret. No key or
        # exception body is logged, returned, or persisted.
        if not isinstance(api_key, SecretStr) or not api_key.get_secret_value().strip():
            raise MissingGroqKey("Groq API key is not configured")
        self._client = client if client is not None else Groq(
            api_key=api_key.get_secret_value(), timeout=REQUEST_TIMEOUT_SECONDS,
            max_retries=0,
        )
        self._sleep = sleep

    def generate(self, snapshot: EvidenceSnapshot) -> ProviderResult:
        try:
            messages = build_messages(snapshot, snapshot.associated_run_id)
        except EvidenceValidationError:
            raise ProviderFailure(
                SafeErrorCode.INVALID_OUTPUT, DiagnosticStage.PRE_REQUEST_EVIDENCE_INVALID,
            ) from None

        for attempt in range(2):
            try:
                response = self._client.chat.completions.create(
                    model=MODEL_ID,
                    messages=list(messages),
                    response_format=deepcopy(RESPONSE_FORMAT),
                    reasoning_effort="low",
                    max_completion_tokens=MAX_COMPLETION_TOKENS,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                    stream=False,
                    include_reasoning=False,
                    tool_choice="none",
                )
                break
            except RateLimitError as exc:
                wait = _retry_after_seconds(exc.response.headers.get("retry-after"))
                if attempt == 0 and wait is not None:
                    self._sleep(wait)
                    continue
                raise ProviderFailure(SafeErrorCode.RATE_LIMIT) from None
            except APITimeoutError:
                # The provider may have completed the request. Replaying it
                # could incur another call, so timeouts are never retried.
                raise ProviderFailure(SafeErrorCode.TIMEOUT) from None
            except APIConnectionError:
                # A disconnect can occur after submission; its outcome is
                # ambiguous and must not be replayed automatically.
                raise ProviderFailure(SafeErrorCode.PROVIDER_UNAVAILABLE) from None
            except APIStatusError as exc:
                if 500 <= exc.status_code < 600 and attempt == 0:
                    self._sleep(1.0)
                    continue
                code = (SafeErrorCode.AUTHENTICATION if exc.status_code in (401, 403)
                        else SafeErrorCode.PROVIDER_UNAVAILABLE if exc.status_code >= 500
                        else SafeErrorCode.PROVIDER_ERROR)
                raise ProviderFailure(code) from None
        else:
            raise ProviderFailure(SafeErrorCode.PROVIDER_ERROR)

        try:
            if len(response.choices) != 1:
                raise OutputValidationError(DiagnosticStage.UNEXPECTED_RESPONSE_SHAPE)
            choice = response.choices[0]
            message = choice.message
            if choice.finish_reason == "length":
                raise OutputValidationError(DiagnosticStage.TRUNCATED_RESPONSE)
            if getattr(message, "refusal", None):
                raise OutputValidationError(DiagnosticStage.REFUSAL)
            if getattr(message, "tool_calls", None):
                raise OutputValidationError(DiagnosticStage.UNEXPECTED_TOOL_CALL)
            if choice.finish_reason != "stop":
                raise OutputValidationError(DiagnosticStage.UNEXPECTED_RESPONSE_SHAPE)
            output = validate_structured_response(message.content, snapshot)
            raw_usage = getattr(response, "usage", None)
            if raw_usage is not None and any(
                type(getattr(raw_usage, name, None)) is not int
                for name in ("prompt_tokens", "completion_tokens", "total_tokens")
            ):
                raise OutputValidationError(DiagnosticStage.INVALID_USAGE)
            try:
                usage = None if raw_usage is None else TokenUsage(
                    raw_usage.prompt_tokens, raw_usage.completion_tokens,
                    raw_usage.total_tokens,
                )
            except GenerationContractError:
                raise OutputValidationError(DiagnosticStage.INVALID_USAGE) from None
            return ProviderResult(output, usage)
        except OutputValidationError as exc:
            raise ProviderFailure(SafeErrorCode.INVALID_OUTPUT, exc.stage, exc.reason) from None
        except (AttributeError, TypeError, ValueError, GenerationContractError):
            raise ProviderFailure(
                SafeErrorCode.INVALID_OUTPUT,
                DiagnosticStage.UNCLASSIFIED_VALIDATION_FAILURE,
            ) from None
