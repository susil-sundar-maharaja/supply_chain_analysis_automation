"""AGENT-FIX-P2D slice 10 (g / P2-03): no raw customer/carrier IDs in the Answer prompt (DESIGN.md item g, G1)."""
from __future__ import annotations

from datetime import date

from supply_chain_analytics.chatbot.answer import AnswerGenerationRequest, AnswerGenerator
from supply_chain_analytics.chatbot.evidence import EvidenceStore
from supply_chain_analytics.chatbot.gateway import FakeLLMGateway, TurnContext
from supply_chain_analytics.chatbot.tokenization import TokenCatalog
from supply_chain_analytics.config.settings import Settings
from tests.chatbot.test_agent_fix_p2b import _TURN, _rec
from tests.chatbot.test_engine import permanent_db, offline, tmp_path  # noqa: F401
from tests.chatbot.test_harness import _customer_request, _scope_harness, _trend_plan, test_env  # noqa: F401
from tests.sqlite_poc.test_kpi import kpi_database  # noqa: F401
from tests.sqlite_storage.test_processing import context  # noqa: F401


def _catalog():
    catalog = TokenCatalog()
    catalog.register_customer("C-RAW-9", "Gamma Industries")
    catalog.register_carrier("car-777", "Swift Freight")
    catalog.register_carrier("car-888", "Blue Haul")
    return catalog


def _ctx(records, catalog=None):
    return EvidenceStore(records=tuple(records)).format_for_context(catalog if catalog is not None else _catalog())


def test_context_tokenizes_customer_filter():
    text = _ctx([_rec("E1", filters={"customer": "C-RAW-9"})])
    assert "customer=CUST_1" in text and "C-RAW-9" not in text


def test_context_tokenizes_carriers_list_filter():
    text = _ctx([_rec("E1", filters={"carriers": ["car-777", "car-888"]})])
    assert "CARR_1" in text and "CARR_2" in text
    assert "car-777" not in text and "car-888" not in text


def test_context_tokenizes_carrier_ranking_value():
    rec = _rec("E1", source_tool="recommend_carrier", metric_name="Carrier Ranking: cost #1", value="car-777",
               unit="", evidence_kind="CARRIER_RANKING")
    text = _ctx([rec])
    assert "= CARR_1" in text and "car-777" not in text


def test_context_tokenizes_catalogued_customer_dimension_value():
    text = _ctx([_rec("E1", source_tool="kpi_breakdown", dimension="customer", dimension_value="C-RAW-9")])
    assert "(customer: CUST_1)" in text and "C-RAW-9" not in text


def test_context_redacts_uncatalogued_customer_breakdown_rows():
    rows = [_rec(f"E{i}", source_tool="customer_delay_ranking", dimension="customer", dimension_value=f"C004{i}")
            for i in (2, 3)]
    text = _ctx(rows)
    assert "C0042" not in text and "C0043" not in text and "<redacted>" in text
    assert "[E2]" in text and "[E3]" in text


def test_context_redacts_uncatalogued_carrier_dimension_value():
    text = _ctx([_rec("E1", source_tool="carrier_metrics", dimension="carrier", dimension_value="car-999")])
    assert "car-999" not in text and "<redacted>" in text


def test_context_without_catalog_redacts_entities():
    text = EvidenceStore(records=(_rec("E1", filters={"customer": "C-RAW-9"}),)).format_for_context()
    assert "C-RAW-9" not in text


def test_context_redacts_supplier_dimension_and_omits_query_text():
    rec = _rec("E1", source_tool="kpi_breakdown", dimension="supplier", dimension_value="Acme Supplies",
               filters={"query_text": "secret lookup text", "kpi_key": "otif_pct"})
    text = _ctx([rec])
    assert "Acme Supplies" not in text and "secret lookup text" not in text and "kpi_key=otif_pct" in text


def test_every_registry_argument_is_prompt_classified():
    from supply_chain_analytics.chatbot import evidence as ev
    from supply_chain_analytics.chatbot.tool_capabilities import ENTITY_ARGUMENTS, TOOL_ARGUMENT_NAMES
    classified = set(ENTITY_ARGUMENTS) | ev._PROMPT_CATEGORICAL_FILTER_KEYS | ev._PROMPT_OMITTED_FILTER_KEYS
    used = set().union(*TOOL_ARGUMENT_NAMES.values())
    assert used <= classified


def test_every_breakdown_dimension_is_prompt_classified():
    from supply_chain_analytics.chatbot import evidence as ev
    from supply_chain_analytics.kpi.models import BreakdownDimension
    sets = (ev._TOKENIZED_DIMENSIONS, ev._RAW_DIMENSIONS, ev._REDACTED_DIMENSIONS)
    values = {d.value for d in BreakdownDimension}
    assert set().union(*sets) == values
    assert sum(len(s) for s in sets) == len(values)


def test_context_line_with_catalog_name_or_id_in_an_entity_field_is_redacted():
    # Advisor P2-02: the safety net scans entity-bearing fields only (value, dimension value, filter values),
    # no longer the metric name; the evidence ID stays citable.
    text = _ctx([
        _rec("E1", metric_name="OTIF", source_tool="kpi_breakdown", dimension="plant", dimension_value="Gamma Industries"),
        _rec("E2", metric_name="Freight", filters={"plant_id": "car-777"}),
    ])
    assert "Gamma Industries" not in text and "car-777" not in text
    assert "[E1]" in text and "[E2]" in text


def test_context_does_not_mutate_catalog():
    catalog = _catalog()
    before = catalog.all_tokens()
    _ctx([_rec("E1", filters={"customer": "unknown-1", "carriers": ["unknown-2"]})], catalog)
    assert catalog.all_tokens() == before


def test_context_keeps_categorical_values_raw():
    rec = _rec("E1", source_tool="kpi_breakdown", dimension="plant", dimension_value="PL-North",
               period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
               filters={"plant_id": "PL-North", "origin": "Pune", "kpi_key": "otif_pct", "start_date": "2026-01-01"})
    text = _ctx([rec])
    for raw in ("(plant: PL-North)", "plant_id=PL-North", "origin=Pune", "kpi_key=otif_pct", "start_date=2026-01-01",
                "2026-01-01 to 2026-01-31"):
        assert raw in text


def test_answer_prompt_has_no_raw_customer_or_carrier_ids():
    store = EvidenceStore(records=(
        _rec("E1", filters={"customer": "C-RAW-9", "carriers": ["car-777"]}),))
    gateway = FakeLLMGateway()
    gateway.queue_response({"statements": [{"statement_code": "KPI_VALUE", "evidence_ids": ["E1"]}]})
    AnswerGenerator(gateway, Settings(_env_file=None)).generate(AnswerGenerationRequest(
        user_question="OTIF?", evidence_store=store, token_catalog=_catalog(), turn_context=TurnContext(turn_id=_TURN)))
    prompt = "\n".join(str(m) for m in gateway.history[0][0].messages)
    assert "C-RAW-9" not in prompt and "car-777" not in prompt
    assert "CUST_1" in prompt and "CARR_1" in prompt


def test_harness_answer_prompt_uses_customer_token(test_env):
    harness, _seen = _scope_harness(test_env, _trend_plan())
    resp = harness.run_turn(_customer_request("turn-p2d-s10"))
    assert resp.is_success is True, resp.rendered_text
    answer_prompt = "\n".join(str(m) for m in harness.gateway.history[1][0].messages)
    assert "customer=CUST_1" in answer_prompt and "customer=C1" not in answer_prompt


def test_mentions_catalog_entity_whole_word_and_ignores_dates():
    from supply_chain_analytics.chatbot.tokenization import mentions_catalog_entity
    catalog = _catalog()
    assert catalog.get_customer_token("C-RAW-9") == "CUST_1" and catalog.get_customer_token("zzz") is None
    assert mentions_catalog_entity("total for car-777 today", catalog) is True
    assert mentions_catalog_entity("by GAMMA industries", catalog) is True
    assert mentions_catalog_entity("car-7778 and CUST_1 on 2026-01-01", catalog) is False
