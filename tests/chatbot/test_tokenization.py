"""Unit tests for entity name tokenization and leak detection (PRD §16.4, §16.5).

PRD §16.4:
"A local pre-pass tokenizes catalog-matched customer/carrier names before any LLM call;
these names never reach the LLM. Unmatched mentions are scrubbed of secrets/PII and
sent as-is, and the Planner asks for clarification."
PRD §16.5:
"An unknown token or a real name in LLM output is rejected as a leak."
"""
from __future__ import annotations

import pytest

from supply_chain_analytics.chatbot.tokenization import (
    EntityLeakError,
    TokenCatalog,
    assert_no_entity_leak,
    detokenize_text,
    tokenize_entities,
)


def test_token_catalog_bidirectional_mapping():
    catalog = TokenCatalog()
    cust_token = catalog.register_customer("C-001", "Acme Corporation")
    carr_token = catalog.register_carrier("CAR-99", "FastFreight Logistics")

    assert cust_token.startswith("CUST_")
    assert carr_token.startswith("CARR_")

    assert catalog.get_name(cust_token) == "Acme Corporation"
    assert catalog.get_id(cust_token) == "C-001"
    assert catalog.get_name(carr_token) == "FastFreight Logistics"
    assert catalog.get_id(carr_token) == "CAR-99"

    # Repeated registration returns existing token
    assert catalog.register_customer("C-001", "Acme Corporation") == cust_token


def test_tokenize_entities_replaces_names_with_tokens():
    catalog = TokenCatalog()
    customers = {"C-001": "Acme Corporation", "C-002": "Beta Industries"}
    carriers = {"CAR-10": "Apex Transit", "CAR-20": "Blue Dart Express"}

    question = "What is OTIF for Acme Corporation using Apex Transit over the last 3 months?"
    tokenized = tokenize_entities(
        question,
        catalog=catalog,
        known_customers=customers,
        known_carriers=carriers,
    )

    assert "Acme Corporation" not in tokenized
    assert "Apex Transit" not in tokenized
    assert "CUST_" in tokenized
    assert "CARR_" in tokenized
    assert "What is OTIF for CUST_1 using CARR_1 over the last 3 months?" == tokenized


def test_tokenize_entities_handles_case_insensitive_matching():
    catalog = TokenCatalog()
    customers = {"C-001": "Acme Corporation"}
    carriers = {"CAR-10": "Apex Transit"}

    question = "show me acme corporation and apex transit performance"
    tokenized = tokenize_entities(
        question,
        catalog=catalog,
        known_customers=customers,
        known_carriers=carriers,
    )

    assert "acme corporation" not in tokenized.casefold()
    assert "apex transit" not in tokenized.casefold()
    assert "CUST_1" in tokenized
    assert "CARR_1" in tokenized


def test_tokenize_entities_scrubs_common_secrets_and_pii():
    catalog = TokenCatalog()
    question = "My key is sk-1234567890abcdef and email is user@example.com for Acme Corp"
    tokenized = tokenize_entities(
        question,
        catalog=catalog,
        known_customers={"C-01": "Acme Corp"},
        known_carriers={},
    )
    assert "sk-1234567890abcdef" not in tokenized
    assert "user@example.com" not in tokenized
    assert "CUST_1" in tokenized


def test_assert_no_entity_leak_detects_real_name_in_text():
    catalog = TokenCatalog()
    catalog.register_customer("C-01", "Acme Corp")
    catalog.register_carrier("CAR-01", "FastFreight")

    # Safe text passes
    assert_no_entity_leak("Results for CUST_1 and CARR_1", catalog)

    # Text containing real customer name fails
    with pytest.raises(EntityLeakError, match="Real entity name leaked"):
        assert_no_entity_leak("Results for Acme Corp", catalog)

    # Text containing real carrier name fails
    with pytest.raises(EntityLeakError, match="Real entity name leaked"):
        assert_no_entity_leak("Carrier FastFreight exceeded transit time", catalog)


def test_detokenize_text_restores_original_names():
    catalog = TokenCatalog()
    c_tok = catalog.register_customer("C-01", "Acme Corp")
    cr_tok = catalog.register_carrier("CAR-01", "FastFreight")

    rendered = f"Recommendation for {c_tok} prioritized {cr_tok} as fastest."
    restored = detokenize_text(rendered, catalog)

    assert restored == "Recommendation for Acme Corp prioritized FastFreight as fastest."
