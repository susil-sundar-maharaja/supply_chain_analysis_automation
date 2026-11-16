"""Golden policy checks independent of database and provider for PRD §16.3."""
from dataclasses import replace
from datetime import date
from decimal import Decimal

from supply_chain_analytics.chatbot.carrier_comparison import CarrierMeasure, POLICY_VERSION
from supply_chain_analytics.chatbot.carrier_recommendation import CarrierRankEntry, Recommendation, recommend


def sample(carrier, key, value):
    return CarrierMeasure(
        evidence_id=f'carrier:{carrier}:{key}',
        policy_version=POLICY_VERSION,
        carrier_id=carrier,
        key=key,
        raw=value,
        standardized=value,
        numerator=Decimal(100),
        denominator=Decimal(10),
        eligible=10,
        candidate=10,
        common_eligible=10,
        common_candidate=10,
        common_coverage=Decimal(1),
        completeness=Decimal(1),
        excluded=0,
        date_unscoped=0,
        mixed_lines=0,
        mixed_unscoped_lines=0,
        mixed_share=Decimal(0),
        unit='unit',
        date_basis='date',
        origin='Pune',
        destination='Mumbai',
        earliest_date=date(2026, 1, 1),
        latest_date=date(2026, 1, 10),
        is_stale=False,
    )


def test_priority_tradeoff_currency_and_ties():
    measures = tuple(sample(c, k, v) for c, vals in {
        'A': {'freight_cost_per_kg': Decimal(4), 'average_transit_time': Decimal(12), 'otif_pct': Decimal(90)},
        'B': {'freight_cost_per_kg': Decimal(6), 'average_transit_time': Decimal(8), 'otif_pct': Decimal(95)},
    }.items() for k, v in vals.items())

    # PRD §16.3: Freight total is treated as inclusive price; cost per kg is primary and does not require currency confirmation
    cost_rec = recommend(measures, 'cost')
    assert cost_rec.status == 'RECOMMENDED'
    assert cost_rec.carriers == ('A',)
    assert len(cost_rec.rankings['cost']) == 2
    assert cost_rec.rankings['cost'][0].carrier_id == 'A'
    assert cost_rec.rankings['cost'][1].carrier_id == 'B'

    assert recommend(measures, 'speed').carriers == ('B',)
    assert recommend(measures, 'reliability').carriers == ('B',)
    assert recommend(measures, 'balanced').status == 'PARETO_TRADEOFF'

    # Tie on cost
    tied = tuple(replace(m, raw=Decimal(5), standardized=Decimal(5)) if m.key == 'freight_cost_per_kg' else m for m in measures)
    assert recommend(tied, 'cost').status == 'TIE'
    assert set(recommend(tied, 'cost').carriers) == {'A', 'B'}


def test_coverage_gate_removed_and_recency_stale_warning():
    # PRD §16.3: 70% coverage floor removed as quality gate; recency is the quality gate.
    measures = (replace(sample('A', 'average_transit_time', Decimal(8)), is_stale=True),
                sample('B', 'average_transit_time', Decimal(10)))
    rec = recommend(measures, 'speed')
    assert rec.status == 'RECOMMENDED'
    assert rec.carriers == ('A',)
    assert any('STALE_RATE_WARNING' in w for w in rec.warnings)


def test_reliability_uses_on_time_only_after_otif_tie():
    measures = tuple(sample(c, k, v) for c, vals in {
        'A': {'otif_pct': Decimal(95), 'on_time_delivery_pct': Decimal(96)},
        'B': {'otif_pct': Decimal(95), 'on_time_delivery_pct': Decimal(98)},
    }.items() for k, v in vals.items())

    # Tied on OTIF (95%), Carrier B wins on-time tie-break (98% vs 96%)
    assert recommend(measures, 'reliability').carriers == ('B',)

    # When on-time tie-breaker is unavailable, tied carriers yield TIE status
    no_ontime = tuple(m for m in measures if m.key != 'on_time_delivery_pct')
    assert recommend(no_ontime, 'reliability').status == 'TIE'
    assert set(recommend(no_ontime, 'reliability').carriers) == {'A', 'B'}
