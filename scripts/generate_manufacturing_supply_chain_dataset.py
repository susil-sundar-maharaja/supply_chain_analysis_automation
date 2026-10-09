#!/usr/bin/env python3
"""
Synthetic B2B Manufacturing Supply-Chain Dataset Generator

Creates a flat CSV suitable for an interview/demo project covering:
- B2B customer orders
- product and supplier information
- manufacturing performance
- finished-goods inventory
- outbound transportation
- delivery / turnaround-time KPIs
- controlled data-quality problems

Default output: 100,000 rows.

Main design decisions:
- One row = one order line / product / outbound shipment transaction.
- One order can contain multiple order lines.
- turnaround_time_hours = order-to-delivery elapsed time.
- transit_time_hours = pickup-to-delivery elapsed time.
- No hub/transshipment timestamps.
- No returns/rejections.
- No machine ID, shift, production cost, defect reason.
- No fuel cost, toll cost, or driver ID.

Dependencies:
    pip install pandas numpy

Example:
    python generate_manufacturing_supply_chain_dataset.py

Custom size:
    python generate_manufacturing_supply_chain_dataset.py --rows 120000 --output my_dataset.csv

Clean data only:
    python generate_manufacturing_supply_chain_dataset.py --no-data-quality-issues
"""

from __future__ import annotations

import argparse
from pathlib import Path
import math

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_ROWS = 100_000
DEFAULT_SEED = 42
DEFAULT_START_DATE = "2025-09-01"
DEFAULT_END_DATE = "2026-08-31"

CUSTOMER_TYPES = [
    "OEM",
    "Distributor",
    "Industrial Buyer",
    "Institutional Buyer",
    "Retail Chain",
]

PRODUCT_CATEGORIES = {
    "Auto Components": {"weight": (1.5, 18.0), "price": (450, 6500), "qty": (20, 420)},
    "Electrical Components": {"weight": (0.3, 8.0), "price": (250, 4800), "qty": (25, 500)},
    "Industrial Components": {"weight": (2.0, 35.0), "price": (700, 12000), "qty": (10, 260)},
    "Packaging Materials": {"weight": (0.05, 2.0), "price": (20, 450), "qty": (100, 1200)},
    "Chemical Products": {"weight": (5.0, 30.0), "price": (600, 7500), "qty": (10, 220)},
    "Consumer Durables Parts": {"weight": (0.5, 12.0), "price": (180, 5200), "qty": (20, 400)},
}

CITY_COORDS = {
    "Bengaluru": (12.9716, 77.5946),
    "Chennai": (13.0827, 80.2707),
    "Hyderabad": (17.3850, 78.4867),
    "Mumbai": (19.0760, 72.8777),
    "Pune": (18.5204, 73.8567),
    "Delhi": (28.6139, 77.2090),
    "Ahmedabad": (23.0225, 72.5714),
    "Kolkata": (22.5726, 88.3639),
    "Coimbatore": (11.0168, 76.9558),
    "Madurai": (9.9252, 78.1198),
    "Kochi": (9.9312, 76.2673),
    "Visakhapatnam": (17.6868, 83.2185),
    "Nagpur": (21.1458, 79.0882),
    "Jaipur": (26.9124, 75.7873),
    "Indore": (22.7196, 75.8577),
    "Surat": (21.1702, 72.8311),
    "Lucknow": (26.8467, 80.9462),
    "Bhubaneswar": (20.2961, 85.8245),
    "Chandigarh": (30.7333, 76.7794),
    "Guwahati": (26.1445, 91.7362),
}

PLANTS = [
    ("PLT001", "Bengaluru"),
    ("PLT002", "Chennai"),
    ("PLT003", "Pune"),
    ("PLT004", "Hyderabad"),
    ("PLT005", "Ahmedabad"),
]

WAREHOUSES = [
    ("WH001", "Bengaluru"),
    ("WH002", "Chennai"),
    ("WH003", "Pune"),
    ("WH004", "Hyderabad"),
    ("WH005", "Mumbai"),
    ("WH006", "Delhi"),
    ("WH007", "Kolkata"),
    ("WH008", "Ahmedabad"),
]

CARRIERS = [
    ("CAR001", "SwiftLine Logistics"),
    ("CAR002", "BlueRoute Transport"),
    ("CAR003", "PrimeHaul Logistics"),
    ("CAR004", "NorthStar Freight"),
    ("CAR005", "TransAxis Logistics"),
    ("CAR006", "RapidRoad Carriers"),
    ("CAR007", "Vertex Freight"),
    ("CAR008", "CargoBridge Transport"),
    ("CAR009", "National Surface Logistics"),
    ("CAR010", "MetroLink Freight"),
    ("CAR011", "EastWest Carriers"),
    ("CAR012", "Reliable Roadways"),
]

VEHICLE_TYPES = {
    "Mini Truck": {"capacity_kg": 1800, "rate_per_km": 12},
    "Light Commercial Vehicle": {"capacity_kg": 4500, "rate_per_km": 17},
    "Medium Truck": {"capacity_kg": 9000, "rate_per_km": 23},
    "Heavy Truck": {"capacity_kg": 16000, "rate_per_km": 30},
    "Multi-Axle Truck": {"capacity_kg": 25000, "rate_per_km": 37},
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def haversine_km(lat1, lon1, lat2, lon2):
    """Vectorized great-circle distance."""
    r = 6371.0
    lat1 = np.radians(lat1)
    lon1 = np.radians(lon1)
    lat2 = np.radians(lat2)
    lon2 = np.radians(lon2)

    dlat = lat2 - lat1
    dlon = lon2 - lon1

    a = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2) ** 2
    return 2 * r * np.arcsin(np.sqrt(a))


def make_company_names(prefix: str, n: int) -> list[str]:
    adjectives = [
        "Apex", "Prime", "Vertex", "Pioneer", "Sterling", "Nova", "Crest",
        "Summit", "Unity", "Dynamic", "Precision", "National", "Metro",
        "Evergreen", "Orbit", "Reliable", "Excel", "Omega", "Zenith", "Vantage",
    ]
    nouns = [
        "Industries", "Engineering", "Components", "Enterprises", "Systems",
        "Manufacturing", "Solutions", "Products", "Technologies", "Trading",
    ]
    names = []
    for i in range(n):
        a = adjectives[i % len(adjectives)]
        b = nouns[(i // len(adjectives)) % len(nouns)]
        names.append(f"{a} {b} {prefix}{i+1:03d} Pvt Ltd")
    return names


def choose_vehicle_type(weights_kg: np.ndarray) -> np.ndarray:
    conditions = [
        weights_kg <= 1500,
        weights_kg <= 4000,
        weights_kg <= 8000,
        weights_kg <= 14500,
    ]
    choices = [
        "Mini Truck",
        "Light Commercial Vehicle",
        "Medium Truck",
        "Heavy Truck",
    ]
    return np.select(conditions, choices, default="Multi-Axle Truck")


def generate_order_indices(rng: np.random.Generator, n_rows: int) -> np.ndarray:
    """Create multiple lines per order and stop exactly at n_rows."""
    approx_orders = int(n_rows / 1.95) + 2000
    line_counts = rng.choice(
        np.array([1, 2, 3, 4]),
        size=approx_orders,
        p=np.array([0.35, 0.40, 0.20, 0.05]),
    )

    while line_counts.sum() < n_rows:
        extra = rng.choice(
            np.array([1, 2, 3, 4]),
            size=2000,
            p=np.array([0.35, 0.40, 0.20, 0.05]),
        )
        line_counts = np.concatenate([line_counts, extra])

    cutoff = int(np.searchsorted(np.cumsum(line_counts), n_rows, side="left")) + 1
    line_counts = line_counts[:cutoff]

    return np.repeat(np.arange(cutoff), line_counts)[:n_rows]


def build_product_master(rng: np.random.Generator, n_products: int = 120) -> pd.DataFrame:
    categories = list(PRODUCT_CATEGORIES.keys())
    supplier_ids = [f"SUP{i:03d}" for i in range(1, 41)]

    rows = []
    for i in range(n_products):
        category = categories[i % len(categories)]
        cfg = PRODUCT_CATEGORIES[category]
        rows.append(
            {
                "product_id": f"PRD{i+1:04d}",
                "product_name": f"{category[:-1] if category.endswith('s') else category} {i+1:03d}",
                "product_category": category,
                "unit_weight_kg": round(rng.uniform(*cfg["weight"]), 2),
                "unit_price": round(rng.uniform(*cfg["price"]), 2),
                "qty_low": cfg["qty"][0],
                "qty_high": cfg["qty"][1],
                "supplier_id": supplier_ids[i % len(supplier_ids)],
                "plant_index": i % len(PLANTS),
                "warehouse_index": i % len(WAREHOUSES),
                "reorder_level": int(rng.integers(80, 600)),
            }
        )

    return pd.DataFrame(rows)


def build_supplier_master(rng: np.random.Generator, n_suppliers: int = 40) -> pd.DataFrame:
    supplier_cities = list(CITY_COORDS.keys())
    names = make_company_names("S", n_suppliers)
    return pd.DataFrame(
        {
            "supplier_id": [f"SUP{i:03d}" for i in range(1, n_suppliers + 1)],
            "supplier_name": names,
            "supplier_city": rng.choice(supplier_cities, size=n_suppliers),
            "supplier_lead_time_days": rng.integers(3, 16, size=n_suppliers),
            "supplier_rating": np.round(rng.uniform(3.2, 5.0, size=n_suppliers), 1),
        }
    )


def build_vehicle_master(rng: np.random.Generator, per_type: int = 80) -> pd.DataFrame:
    rows = []
    counter = 1
    for vehicle_type, cfg in VEHICLE_TYPES.items():
        for _ in range(per_type):
            rows.append(
                {
                    "vehicle_id": f"VEH{counter:04d}",
                    "vehicle_type": vehicle_type,
                    "vehicle_capacity_kg": cfg["capacity_kg"],
                    "vehicle_rate_per_km": cfg["rate_per_km"],
                }
            )
            counter += 1
    return pd.DataFrame(rows)


def inject_data_quality_issues(
    df: pd.DataFrame,
    rng: np.random.Generator,
    missing_row_pct: float = 0.02,
    outlier_pct: float = 0.02,
    duplicate_pct: float = 0.02,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Inject realistic data-quality problems while keeping the final row count unchanged.

    A separate manifest is produced so you can later verify whether your cleaning
    pipeline detected the intentionally injected problems.
    """
    out = df.copy()
    manifest = []

    # 1) Missing values: one non-key field per selected row.
    missing_columns = [
        "customer_name",
        "carrier_name",
        "supplier_rating",
        "unit_price",
        "freight_cost",
        "delivered_timestamp",
    ]
    n_missing = int(len(out) * missing_row_pct)
    missing_rows = rng.choice(out.index.to_numpy(), size=n_missing, replace=False)
    missing_cols = rng.choice(missing_columns, size=n_missing, replace=True)

    for idx, col in zip(missing_rows, missing_cols):
        manifest.append(
            {
                "row_number": int(idx) + 2,  # +1 header +1 zero-based index
                "issue_type": "missing_value",
                "column": col,
            }
        )
        out.at[idx, col] = np.nan

    # 2) Outliers: make freight cost or downtime unusually high, but still numeric.
    n_outliers = int(len(out) * outlier_pct)
    available_for_outliers = np.setdiff1d(out.index.to_numpy(), missing_rows)
    outlier_rows = rng.choice(available_for_outliers, size=n_outliers, replace=False)
    split = n_outliers // 2

    freight_rows = outlier_rows[:split]
    downtime_rows = outlier_rows[split:]

    if len(freight_rows):
        multipliers = rng.uniform(5.0, 12.0, size=len(freight_rows))
        out.loc[freight_rows, "freight_cost"] = (
            out.loc[freight_rows, "freight_cost"].to_numpy() * multipliers
        ).round(2)

        shipped_weight = (
            out.loc[freight_rows, "shipped_quantity"].to_numpy()
            * out.loc[freight_rows, "unit_weight_kg"].to_numpy()
        )
        out.loc[freight_rows, "freight_cost_per_kg"] = np.round(
            out.loc[freight_rows, "freight_cost"].to_numpy()
            / np.maximum(shipped_weight, 0.01),
            2,
        )

        for idx in freight_rows:
            manifest.append(
                {
                    "row_number": int(idx) + 2,
                    "issue_type": "outlier",
                    "column": "freight_cost",
                }
            )

    if len(downtime_rows):
        multipliers = rng.uniform(4.0, 10.0, size=len(downtime_rows))
        out.loc[downtime_rows, "downtime_minutes"] = np.round(
            out.loc[downtime_rows, "downtime_minutes"].to_numpy() * multipliers
        ).astype(int)

        for idx in downtime_rows:
            manifest.append(
                {
                    "row_number": int(idx) + 2,
                    "issue_type": "outlier",
                    "column": "downtime_minutes",
                }
            )

    # 3) Exact duplicate rows.
    # Copy complete source rows over target rows. This deliberately duplicates keys too.
    n_duplicates = int(len(out) * duplicate_pct)
    issue_rows = set(missing_rows.tolist()) | set(outlier_rows.tolist())
    clean_candidates = np.array([i for i in out.index if i not in issue_rows])
    source_rows = rng.choice(clean_candidates, size=n_duplicates, replace=False)

    reserved = issue_rows | set(source_rows.tolist())
    candidate_targets = np.array([i for i in out.index if i not in reserved])
    target_rows = rng.choice(candidate_targets, size=n_duplicates, replace=False)

    out.loc[target_rows] = out.loc[source_rows].to_numpy()

    for idx in target_rows:
        manifest.append(
            {
                "row_number": int(idx) + 2,
                "issue_type": "duplicate_row",
                "column": "ALL",
            }
        )

    manifest_df = pd.DataFrame(manifest).sort_values(
        ["issue_type", "row_number"]
    ).reset_index(drop=True)

    return out, manifest_df


# ---------------------------------------------------------------------------
# Main generation
# ---------------------------------------------------------------------------

def generate_dataset(
    n_rows: int = DEFAULT_ROWS,
    seed: int = DEFAULT_SEED,
    start_date: str = DEFAULT_START_DATE,
    end_date: str = DEFAULT_END_DATE,
    inject_issues: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame | None]:

    rng = np.random.default_rng(seed)

    # ---------- Masters ----------
    product_master = build_product_master(rng)
    supplier_master = build_supplier_master(rng)
    vehicle_master = build_vehicle_master(rng)

    customer_count = 250
    customer_names = make_company_names("C", customer_count)
    customer_ids = np.array([f"CUS{i:04d}" for i in range(1, customer_count + 1)])
    customer_types = rng.choice(CUSTOMER_TYPES, size=customer_count)
    city_names = np.array(list(CITY_COORDS.keys()))
    customer_cities = rng.choice(city_names, size=customer_count)

    # ---------- Order structure ----------
    order_indices = generate_order_indices(rng, n_rows)
    n_orders = int(order_indices.max()) + 1

    order_ids_master = np.array([f"ORD{i+1:07d}" for i in range(n_orders)])
    line_seq = pd.Series(order_indices).groupby(order_indices).cumcount().to_numpy() + 1

    order_customer_idx = rng.integers(0, customer_count, size=n_orders)

    start_ts = pd.Timestamp(start_date)
    end_ts = pd.Timestamp(end_date)
    day_span = (end_ts - start_ts).days
    order_dates_master = start_ts + pd.to_timedelta(
        rng.integers(0, day_span + 1, size=n_orders), unit="D"
    )

    # Repeat order-level values across lines.
    order_id = order_ids_master[order_indices]
    order_line_id = np.char.add(
        np.char.add(order_id.astype(str), "-"),
        np.array([f"{x:02d}" for x in line_seq]),
    )

    customer_idx = order_customer_idx[order_indices]
    order_date = pd.to_datetime(order_dates_master[order_indices])

    # ---------- Product selection ----------
    product_idx = rng.integers(0, len(product_master), size=n_rows)
    products = product_master.iloc[product_idx].reset_index(drop=True)

    ordered_quantity = np.array(
        [
            rng.integers(int(lo), int(hi) + 1)
            for lo, hi in zip(products["qty_low"], products["qty_high"])
        ],
        dtype=int,
    )

    unit_weight = products["unit_weight_kg"].to_numpy(float)
    unit_price = products["unit_price"].to_numpy(float)
    total_weight = ordered_quantity * unit_weight
    order_value = ordered_quantity * unit_price

    # ---------- Plant / supplier / warehouse ----------
    plant_idx = products["plant_index"].to_numpy(int)
    warehouse_idx = products["warehouse_index"].to_numpy(int)

    plant_ids = np.array([p[0] for p in PLANTS])
    plant_cities = np.array([p[1] for p in PLANTS])
    warehouse_ids = np.array([w[0] for w in WAREHOUSES])
    warehouse_cities = np.array([w[1] for w in WAREHOUSES])

    supplier_map = supplier_master.set_index("supplier_id")
    supplier_rows = supplier_map.loc[products["supplier_id"]].reset_index()

    # ---------- Manufacturing ----------
    planned_production_qty = np.ceil(
        ordered_quantity * rng.uniform(1.02, 1.08, size=n_rows)
    ).astype(int)

    # Downtime: many rows near zero, some moderate/large.
    downtime = np.where(
        rng.random(n_rows) < 0.55,
        0,
        rng.gamma(shape=2.0, scale=35.0, size=n_rows),
    )
    downtime_minutes = np.clip(np.round(downtime), 0, 720).astype(int)

    # Material/production shortfall drives some stock-outs.
    shortfall_event = rng.random(n_rows) < 0.08
    shortfall_fraction = np.where(
        shortfall_event,
        rng.uniform(0.15, 0.45, size=n_rows),
        rng.uniform(0.00, 0.03, size=n_rows),
    )

    actual_production_qty = np.floor(
        planned_production_qty * (1 - shortfall_fraction)
    ).astype(int)
    actual_production_qty = np.maximum(actual_production_qty, 1)

    defect_rate = np.clip(rng.beta(1.4, 55, size=n_rows), 0, 0.08)
    defective_quantity = rng.binomial(actual_production_qty, defect_rate)
    good_production_qty = actual_production_qty - defective_quantity

    planned_start_date = order_date + pd.to_timedelta(
        rng.integers(1, 4, size=n_rows), unit="D"
    )

    daily_capacity = rng.integers(180, 850, size=n_rows)
    planned_duration_days = np.maximum(
        1, np.ceil(planned_production_qty / daily_capacity).astype(int)
    )
    planned_completion_date = planned_start_date + pd.to_timedelta(
        planned_duration_days, unit="D"
    )

    start_delay_days = np.where(
        shortfall_event,
        rng.integers(0, 3, size=n_rows),
        rng.choice([0, 0, 0, 1], size=n_rows),
    )
    actual_start_date = planned_start_date + pd.to_timedelta(start_delay_days, unit="D")

    downtime_delay_days = np.ceil(downtime_minutes / 480).astype(int)
    shortage_delay_days = np.where(
        shortfall_event, rng.integers(1, 4, size=n_rows), 0
    )
    actual_completion_date = planned_completion_date + pd.to_timedelta(
        downtime_delay_days + shortage_delay_days, unit="D"
    )

    # ---------- Finished-goods inventory ----------
    opening_stock = np.round(
        ordered_quantity * rng.uniform(0.00, 0.22, size=n_rows)
    ).astype(int)

    received_quantity = good_production_qty
    available_stock = opening_stock + received_quantity
    dispatched_quantity = np.minimum(ordered_quantity, available_stock)
    closing_stock = available_stock - dispatched_quantity
    reorder_level = products["reorder_level"].to_numpy(int)
    stockout_flag = (available_stock < ordered_quantity).astype(int)

    # ---------- Geography ----------
    origin = warehouse_cities[warehouse_idx]
    destination = customer_cities[customer_idx]

    origin_lat = np.array([CITY_COORDS[c][0] for c in origin])
    origin_lon = np.array([CITY_COORDS[c][1] for c in origin])
    dest_lat = np.array([CITY_COORDS[c][0] for c in destination])
    dest_lon = np.array([CITY_COORDS[c][1] for c in destination])

    straight_km = haversine_km(origin_lat, origin_lon, dest_lat, dest_lon)
    road_factor = rng.uniform(1.15, 1.35, size=n_rows)
    distance_km = np.maximum(20, straight_km * road_factor)
    distance_km = np.round(distance_km, 1)

    # ---------- Shipment ----------
    shipped_quantity = dispatched_quantity.copy()

    # Damage is uncommon and small.
    damage_event = rng.random(n_rows) < 0.035
    max_damage = np.maximum(1, np.floor(shipped_quantity * 0.03).astype(int))
    damage_qty_candidate = np.array(
        [rng.integers(1, m + 1) if m > 0 else 0 for m in max_damage]
    )
    damaged_quantity = np.where(damage_event, damage_qty_candidate, 0)
    damaged_quantity = np.minimum(damaged_quantity, shipped_quantity)

    delivered_quantity = shipped_quantity - damaged_quantity

    shipped_weight = shipped_quantity * unit_weight

    vehicle_type = choose_vehicle_type(shipped_weight)
    vehicle_cfg = pd.DataFrame.from_dict(VEHICLE_TYPES, orient="index")
    vehicle_capacity_map = vehicle_cfg["capacity_kg"].to_dict()
    rate_map = vehicle_cfg["rate_per_km"].to_dict()

    vehicle_capacity_kg = np.array(
        [vehicle_capacity_map[v] for v in vehicle_type], dtype=float
    )
    vehicle_rate_per_km = np.array(
        [rate_map[v] for v in vehicle_type], dtype=float
    )

    # Vehicle IDs are selected from the matching vehicle type pool.
    ids_by_type = {
        t: vehicle_master.loc[vehicle_master["vehicle_type"] == t, "vehicle_id"].to_numpy()
        for t in VEHICLE_TYPES
    }
    vehicle_id = np.array(
        [rng.choice(ids_by_type[t]) for t in vehicle_type], dtype=object
    )

    carrier_idx = rng.integers(0, len(CARRIERS), size=n_rows)
    carrier_id = np.array([CARRIERS[i][0] for i in carrier_idx])
    carrier_name = np.array([CARRIERS[i][1] for i in carrier_idx])

    # Pickup occurs after production completion and warehouse handling.
    pickup_hour_offset = rng.integers(8, 18, size=n_rows)
    pickup_processing_hours = rng.integers(6, 31, size=n_rows)
    pickup_timestamp = (
        pd.to_datetime(actual_completion_date)
        + pd.to_timedelta(pickup_hour_offset, unit="h")
        + pd.to_timedelta(pickup_processing_hours, unit="h")
    )
    pickup_date = pickup_timestamp.normalize()

    # Promised delivery uses planned production + distance-based transport SLA.
    transport_sla_days = np.maximum(1, np.ceil(distance_km / 550).astype(int)) + 1
    promised_delivery_date = (
        pd.to_datetime(planned_completion_date)
        + pd.to_timedelta(transport_sla_days + 1, unit="D")
    ).normalize()

    # Base transit based on road distance and realistic average line-haul speed.
    base_transit_hours = distance_km / rng.uniform(38, 52, size=n_rows) + rng.uniform(
        4, 12, size=n_rows
    )

    # Operational delay conditions.
    late_event = rng.random(n_rows) < 0.18
    extra_delay_hours = np.where(
        late_event,
        rng.uniform(18, 84, size=n_rows),
        rng.uniform(0, 8, size=n_rows),
    )
    extra_delay_hours += stockout_flag * rng.uniform(6, 24, size=n_rows)
    extra_delay_hours += (downtime_minutes > 180) * rng.uniform(4, 18, size=n_rows)

    delivered_timestamp = pickup_timestamp + pd.to_timedelta(
        base_transit_hours + extra_delay_hours, unit="h"
    )

    # Force intended late cases beyond promised delivery day where needed.
    promised_cutoff = promised_delivery_date + pd.Timedelta(hours=23, minutes=59)
    forced_late_time = promised_delivery_date + pd.to_timedelta(
        rng.uniform(24, 72, size=n_rows), unit="h"
    )
    delivered_timestamp = pd.Series(delivered_timestamp)
    needs_force = late_event & (delivered_timestamp.to_numpy() <= promised_cutoff.to_numpy())
    delivered_timestamp.loc[needs_force] = forced_late_time[needs_force]

    actual_delivery_date = delivered_timestamp.dt.normalize()

    # ---------- Costs ----------
    carrier_cost_factor = rng.uniform(0.92, 1.12, size=n_rows)
    freight_cost = (
        450
        + distance_km * vehicle_rate_per_km * carrier_cost_factor
        + shipped_weight * rng.uniform(0.45, 0.95, size=n_rows)
    )
    freight_cost = np.round(freight_cost, 2)

    freight_cost_per_kg = np.round(
        freight_cost / np.maximum(shipped_weight, 0.01), 2
    )

    # ---------- KPIs ----------
    on_time_flag = (
        actual_delivery_date.to_numpy() <= promised_delivery_date.to_numpy()
    ).astype(int)

    in_full_flag = (delivered_quantity >= ordered_quantity).astype(int)
    otif_flag = (on_time_flag & in_full_flag).astype(int)

    vehicle_utilization_pct = np.round(
        np.minimum(shipped_weight / vehicle_capacity_kg * 100, 140), 2
    )

    delivery_delay_days = np.maximum(
        0,
        (
            actual_delivery_date.to_numpy(dtype="datetime64[D]")
            - promised_delivery_date.to_numpy(dtype="datetime64[D]")
        ).astype(int),
    )

    damage_pct = np.round(
        damaged_quantity / np.maximum(shipped_quantity, 1) * 100, 2
    )

    transit_time_hours = np.round(
        (delivered_timestamp.to_numpy() - pickup_timestamp.to_numpy())
        / np.timedelta64(1, "h"),
        2,
    )

    # Manufacturer-focused TAT: order date -> final delivery timestamp.
    order_start_timestamp = pd.to_datetime(order_date) + pd.Timedelta(hours=9)
    turnaround_time_hours = np.round(
        (delivered_timestamp.to_numpy() - order_start_timestamp.to_numpy())
        / np.timedelta64(1, "h"),
        2,
    )

    # ---------- Delay reason ----------
    delay_reason = np.full(n_rows, "No delay", dtype=object)
    late_mask = on_time_flag == 0

    # Priority: inventory/production reasons first, then transport/customer reasons.
    delay_reason[late_mask & (stockout_flag == 1)] = "Inventory shortage"
    delay_reason[late_mask & (stockout_flag == 0) & (downtime_minutes > 180)] = (
        "Production delay"
    )

    remaining_late = late_mask & (delay_reason == "No delay")
    transport_reasons = np.array(
        [
            "Carrier delay",
            "Weather disruption",
            "Customer receiving delay",
            "Traffic / route disruption",
        ]
    )
    delay_reason[remaining_late] = rng.choice(
        transport_reasons, size=int(remaining_late.sum())
    )

    # ---------- Status ----------
    shipment_status = np.where(
        delivered_quantity < ordered_quantity,
        "Partially Delivered",
        np.where(on_time_flag == 1, "Delivered", "Delivered Late"),
    )

    # Aggregate order status so every line within one order receives the same status.
    temp_status = pd.DataFrame(
        {
            "order_id": order_id,
            "in_full_flag": in_full_flag,
            "on_time_flag": on_time_flag,
        }
    )
    order_rollup = temp_status.groupby("order_id", sort=False).agg(
        all_full=("in_full_flag", "min"),
        all_on_time=("on_time_flag", "min"),
    )
    order_rollup["order_status"] = np.select(
        [
            order_rollup["all_full"].eq(0),
            order_rollup["all_on_time"].eq(0),
        ],
        [
            "Partially Fulfilled",
            "Completed Late",
        ],
        default="Completed",
    )
    order_status = pd.Series(order_id).map(order_rollup["order_status"]).to_numpy()

    # ---------- Identifiers ----------
    production_order_id = np.array([f"PROD{i+1:07d}" for i in range(n_rows)])
    shipment_id = np.array([f"SHP{i+1:07d}" for i in range(n_rows)])

    # ---------- Final flat table ----------
    df = pd.DataFrame(
        {
            # Order information
            "order_id": order_id,
            "order_line_id": order_line_id,
            "order_date": order_date,
            "customer_id": customer_ids[customer_idx],
            "customer_name": np.array(customer_names, dtype=object)[customer_idx],
            "customer_type": customer_types[customer_idx],
            "order_status": order_status,

            # Product information
            "product_id": products["product_id"].to_numpy(),
            "product_name": products["product_name"].to_numpy(),
            "product_category": products["product_category"].to_numpy(),
            "ordered_quantity": ordered_quantity,
            "unit_price": np.round(unit_price, 2),
            "order_value": np.round(order_value, 2),
            "unit_weight_kg": np.round(unit_weight, 2),
            "total_weight_kg": np.round(total_weight, 2),

            # Supplier information
            "supplier_id": supplier_rows["supplier_id"].to_numpy(),
            "supplier_name": supplier_rows["supplier_name"].to_numpy(),
            "supplier_city": supplier_rows["supplier_city"].to_numpy(),
            "supplier_lead_time_days": supplier_rows["supplier_lead_time_days"].to_numpy(),
            "supplier_rating": supplier_rows["supplier_rating"].to_numpy(),

            # Manufacturing
            "plant_id": plant_ids[plant_idx],
            "plant_city": plant_cities[plant_idx],
            "production_order_id": production_order_id,
            "planned_production_qty": planned_production_qty,
            "actual_production_qty": actual_production_qty,
            "planned_start_date": planned_start_date,
            "actual_start_date": actual_start_date,
            "planned_completion_date": planned_completion_date,
            "actual_completion_date": actual_completion_date,
            "defective_quantity": defective_quantity,
            "downtime_minutes": downtime_minutes,

            # Inventory
            "warehouse_id": warehouse_ids[warehouse_idx],
            "warehouse_city": warehouse_cities[warehouse_idx],
            "opening_stock": opening_stock,
            "received_quantity": received_quantity,
            "available_stock": available_stock,
            "dispatched_quantity": dispatched_quantity,
            "closing_stock": closing_stock,
            "reorder_level": reorder_level,
            "stockout_flag": stockout_flag,

            # Outbound transportation
            "shipment_id": shipment_id,
            "carrier_id": carrier_id,
            "carrier_name": carrier_name,
            "vehicle_id": vehicle_id,
            "vehicle_type": vehicle_type,
            "vehicle_capacity_kg": vehicle_capacity_kg.astype(int),
            "origin": origin,
            "destination": destination,
            "distance_km": distance_km,
            "pickup_date": pickup_date,
            "promised_delivery_date": promised_delivery_date,
            "actual_delivery_date": actual_delivery_date,
            "shipped_quantity": shipped_quantity,
            "delivered_quantity": delivered_quantity,
            "damaged_quantity": damaged_quantity,
            "shipment_status": shipment_status,
            "freight_cost": freight_cost,
            "freight_cost_per_kg": freight_cost_per_kg,

            # Delivery timing
            "pickup_timestamp": pickup_timestamp,
            "delivered_timestamp": delivered_timestamp,
            "transit_time_hours": transit_time_hours,
            "turnaround_time_hours": turnaround_time_hours,

            # KPI helper fields
            "on_time_flag": on_time_flag,
            "in_full_flag": in_full_flag,
            "otif_flag": otif_flag,
            "vehicle_utilization_pct": vehicle_utilization_pct,
            "delivery_delay_days": delivery_delay_days,
            "damage_pct": damage_pct,

            # Exception / root cause
            "delay_reason": delay_reason,
        }
    )

    # Round date-only columns to YYYY-MM-DD strings.
    date_cols = [
        "order_date",
        "planned_start_date",
        "actual_start_date",
        "planned_completion_date",
        "actual_completion_date",
        "pickup_date",
        "promised_delivery_date",
        "actual_delivery_date",
    ]
    for col in date_cols:
        df[col] = pd.to_datetime(df[col]).dt.strftime("%Y-%m-%d")

    timestamp_cols = ["pickup_timestamp", "delivered_timestamp"]
    for col in timestamp_cols:
        df[col] = pd.to_datetime(df[col]).dt.strftime("%Y-%m-%d %H:%M:%S")

    manifest_df = None
    if inject_issues:
        df, manifest_df = inject_data_quality_issues(df, rng)

    return df, manifest_df


def main():
    parser = argparse.ArgumentParser(
        description="Generate a synthetic B2B manufacturing supply-chain CSV."
    )
    parser.add_argument(
        "--rows",
        type=int,
        default=DEFAULT_ROWS,
        help=f"Number of output rows (default: {DEFAULT_ROWS})",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="manufacturing_supply_chain_100k.csv",
        help="Output CSV filename",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"Random seed (default: {DEFAULT_SEED})",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        default=DEFAULT_START_DATE,
        help=f"First order date (default: {DEFAULT_START_DATE})",
    )
    parser.add_argument(
        "--end-date",
        type=str,
        default=DEFAULT_END_DATE,
        help=f"Last order date (default: {DEFAULT_END_DATE})",
    )
    parser.add_argument(
        "--no-data-quality-issues",
        action="store_true",
        help="Generate clean data without missing values, outliers, or duplicates.",
    )

    args = parser.parse_args()

    if args.rows < 1:
        raise ValueError("--rows must be at least 1")

    output_path = Path(args.output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    df, manifest = generate_dataset(
        n_rows=args.rows,
        seed=args.seed,
        start_date=args.start_date,
        end_date=args.end_date,
        inject_issues=not args.no_data_quality_issues,
    )

    df.to_csv(output_path, index=False)

    print("=" * 72)
    print("Synthetic B2B Manufacturing Supply-Chain Dataset")
    print("=" * 72)
    print(f"Rows                 : {len(df):,}")
    print(f"Columns              : {len(df.columns)}")
    print(f"Unique orders        : {df['order_id'].nunique():,}")
    print(f"Unique order lines   : {df['order_line_id'].nunique():,}")
    print(f"Output               : {output_path}")
    print(f"OTIF rate            : {pd.to_numeric(df['otif_flag'], errors='coerce').mean() * 100:.2f}%")
    print(f"Stock-out rate       : {pd.to_numeric(df['stockout_flag'], errors='coerce').mean() * 100:.2f}%")
    print(f"Average transit hrs  : {pd.to_numeric(df['transit_time_hours'], errors='coerce').mean():.2f}")
    print(f"Average TAT hrs      : {pd.to_numeric(df['turnaround_time_hours'], errors='coerce').mean():.2f}")

    if manifest is not None:
        manifest_path = output_path.with_name(output_path.stem + "_issue_manifest.csv")
        manifest.to_csv(manifest_path, index=False)
        print(f"Issue manifest       : {manifest_path}")
        print("Injected issues:")
        print(manifest["issue_type"].value_counts().to_string())

    print("=" * 72)


if __name__ == "__main__":
    main()
