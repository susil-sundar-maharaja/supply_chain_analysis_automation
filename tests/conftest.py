"""Suite-wide safety for settings read from the operator's real .env.

- Tests never copy the bundled sample data into real inboxes (DEMO-M2).
- Tests never make live Groq calls because the operator enabled the chatbot in .env (CHAT-FIX-1).
"""
import pytest

from supply_chain_analytics.config.settings import get_settings


@pytest.fixture(autouse=True)
def _offline_and_unseeded_settings(monkeypatch):
    monkeypatch.setenv('SAMPLE_DATA_ON_FIRST_START', 'false')
    monkeypatch.setenv('CHATBOT_LIVE_GROQ_ENABLED', 'false')
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
