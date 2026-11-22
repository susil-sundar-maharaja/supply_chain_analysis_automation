"""Versioned, customer-and-route-scoped carrier cohorts over one borrowed read snapshot.

Implements PRD §16.3 carrier recommendation rules:
- Comparison group: customer + route (origin to destination) + carrier.
- Primary metric: cost per kg = freight_cost ÷ total shipped kilograms (ratio of sums).
- Basis and recency: latest 10 shipments per group with date range shown.
  Fewer than 10 means use all available and state count.
- Recency gate: if latest shipment is older than 6 months (configurable), show stale-rate warning.
- Carrier with zero shipments for customer + route is omitted from comparison.
- With one carrier in the group, show its rate without a ranking.
- Top three carriers for cost, speed, and OTIF, each with evidence IDs.
- Removed old M3 gates: minimum 30 shipments, 70% coverage floor, and strata standardization.
- When vehicle types differ, show cautionary note that comparison may not be like-for-like.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import hashlib
import json
import sqlite3
from typing import Sequence

from supply_chain_analytics import sqlite_poc_kpi as kpi
from supply_chain_analytics.chatbot.periods import shift_months
from supply_chain_analytics.kpi.metadata import META

POLICY_VERSION = "carrier-prd16.3-v1"
DEFAULT_STALE_MONTHS = 6
METRICS = (
    "freight_cost_per_kg",
    "average_transit_time",
    "otif_pct",
    "on_time_delivery_pct",
    "in_full_pct",
)


@dataclass(frozen=True, slots=True)
class CarrierMeasure:
    """Deterministic, verifiable performance measure for a carrier on a customer route."""

    evidence_id: str
    policy_version: str
    carrier_id: str
    key: str
    raw: Decimal | None
    standardized: Decimal | None
    numerator: Decimal
    denominator: Decimal
    eligible: int
    candidate: int
    common_eligible: int = 0
    common_candidate: int = 0
    common_coverage: Decimal = Decimal(1)
    completeness: Decimal = Decimal(1)
    excluded: int = 0
    date_unscoped: int = 0
    mixed_lines: int = 0
    mixed_unscoped_lines: int = 0
    mixed_share: Decimal = Decimal(0)
    unit: str = ""
    date_basis: str = ""
    origin: str = ""
    destination: str = ""
    earliest_date: date | None = None
    latest_date: date | None = None
    is_stale: bool = False
    vehicle_types: tuple[str, ...] = ()
    estimated_total: Decimal | None = None


def _evidence_id(
    customer: str,
    carrier: str,
    key: str,
    origin: str,
    destination: str,
    earliest_date: date | None,
    latest_date: date | None,
    eligible: int,
    raw_val: Decimal | None,
) -> str:
    payload = json.dumps(
        (
            POLICY_VERSION,
            customer,
            carrier,
            key,
            origin,
            destination,
            earliest_date.isoformat() if earliest_date else "",
            latest_date.isoformat() if latest_date else "",
            eligible,
            str(raw_val) if raw_val is not None else "None",
        ),
        separators=(",", ":"),
    )
    return "carrier:" + hashlib.sha256(payload.encode()).hexdigest()[:20]


def compare(
    db: sqlite3.Connection,
    customer_id: str,
    carrier_ids: Sequence[str] | None = None,
    start: date | None = None,
    end: date | None = None,
    *,
    origin: str | None = None,
    destination: str | None = None,
    category: str | None = None,
    as_of_date: date | None = None,
    stale_months: int = DEFAULT_STALE_MONTHS,
    quantity: Decimal | None = None,
) -> tuple[CarrierMeasure, ...]:
    """Evaluate carrier performance on customer + route using latest up to 10 shipments.

    PRD §16.3: Rates of one carrier for other customers or routes are never mixed in.
    A carrier with zero shipments for customer + route is left out of the comparison.
    """
    if not customer_id:
        raise ValueError("customer_id is required for carrier comparison")

    # 1. Resolve Route: origin and destination
    if origin is None or destination is None:
        route_cursor = db.execute(
            """SELECT DISTINCT s.origin, s.destination
               FROM shipments AS s
               JOIN order_lines AS ol ON ol.order_line_id = s.order_line_id
               JOIN orders AS o ON o.order_id = ol.order_id
               WHERE o.customer_id = ? AND s.origin IS NOT NULL AND s.destination IS NOT NULL""",
            (customer_id,),
        )
        routes = route_cursor.fetchall()
        route_cursor.close()
        if len(routes) == 1:
            origin = routes[0]["origin"]
            destination = routes[0]["destination"]
        elif len(routes) > 1:
            route_strs = [f"{r['origin']} -> {r['destination']}" for r in routes]
            raise ValueError(
                f"Customer '{customer_id}' has multiple routes ({', '.join(route_strs)}). "
                "Please specify route origin and destination."
            )
        else:
            return ()

    # 2. Determine Carriers serving this customer + route
    if carrier_ids:
        candidate_carriers = tuple(dict.fromkeys(carrier_ids))
    else:
        carr_cursor = db.execute(
            """SELECT DISTINCT s.carrier_id
               FROM shipments AS s
               JOIN order_lines AS ol ON ol.order_line_id = s.order_line_id
               JOIN orders AS o ON o.order_id = ol.order_id
               WHERE o.customer_id = ? AND s.origin = ? AND s.destination = ?""",
            (customer_id, origin, destination),
        )
        candidate_carriers = tuple(r["carrier_id"] for r in carr_cursor.fetchall())
        carr_cursor.close()

    if not candidate_carriers:
        return ()

    # 3. Resolve Reference as-of date for recency check
    ref_date = as_of_date or end or date.today()
    stale_cutoff = shift_months(ref_date, -stale_months)

    measures: list[CarrierMeasure] = []

    # 4. For each carrier, query latest up to 10 shipments on customer + route
    for cid in candidate_carriers:
        query = """SELECT s.shipment_id, s.carrier_id, s.origin, s.destination,
                          s.pickup_date, s.actual_delivery_date, s.promised_delivery_date,
                          s.freight_cost, s.shipped_quantity, s.delivered_quantity, ol.unit_weight_kg,
                          s.transit_time_hours, s.otif_flag, s.on_time_flag, s.in_full_flag,
                          v.vehicle_type
                   FROM shipments AS s
                   JOIN order_lines AS ol ON ol.order_line_id = s.order_line_id
                   JOIN orders AS o ON o.order_id = ol.order_id
                   LEFT JOIN vehicles AS v ON v.vehicle_id = s.vehicle_id
                   WHERE o.customer_id = ? AND s.origin = ? AND s.destination = ? AND s.carrier_id = ?
                     AND s.pickup_date IS NOT NULL"""
        params: list[object] = [customer_id, origin, destination, cid]

        if start is not None and end is not None:
            query += " AND s.pickup_date BETWEEN ? AND ?"
            params.extend([start.isoformat(), end.isoformat()])

        query += " ORDER BY s.pickup_date DESC, s.shipment_id DESC LIMIT 10"

        cursor = db.execute(query, params)
        rows = cursor.fetchall()
        cursor.close()

        # PRD §16.3: A carrier with zero shipments for the customer + route has no evidence
        # and is simply left out of the comparison (no estimate, no mention in ranking).
        if not rows:
            continue

        shipment_count = len(rows)
        dates = [date.fromisoformat(r["pickup_date"]) for r in rows if r["pickup_date"]]
        earliest_d = min(dates) if dates else None
        latest_d = max(dates) if dates else None
        is_stale = bool(latest_d and latest_d < stale_cutoff)

        v_types = tuple(sorted({r["vehicle_type"] or "<missing>" for r in rows}))

        # A. Freight Cost per kg (ratio of sums)
        cost_sum = Decimal(0)
        kg_sum = Decimal(0)
        cost_eligible = 0
        for r in rows:
            scaled_cost = kpi._scaled(r, "shipments", "freight_cost")
            scaled_weight = kpi._scaled(r, "order_lines", "unit_weight_kg")
            qty = r["shipped_quantity"]
            if scaled_cost is not None and scaled_weight is not None and scaled_weight > 0 and qty > 0:
                cost_sum += scaled_cost
                kg_sum += qty * scaled_weight
                cost_eligible += 1

        cost_per_kg = (cost_sum / kg_sum) if (cost_eligible > 0 and kg_sum > 0) else None
        est_total = (cost_per_kg * quantity) if (cost_per_kg is not None and quantity is not None) else None

        cost_ev_id = _evidence_id(
            customer_id, cid, "freight_cost_per_kg", origin, destination, earliest_d, latest_d, cost_eligible, cost_per_kg
        )
        measures.append(
            CarrierMeasure(
                evidence_id=cost_ev_id,
                policy_version=POLICY_VERSION,
                carrier_id=cid,
                key="freight_cost_per_kg",
                raw=cost_per_kg,
                standardized=cost_per_kg,
                numerator=cost_sum,
                denominator=kg_sum,
                eligible=cost_eligible,
                candidate=shipment_count,
                common_eligible=cost_eligible,
                common_candidate=shipment_count,
                common_coverage=Decimal(1),
                completeness=Decimal(1),
                excluded=shipment_count - cost_eligible,
                unit="currency/kg",
                date_basis="pickup_date",
                origin=origin,
                destination=destination,
                earliest_date=earliest_d,
                latest_date=latest_d,
                is_stale=is_stale,
                vehicle_types=v_types,
                estimated_total=est_total,
            )
        )

        # B. Average Transit Time (Speed)
        transit_sum = Decimal(0)
        transit_eligible = 0
        for r in rows:
            transit_hours = kpi._scaled(r, "shipments", "transit_time_hours")  # Stored x100 (CHAT-FIX-1).
            if transit_hours is not None:
                transit_sum += transit_hours
                transit_eligible += 1

        avg_transit = (transit_sum / Decimal(transit_eligible)) if transit_eligible > 0 else None
        speed_ev_id = _evidence_id(
            customer_id, cid, "average_transit_time", origin, destination, earliest_d, latest_d, transit_eligible, avg_transit
        )
        measures.append(
            CarrierMeasure(
                evidence_id=speed_ev_id,
                policy_version=POLICY_VERSION,
                carrier_id=cid,
                key="average_transit_time",
                raw=avg_transit,
                standardized=avg_transit,
                numerator=transit_sum,
                denominator=Decimal(transit_eligible),
                eligible=transit_eligible,
                candidate=shipment_count,
                common_eligible=transit_eligible,
                common_candidate=shipment_count,
                common_coverage=Decimal(1),
                completeness=Decimal(1),
                excluded=shipment_count - transit_eligible,
                unit="hours",
                date_basis="actual_delivery_date",
                origin=origin,
                destination=destination,
                earliest_date=earliest_d,
                latest_date=latest_d,
                is_stale=is_stale,
                vehicle_types=v_types,
            )
        )

        # C. OTIF, On-Time, and In-Full Percentages
        otif_sum = Decimal(0)
        otif_eligible = 0
        ontime_sum = Decimal(0)
        ontime_eligible = 0
        infull_sum = Decimal(0)
        infull_eligible = 0

        for r in rows:
            on_time_val = None
            if r["on_time_flag"] is not None:
                on_time_val = int(r["on_time_flag"])
            elif r["actual_delivery_date"] and r["promised_delivery_date"]:
                on_time_val = 1 if r["actual_delivery_date"] <= r["promised_delivery_date"] else 0

            if on_time_val is not None:
                ontime_sum += Decimal(on_time_val)
                ontime_eligible += 1

            in_full_val = None
            if r["in_full_flag"] is not None:
                in_full_val = int(r["in_full_flag"])
            elif r["delivered_quantity"] is not None and r["shipped_quantity"] is not None:
                in_full_val = 1 if r["delivered_quantity"] >= r["shipped_quantity"] else 0

            if in_full_val is not None:
                infull_sum += Decimal(in_full_val)
                infull_eligible += 1

            otif_val = None
            if r["otif_flag"] is not None:
                otif_val = int(r["otif_flag"])
            elif on_time_val is not None and in_full_val is not None:
                otif_val = 1 if (on_time_val == 1 and in_full_val == 1) else 0

            if otif_val is not None:
                otif_sum += Decimal(otif_val)
                otif_eligible += 1

        otif_pct = (otif_sum / Decimal(otif_eligible) * 100) if otif_eligible > 0 else None
        otif_ev_id = _evidence_id(
            customer_id, cid, "otif_pct", origin, destination, earliest_d, latest_d, otif_eligible, otif_pct
        )
        measures.append(
            CarrierMeasure(
                evidence_id=otif_ev_id,
                policy_version=POLICY_VERSION,
                carrier_id=cid,
                key="otif_pct",
                raw=otif_pct,
                standardized=otif_pct,
                numerator=otif_sum,
                denominator=Decimal(otif_eligible),
                eligible=otif_eligible,
                candidate=shipment_count,
                common_eligible=otif_eligible,
                common_candidate=shipment_count,
                common_coverage=Decimal(1),
                completeness=Decimal(1),
                excluded=shipment_count - otif_eligible,
                unit="percent",
                date_basis="promised_delivery_date",
                origin=origin,
                destination=destination,
                earliest_date=earliest_d,
                latest_date=latest_d,
                is_stale=is_stale,
                vehicle_types=v_types,
            )
        )

        ontime_pct = (ontime_sum / Decimal(ontime_eligible) * 100) if ontime_eligible > 0 else None
        ontime_ev_id = _evidence_id(
            customer_id, cid, "on_time_delivery_pct", origin, destination, earliest_d, latest_d, ontime_eligible, ontime_pct
        )
        measures.append(
            CarrierMeasure(
                evidence_id=ontime_ev_id,
                policy_version=POLICY_VERSION,
                carrier_id=cid,
                key="on_time_delivery_pct",
                raw=ontime_pct,
                standardized=ontime_pct,
                numerator=ontime_sum,
                denominator=Decimal(ontime_eligible),
                eligible=ontime_eligible,
                candidate=shipment_count,
                common_eligible=ontime_eligible,
                common_candidate=shipment_count,
                common_coverage=Decimal(1),
                completeness=Decimal(1),
                excluded=shipment_count - ontime_eligible,
                unit="percent",
                date_basis="promised_delivery_date",
                origin=origin,
                destination=destination,
                earliest_date=earliest_d,
                latest_date=latest_d,
                is_stale=is_stale,
                vehicle_types=v_types,
            )
        )

        infull_pct = (infull_sum / Decimal(infull_eligible) * 100) if infull_eligible > 0 else None
        infull_ev_id = _evidence_id(
            customer_id, cid, "in_full_pct", origin, destination, earliest_d, latest_d, infull_eligible, infull_pct
        )
        measures.append(
            CarrierMeasure(
                evidence_id=infull_ev_id,
                policy_version=POLICY_VERSION,
                carrier_id=cid,
                key="in_full_pct",
                raw=infull_pct,
                standardized=infull_pct,
                numerator=infull_sum,
                denominator=Decimal(infull_eligible),
                eligible=infull_eligible,
                candidate=shipment_count,
                common_eligible=infull_eligible,
                common_candidate=shipment_count,
                common_coverage=Decimal(1),
                completeness=Decimal(1),
                excluded=shipment_count - infull_eligible,
                unit="percent",
                date_basis="actual_delivery_date",
                origin=origin,
                destination=destination,
                earliest_date=earliest_d,
                latest_date=latest_d,
                is_stale=is_stale,
                vehicle_types=v_types,
            )
        )

    return tuple(measures)
