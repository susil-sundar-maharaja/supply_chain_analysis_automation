"""UI boundary for session-only chatbot turns."""
from __future__ import annotations

from supply_chain_analytics.chatbot.conversation import ConversationService
from supply_chain_analytics.chatbot.engine import ReadOnlyAnalyticsEngine
from supply_chain_analytics.chatbot.gateway import GroqLLMGateway
import logging

from supply_chain_analytics.chatbot.audit import AuditSinkError, JsonlAuditSink
from supply_chain_analytics.chatbot.harness import AUDIT_UNAVAILABLE_MESSAGE, ChatbotHarness
from supply_chain_analytics.chatbot.harness_conversation import HarnessConversationService
from supply_chain_analytics.chatbot.interpreter import (
    InterpretationError,
    LocalIntentInterpreter,
)
from supply_chain_analytics.config.settings import get_settings
from supply_chain_analytics.dashboard.sqlite_backend import configured_store


logger = logging.getLogger(__name__)
_SESSION_SERVICE_KEY = "chatbot_conversation_service"


def configured_harness() -> ChatbotHarness:
    """Build the runtime LangGraph agent harness after the explicit default-off gate."""
    settings = get_settings()
    if not settings.chatbot_live_groq_enabled:
        raise InterpretationError("Conversational provider dispatch is disabled.")
    if not settings.groq_api_key or not settings.groq_api_key.get_secret_value().strip():
        raise InterpretationError("Conversational interpretation needs a configured Groq key.")
    audit_sink = None
    if getattr(settings, "chatbot_audit_log_enabled", False):
        try:
            audit_sink = JsonlAuditSink(settings.chatbot_audit_log_path, max_bytes=settings.chatbot_audit_max_bytes)
        except (AuditSinkError, OSError) as exc:
            # Fail closed before any provider call; class name only, never the path.
            logger.error("Chat audit log unavailable: %s", type(exc).__name__)
            raise InterpretationError(AUDIT_UNAVAILABLE_MESSAGE) from None
    engine = ReadOnlyAnalyticsEngine(configured_store())
    gateway = GroqLLMGateway(settings=settings)
    return ChatbotHarness(engine=engine, gateway=gateway, settings=settings, audit_sink=audit_sink)


def chat_conversation() -> ConversationService | HarnessConversationService:
    """Keep local chat when disabled; use the LangGraph harness only when live dispatch is enabled."""
    settings = get_settings()
    if not settings.chatbot_live_groq_enabled:
        return local_question_conversation()
    return HarnessConversationService(
        configured_harness(),
        max_turns=settings.chatbot_max_turns,
        token_budget=settings.chatbot_session_token_budget,
    )


def session_conversation(state) -> ConversationService | HarnessConversationService:
    """Reuse one conversation service per Streamlit session; rebuild when the live-gate flag changes.

    The store opens and closes a SQLite connection per read transaction, so the cached service holds
    no connection and is safe to keep across reruns.
    """
    live = live_dispatch_enabled()
    cached = state.get(_SESSION_SERVICE_KEY)
    if cached is not None and cached[0] == live:
        return cached[1]
    service = chat_conversation()
    state[_SESSION_SERVICE_KEY] = (live, service)
    return service


def live_dispatch_enabled() -> bool:
    """Expose the gate state for truthful dashboard disclosure."""
    return get_settings().chatbot_live_groq_enabled


def local_question_conversation() -> ConversationService:
    """Use the same safe grammar without provider access or a Groq key."""
    settings = get_settings()
    engine = ReadOnlyAnalyticsEngine(configured_store())
    return ConversationService(engine, LocalIntentInterpreter(engine),
        max_turns=settings.chatbot_max_turns, token_budget=settings.chatbot_session_token_budget)


def local_conversation() -> ConversationService:
    """Construct a deterministic-only service without creating a Groq client."""
    settings = get_settings()
    return ConversationService(ReadOnlyAnalyticsEngine(configured_store()),
        interpreter=None, max_turns=settings.chatbot_max_turns,
        token_budget=settings.chatbot_session_token_budget)
