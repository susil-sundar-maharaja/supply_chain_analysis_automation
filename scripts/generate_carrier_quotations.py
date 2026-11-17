#!/usr/bin/env python3
"""Synthetic transporter quotation generator (QUOTE-M1, PRD section 10.5).

Reads the shipment CSV (read-only) and writes one .xlsx quotation file per carrier.

The all-in quoted rate per carrier + route is a "typical price": the MEDIAN per-shipment cost
per kg (freight_cost / (shipped_quantity x unit_weight_kg)) of that carrier's latest 10
shipments on the route, across ALL customers, with a random spread of up to +/- 5 percent.
The median is used on purpose so that outlier shipments do not move the quote.

This intentionally differs from the chatbot's "actual rate" in
src/supply_chain_analytics/chatbot/carrier_comparison.py, which is a ratio of sums
(sum of freight cost / sum of kg) over the asking customer's own latest 10 shipments on the
route and is therefore outlier-sensitive. Quotes and actual rates will not match closely.

Selection follows the chatbot's order of operations: shipments with a missing/unparseable
pickup_date are excluded first (the chatbot SQL has "pickup_date IS NOT NULL"), then the latest
10 per carrier + origin + destination are taken (pickup_date DESC, shipment_id DESC), and only
then are rows with missing or non-positive cost, quantity or weight skipped for the median.
There is no back-fill from older shipments. A route whose latest 10 are all ineligible gets no
all-customers quote and is counted in the summary (skipped_routes). Nothing is deleted from
the source data.

Uses its own fixed seed; the shipment generator and its seed are untouched.
"""
from __future__ import annotations

import argparse
import csv
import os
import statistics
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl import Workbook

DEFAULT_SEED = 20261117
DEFAULT_OUTPUT_DIR = Path("data") / "quotes" / "sample"
COLUMNS = [
    "carrier_id", "customer_id", "origin", "destination", "rate_per_kg_inr",
    "extra_charges_per_kg_inr", "extra_charges_note", "quote_date",
]
MANIFEST_NAME = "quotation_issue_manifest.csv"
QUOTE_WINDOW_DAYS = 28
CUSTOMER_ROWS_PER_CARRIER = 15
MIN_CUSTOMER_SHIPMENTS = 5
NOTES = ["fuel surcharge + loading + toll", "fuel surcharge + toll", "loading + unloading + toll",
         "fuel surcharge + loading"]
BAD_ROW_PLAN = [
    ("unknown_carrier", "carrier_id is not a known carrier"),
    ("unknown_customer", "customer_id does not exist in shipment data"),
    ("zero_rate", "rate_per_kg_inr is 0"),
    ("negative_rate", "rate_per_kg_inr is negative"),
    ("negative_extra_charge", "extra_charges_per_kg_inr is negative"),
    ("future_date", "quote_date is far in the future"),
    ("invalid_date", "quote_date is not a valid date"),
    ("blank_origin", "origin is blank"),
    ("unknown_carrier", "carrier_id is not a known carrier"),
    ("zero_rate", "rate_per_kg_inr is 0"),
]
UPDATE_CARRIERS = 2
UPDATE_ROWS = 10
UPDATE_OFFSET_DAYS = 14
UNIT = 0.05  # all rates are rounded to 0.05 INR
_USECOLS = ["carrier_id", "customer_id", "origin", "destination", "pickup_date",
            "freight_cost", "shipped_quantity", "unit_weight_kg"]


@dataclass
class GenerationResult:
    files: list[Path] = field(default_factory=list)
    good_rows: int = 0
    customer_rows: int = 0
    bad_rows: int = 0
    skipped_routes: int = 0
    data_max_date: date | None = None


def load_shipments(path: Path) -> pd.DataFrame:
    """Read the needed columns as text, then parse; unparseable values become NaN/NaT."""
    header = pd.read_csv(path, nrows=0).columns
    cols = [c for c in _USECOLS + ["shipment_id"] if c in header]
    df = pd.read_csv(path, usecols=cols, dtype=str)
    df["pickup_date"] = pd.to_datetime(df["pickup_date"], errors="coerce", format="%Y-%m-%d")
    for c in ("freight_cost", "shipped_quantity", "unit_weight_kg"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def eligible_cost_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Rows with a usable cost per kg (also adds the cost_per_kg column)."""
    ok = ((df["freight_cost"] > 0) & (df["shipped_quantity"] > 0) & (df["unit_weight_kg"] > 0))
    out = df[ok].copy()
    out["cost_per_kg"] = out["freight_cost"] / (out["shipped_quantity"] * out["unit_weight_kg"])
    return out


def dated_route_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Rows that can take part in the latest-10 selection (non-null date, carrier and route)."""
    ok = (df["pickup_date"].notna() & df["carrier_id"].notna()
          & df["origin"].notna() & df["destination"].notna())
    return df[ok]


def route_medians(dated: pd.DataFrame) -> tuple[dict[tuple[str, str, str], float], int]:
    """Median cost per kg per carrier + origin + destination, and the count of skipped routes.

    Latest 10 first (pickup_date DESC, shipment_id DESC, as in the chatbot), then ineligible
    rows are dropped from those 10. A route with no eligible row among them is skipped.
    """
    sort_cols = ["pickup_date"] + (["shipment_id"] if "shipment_id" in dated.columns else [])
    ordered = dated.sort_values(sort_cols, ascending=False, kind="mergesort")
    result: dict[tuple[str, str, str], float] = {}
    skipped = 0
    for key, grp in ordered.groupby(["carrier_id", "origin", "destination"], sort=True):
        eligible = eligible_cost_rows(grp.head(10))
        if eligible.empty:
            skipped += 1
            continue
        result[key] = float(statistics.median(eligible["cost_per_kg"].tolist()))
    return result, skipped


def _units(value: float) -> int:
    return max(1, int(round(value / UNIT)))


def _money(units: int) -> float:
    return round(units * UNIT, 2)


def generate_quotations(shipments_csv: Path, output_dir: Path, *, seed: int = DEFAULT_SEED,
                        as_of: date | None = None, overwrite: bool = False) -> GenerationResult:
    as_of = as_of or date.today()
    rng = np.random.default_rng(seed)
    result_customer_rows = 0
    df = load_shipments(Path(shipments_csv))
    dated = dated_route_rows(df)
    valid = eligible_cost_rows(dated)
    data_max = valid["pickup_date"].max().date()
    medians, skipped_routes = route_medians(dated)
    carriers = sorted({k[0] for k in medians})

    n_split = len(carriers) // 2
    split_idx = set(rng.choice(len(carriers), size=n_split, replace=False).tolist())
    split_carriers = {c for i, c in enumerate(carriers) if i in split_idx}
    day_offset = lambda: int(rng.integers(0, QUOTE_WINDOW_DAYS))  # noqa: E731

    def make_row(car: str, cust: str | None, o: str, d: str, all_in_units: int, qdate: date) -> dict:
        if car in split_carriers:
            base_units = max(1, int(round(all_in_units * rng.uniform(0.80, 0.92))))
            if all_in_units >= 2:
                base_units = min(base_units, all_in_units - 1)
            extra_units = all_in_units - base_units
            note = NOTES[int(rng.integers(0, len(NOTES)))] if extra_units > 0 else "all inclusive"
        else:
            base_units, extra_units, note = all_in_units, 0, "all inclusive"
        return {"carrier_id": car, "customer_id": cust, "origin": o, "destination": d,
                "rate_per_kg_inr": _money(base_units), "extra_charges_per_kg_inr": _money(extra_units) if extra_units else 0,
                "extra_charges_note": note, "quote_date": qdate.isoformat()}

    files: dict[str, list[dict]] = {}
    all_units: dict[tuple[str, str, str], int] = {}
    for car in carriers:
        rows = []
        for (c, o, d), med in medians.items():
            if c != car:
                continue
            all_units[(c, o, d)] = _units(med * (1 + rng.uniform(-0.05, 0.05)))
            rows.append(make_row(car, None, o, d, all_units[(c, o, d)], data_max - timedelta(days=day_offset())))
        n_general = len(rows)
        cand = (valid.groupby(["carrier_id", "customer_id", "origin", "destination"], sort=True).size())
        cand = [k for k, n in cand.items() if k[0] == car and n >= MIN_CUSTOMER_SHIPMENTS and k[1] == k[1]
                and (k[0], k[2], k[3]) in all_units]
        pick = rng.choice(len(cand), size=min(CUSTOMER_ROWS_PER_CARRIER, len(cand)), replace=False) if cand else []
        for i in sorted(int(j) for j in pick):
            _, cust, o, d = cand[i]
            ref = all_units[(car, o, d)]
            u = max(1, int(round(ref * (1 - rng.uniform(0.02, 0.08)))))
            if u >= ref and ref > 1:
                u = ref - 1
            rows.append(make_row(car, cust, o, d, u, data_max - timedelta(days=day_offset())))
        result_customer_rows += len(rows) - n_general
        files[car] = rows

    month = f"{data_max:%Y-%m}"
    update_date = data_max + timedelta(days=UPDATE_OFFSET_DAYS)
    updates: dict[str, list[dict]] = {}
    for i in sorted(int(j) for j in rng.choice(len(carriers), size=min(UPDATE_CARRIERS, len(carriers)), replace=False)):
        car = carriers[i]
        picks = rng.choice(len(files[car]), size=min(UPDATE_ROWS, len(files[car])), replace=False)
        rows = []
        for j in sorted(int(k) for k in picks):
            old = files[car][j]
            old_units = int(round((old["rate_per_kg_inr"] + old["extra_charges_per_kg_inr"]) / UNIT))
            sign = 1 if rng.random() < 0.5 else -1
            new_units = max(1, int(round(old_units * (1 + sign * rng.uniform(0.03, 0.10)))))
            if new_units == old_units:
                new_units += 1
            rows.append(make_row(car, old["customer_id"], old["origin"], old["destination"], new_units, update_date))
        updates[car] = rows
    manifest_rows = _append_bad_rows(files, rng, df["customer_id"].dropna().unique().tolist(), month)

    # Every good quote_date must be on or before --as-of; check before writing anything.
    latest_good = max(data_max, update_date) if updates else data_max
    if latest_good > as_of:
        raise ValueError(f"generated quote_date {latest_good.isoformat()} is after --as-of {as_of.isoformat()}; "
                         "pass a later --as-of date")

    planned: list[tuple[Path, list[dict]]] = []
    output_dir = Path(output_dir)
    for car, rows in files.items():
        planned.append((output_dir / f"{car}_quotation_{month}.xlsx", rows))
    for car, rows in updates.items():
        planned.append((output_dir / f"{car}_quotation_update_{update_date:%Y-%m}.xlsx", rows))
    targets = [p for p, _ in planned] + [output_dir / MANIFEST_NAME]
    existing = [p for p in targets if p.exists()]
    if existing and not overwrite:
        raise FileExistsError("refusing to overwrite existing output (use --overwrite): "
                              + ", ".join(p.name for p in existing))
    output_dir.mkdir(parents=True, exist_ok=True)
    if overwrite:
        _remove_previous_outputs(output_dir)
    result = GenerationResult(data_max_date=data_max, customer_rows=result_customer_rows,
                              skipped_routes=skipped_routes)
    for path, rows in planned:
        _atomic_write(path, lambda tmp, rows=rows: _write_xlsx(tmp, rows))
        result.files.append(path)
    result.bad_rows = len(manifest_rows)
    result.good_rows = sum(len(r) for _, r in planned) - result.bad_rows
    _atomic_write(output_dir / MANIFEST_NAME, lambda tmp: _write_manifest(tmp, manifest_rows))
    return result


def _remove_previous_outputs(output_dir: Path) -> None:
    """Delete only this generator's own earlier files (its filename patterns), nothing else."""
    for pattern in ("CAR*_quotation_*.xlsx", MANIFEST_NAME):
        for old in output_dir.glob(pattern):
            if old.is_file():
                old.unlink()


def _atomic_write(path: Path, write) -> None:
    """Write to a temp name in the same directory, then os.replace onto the final name."""
    tmp = path.with_name(path.name + ".tmp")
    try:
        write(tmp)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _unknown_customer_id(known: list[str], n: int) -> str:
    sample = sorted(known)[0] if known else "CUS0001"
    prefix = sample.rstrip("0123456789")
    width = len(sample) - len(prefix)
    num = 10 ** width - 1 - n
    while f"{prefix}{num:0{width}d}" in set(known):
        num -= 1
    return f"{prefix}{num:0{width}d}"


def _append_bad_rows(files: dict[str, list[dict]], rng: np.random.Generator, customers: list[str],
                     month: str) -> list[dict]:
    """Append deliberately bad rows (test only) to a few files; return manifest entries."""
    carriers = sorted(files)
    targets = [carriers[i] for i in sorted(rng.choice(len(carriers), size=min(4, len(carriers)), replace=False))]
    manifest: list[dict] = []
    good_counts = {car: len(rows) for car, rows in files.items()}  # bad rows are copied from good rows only
    for i, (issue, reason) in enumerate(BAD_ROW_PLAN):
        car = targets[i % len(targets)]
        rows = files[car]
        row = dict(rows[int(rng.integers(0, good_counts[car]))])
        if issue == "unknown_carrier":
            row["carrier_id"] = f"CAR{999 - i}"
        elif issue == "unknown_customer":
            row["customer_id"] = _unknown_customer_id(customers, i)
        elif issue == "zero_rate":
            row["rate_per_kg_inr"] = 0
        elif issue == "negative_rate":
            row["rate_per_kg_inr"] = -abs(row["rate_per_kg_inr"])
        elif issue == "negative_extra_charge":
            row["extra_charges_per_kg_inr"] = -0.25
            row["extra_charges_note"] = "bad extra charge"
        elif issue == "future_date":
            row["quote_date"] = "2099-01-01"
        elif issue == "invalid_date":
            row["quote_date"] = "2026-13-45"
        elif issue == "blank_origin":
            row["origin"] = None
        rows.append(row)
        manifest.append({"file": f"{car}_quotation_{month}.xlsx", "row_number": len(rows) + 1,
                         "issue_type": issue, "reason": reason})
    return manifest


def _write_manifest(path: Path, entries: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["file", "row_number", "issue_type", "reason"])
        w.writeheader()
        w.writerows(entries)


def _write_xlsx(path: Path, rows: list[dict]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Quotation"
    ws.append(COLUMNS)
    for r in rows:
        ws.append([r[c] for c in COLUMNS])
    wb.save(path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--shipments", type=Path, default=Path("data") / "sample" / "manufacturing_supply_chain_100k.csv")
    ap.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--as-of", type=date.fromisoformat, default=None)
    ap.add_argument("--overwrite", action="store_true")
    args = ap.parse_args(argv)
    res = generate_quotations(args.shipments, args.output_dir, seed=args.seed,
                              as_of=args.as_of, overwrite=args.overwrite)
    print(f"files={len(res.files)} good_rows={res.good_rows} customer_rows={res.customer_rows} bad_rows={res.bad_rows} "
          f"skipped_routes={res.skipped_routes}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
