"""Guard: the gateway is the only chatbot code that talks to the groq SDK."""
from __future__ import annotations

import ast
from pathlib import Path

import supply_chain_analytics
from supply_chain_analytics import chatbot
from supply_chain_analytics.chatbot import interpreter
from supply_chain_analytics.chatbot.conversation import ConversationService
from supply_chain_analytics.chatbot.interpreter import LocalIntentInterpreter
from supply_chain_analytics.config.settings import get_settings
from supply_chain_analytics.dashboard import chat_adapter

PKG = Path(supply_chain_analytics.__file__).parent


def _groq_importers() -> set[str]:
    found: set[str] = set()
    for sub in ("chatbot", "dashboard"):
        for path in (PKG / sub).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module or ""]
                if any(n == "groq" or n.startswith("groq.") for n in names):
                    found.add(path.relative_to(PKG).as_posix())
    return found


def test_only_gateway_imports_groq_sdk():
    assert _groq_importers() == {"chatbot/gateway.py"}


def test_old_groq_interpreter_is_gone():
    assert not hasattr(interpreter, "GroqIntentInterpreter")
    assert not hasattr(chatbot, "GroqIntentInterpreter")
    assert "GroqIntentInterpreter" not in chatbot.__all__
    assert not hasattr(chat_adapter, "configured_conversation")


def test_disabled_live_dispatch_uses_local_interpreter(monkeypatch):
    monkeypatch.setenv("CHATBOT_LIVE_GROQ_ENABLED", "false")
    get_settings.cache_clear()
    try:
        service = chat_adapter.chat_conversation()
    finally:
        get_settings.cache_clear()
    assert isinstance(service, ConversationService)
    assert isinstance(service.interpreter, LocalIntentInterpreter)
