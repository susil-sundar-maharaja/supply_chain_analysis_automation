"""Tests for AGENT-M2 chatbot settings and range validations."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from supply_chain_analytics.config.settings import Settings


def test_chatbot_settings_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.chatbot_live_groq_enabled is False
    assert settings.chatbot_model_id == "openai/gpt-oss-20b"
    assert settings.chatbot_request_timeout_seconds == 20.0
    assert settings.chatbot_max_llm_calls_per_turn == 6
    assert settings.chatbot_max_plan_steps == 5
    assert settings.chatbot_max_tool_steps_per_turn == 8
    assert settings.chatbot_max_question_length == 500
    assert settings.chatbot_max_evidence_bytes == 16_384
    assert settings.chatbot_max_groups_per_tool == 20
    assert settings.chatbot_planner_max_completion_tokens == 512
    assert settings.chatbot_answer_max_completion_tokens == 1024
    assert settings.chatbot_plan_retry_budget == 2
    assert settings.chatbot_answer_retry_budget == 2
    assert settings.chatbot_carrier_stale_months == 6


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("chatbot_max_llm_calls_per_turn", 0),
        ("chatbot_max_llm_calls_per_turn", 21),
        ("chatbot_max_plan_steps", 0),
        ("chatbot_max_plan_steps", 11),
        ("chatbot_max_tool_steps_per_turn", 0),
        ("chatbot_max_tool_steps_per_turn", 25),
        ("chatbot_max_question_length", 20),
        ("chatbot_max_question_length", 3000),
        ("chatbot_max_evidence_bytes", 500),
        ("chatbot_max_evidence_bytes", 100_000),
        ("chatbot_max_groups_per_tool", 0),
        ("chatbot_max_groups_per_tool", 150),
        ("chatbot_planner_max_completion_tokens", 32),
        ("chatbot_planner_max_completion_tokens", 4096),
        ("chatbot_answer_max_completion_tokens", 32),
        ("chatbot_answer_max_completion_tokens", 8192),
        ("chatbot_request_timeout_seconds", 2.0),
        ("chatbot_request_timeout_seconds", 200.0),
        ("chatbot_plan_retry_budget", -1),
        ("chatbot_plan_retry_budget", 10),
        ("chatbot_answer_retry_budget", -1),
        ("chatbot_answer_retry_budget", 10),
        ("chatbot_carrier_stale_months", 0),
        ("chatbot_carrier_stale_months", 48),
    ],
)
def test_chatbot_settings_range_validation(field: str, invalid_value: object) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: invalid_value})


def test_chatbot_settings_valid_custom_overrides() -> None:
    settings = Settings(
        _env_file=None,
        chatbot_max_llm_calls_per_turn=5,
        chatbot_max_plan_steps=4,
        chatbot_max_tool_steps_per_turn=7,
        chatbot_max_question_length=400,
        chatbot_max_evidence_bytes=8_192,
        chatbot_max_groups_per_tool=15,
        chatbot_planner_max_completion_tokens=256,
        chatbot_answer_max_completion_tokens=512,
        chatbot_request_timeout_seconds=15.0,
        chatbot_plan_retry_budget=1,
        chatbot_answer_retry_budget=1,
        chatbot_carrier_stale_months=12,
    )
    assert settings.chatbot_max_llm_calls_per_turn == 5
    assert settings.chatbot_max_plan_steps == 4
    assert settings.chatbot_max_tool_steps_per_turn == 7
    assert settings.chatbot_max_question_length == 400
    assert settings.chatbot_max_evidence_bytes == 8_192
    assert settings.chatbot_max_groups_per_tool == 15
    assert settings.chatbot_planner_max_completion_tokens == 256
    assert settings.chatbot_answer_max_completion_tokens == 512
    assert settings.chatbot_request_timeout_seconds == 15.0
    assert settings.chatbot_plan_retry_budget == 1
    assert settings.chatbot_answer_retry_budget == 1
    assert settings.chatbot_carrier_stale_months == 12


# AGENT-FIX-P1B N2: PRD hard caps are the settings upper bounds.
_PRD_HARD_CAPS = [
    ("chatbot_request_timeout_seconds", 20.0, 20.5),
    ("chatbot_max_llm_calls_per_turn", 6, 7),
    ("chatbot_max_plan_steps", 5, 6),
    ("chatbot_max_tool_steps_per_turn", 8, 9),
    ("chatbot_plan_retry_budget", 2, 3),
    ("chatbot_answer_retry_budget", 2, 3),
    ("chatbot_planner_max_completion_tokens", 512, 513),
    ("chatbot_answer_max_completion_tokens", 1024, 1025),
]


@pytest.mark.parametrize(("field", "cap", "over_cap"), _PRD_HARD_CAPS)
def test_chatbot_setting_rejects_value_above_prd_hard_cap(field: str, cap: object, over_cap: object) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{field: over_cap})


@pytest.mark.parametrize(("field", "cap", "over_cap"), _PRD_HARD_CAPS)
def test_chatbot_setting_accepts_prd_hard_cap_value(field: str, cap: object, over_cap: object) -> None:
    assert getattr(Settings(_env_file=None, **{field: cap}), field) == cap
