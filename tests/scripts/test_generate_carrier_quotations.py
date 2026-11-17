"""Behavioural tests for the synthetic transporter quotation generator (QUOTE-M1).

Seam: ``generate_quotations`` / ``main`` in scripts/generate_carrier_quotations.py,
driven with a small synthetic shipment CSV written to a tmp dir (never the 100K file).
"""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path

import openpyxl
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "generate_carrier_quotations", REPO_ROOT / "scripts" / "generate_carrier_quotations.py"
)
gen = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = gen
_spec.loader.exec_module(gen)

COLUMNS = [
    "carrier_id", "customer_id", "origin", "destination", "rate_per_kg_inr",
    "extra_charges_per_kg_inr", "extra_charges_note", "quote_date",
]
CARRIERS = [f"CAR{i:03d}" for i in range(1, 13)]
ORIGINS = ["Delhi", "Mumbai"]
DESTS = ["Pune", "Chennai"]
CUSTOMERS = ["CUS0001", "CUS0002", "CUS0003"]
START = date(2026, 1, 1)
DATA_MAX = START + timedelta(days=14)
AS_OF = date(2026, 12, 31)
FIELDS = ["shipment_id", "carrier_id", "customer_id", "origin", "destination", "pickup_date",
          "freight_cost", "shipped_quantity", "unit_weight_kg", "total_weight_kg", "freight_cost_per_kg"]


def base_cpk(ci: int, ri: int) -> float:
    return 10.0 + ci + ri * 2.0


def write_shipments(path: Path) -> None:
    """12 carriers x 4 routes x 15 shipments (3 customers x 5). Newest 10 cost the carrier/route
    base cost per kg, except the newest one is a 100x outlier; the oldest 5 cost 3x base."""
    rows = []
    n = 0
    for ci, car in enumerate(CARRIERS):
        ri = 0
        for o in ORIGINS:
            for d in DESTS:
                for k in range(15):
                    cpk = base_cpk(ci, ri)
                    if k < 5:
                        cpk *= 3
                    if k == 14:
                        cpk *= 100
                    n += 1
                    kg = 200.0
                    rows.append({
                        "shipment_id": f"SHP{n:07d}", "carrier_id": car, "customer_id": CUSTOMERS[k % 3],
                        "origin": o, "destination": d, "pickup_date": (START + timedelta(days=k)).isoformat(),
                        "freight_cost": round(cpk * kg, 2), "shipped_quantity": 100, "unit_weight_kg": 2.0,
                        "total_weight_kg": kg, "freight_cost_per_kg": cpk,
                    })
                ri += 1
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


@pytest.fixture()
def shipments(tmp_path: Path) -> Path:
    p = tmp_path / "shipments.csv"
    write_shipments(p)
    return p


def run(shipments: Path, out: Path, **kw):
    kw.setdefault("as_of", AS_OF)
    return gen.generate_quotations(shipments, out, **kw)


def read_xlsx(path: Path) -> tuple[list[str], list[dict]]:
    ws = openpyxl.load_workbook(path).active
    rows = list(ws.iter_rows(values_only=True))
    header = list(rows[0])
    return header, [dict(zip(header, r)) for r in rows[1:]]


def base_files(out: Path) -> list[Path]:
    return sorted(p for p in out.glob("*.xlsx") if "_update_" not in p.name)


def update_files(out: Path) -> list[Path]:
    return sorted(out.glob("*_update_*.xlsx"))


def manifest(out: Path) -> list[dict]:
    with (out / "quotation_issue_manifest.csv").open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def parse_date(v):
    try:
        return date.fromisoformat(str(v))
    except ValueError:
        return None


def is_good(r: dict) -> bool:
    d = parse_date(r["quote_date"])
    rate, extra = r["rate_per_kg_inr"], r["extra_charges_per_kg_inr"] or 0
    return (r["carrier_id"] in CARRIERS and (not r["customer_id"] or r["customer_id"] in CUSTOMERS)
            and bool(r["origin"]) and bool(r["destination"])
            and isinstance(rate, (int, float)) and rate > 0 and extra >= 0
            and d is not None and d <= AS_OF)


def good_rows(rows: list[dict]) -> list[dict]:
    return [r for r in rows if is_good(r)]


def all_in(r: dict) -> float:
    return round(r["rate_per_kg_inr"] + (r["extra_charges_per_kg_inr"] or 0), 2)


def test_one_file_per_carrier_with_exact_columns_and_all_customer_rows(shipments, tmp_path):
    out = tmp_path / "out"
    run(shipments, out)
    files = base_files(out)
    assert [f.name for f in files] == [f"{c}_quotation_2026-01.xlsx" for c in CARRIERS]
    header, rows = read_xlsx(files[0])
    assert header == COLUMNS
    all_cust = [r for r in good_rows(rows) if not r["customer_id"]]
    assert len(all_cust) == 4  # one per served route


def test_all_in_rate_tracks_latest_10_median_and_ignores_outlier(shipments, tmp_path):
    out = tmp_path / "out"
    run(shipments, out)
    for ci, car in enumerate(CARRIERS):
        _, rows = read_xlsx(out / f"{car}_quotation_2026-01.xlsx")
        by_route = {(r["origin"], r["destination"]): all_in(r) for r in good_rows(rows) if not r["customer_id"]}
        ri = 0
        for o in ORIGINS:
            for d in DESTS:
                expected = base_cpk(ci, ri)  # median of newest 10 (9 equal + 1 outlier, older 5 excluded)
                assert abs(by_route[(o, d)] - expected) <= expected * 0.05 + 0.025 + 1e-9
                ri += 1


def test_same_seed_gives_identical_content_and_other_seed_differs(shipments, tmp_path):
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    run(shipments, a)
    run(shipments, b)
    run(shipments, c, seed=gen.DEFAULT_SEED + 1)
    def content(d):
        return {f.name: read_xlsx(f)[1] for f in sorted(d.glob("*.xlsx"))} | {
            "manifest": (d / "quotation_issue_manifest.csv").read_text(encoding="utf-8")}
    assert content(a) == content(b)
    assert content(a) != content(c)


def test_customer_rows_are_2_to_8_percent_below_all_customer_rate(shipments, tmp_path):
    out = tmp_path / "out"
    run(shipments, out)
    for car in CARRIERS:
        _, rows = read_xlsx(out / f"{car}_quotation_2026-01.xlsx")
        good = good_rows(rows)
        general = {(r["origin"], r["destination"]): all_in(r) for r in good if not r["customer_id"]}
        specific = [r for r in good if r["customer_id"]]
        assert 1 <= len(specific) <= 15
        for r in specific:
            ref = general[(r["origin"], r["destination"])]
            assert all_in(r) < ref
            assert all_in(r) >= ref * 0.92 - 0.05 - 1e-9
            assert all_in(r) <= ref * 0.98 + 1e-9


def test_half_the_carriers_split_base_and_extra_the_rest_all_inclusive(shipments, tmp_path):
    out = tmp_path / "out"
    run(shipments, out)
    split, inclusive = [], []
    for car in CARRIERS:
        _, rows = read_xlsx(out / f"{car}_quotation_2026-01.xlsx")
        good = good_rows(rows)
        extras = [(r["extra_charges_per_kg_inr"] or 0) for r in good]
        if all(e == 0 for e in extras):
            assert {r["extra_charges_note"] for r in good} == {"all inclusive"}
            inclusive.append(car)
        else:
            split.append(car)
            for r in good:
                total = r["rate_per_kg_inr"] + r["extra_charges_per_kg_inr"]
                assert r["extra_charges_per_kg_inr"] > 0 and r["extra_charges_note"] != "all inclusive"
                assert 0.80 - 0.03 <= r["rate_per_kg_inr"] / total <= 0.92 + 0.03
                assert abs(total * 20 - round(total * 20)) < 1e-6  # all-in is a multiple of 0.05
    assert len(split) == 6 and len(inclusive) == 6


def test_bad_rows_are_appended_and_exactly_match_the_manifest(shipments, tmp_path):
    out = tmp_path / "out"
    res = run(shipments, out)
    man = manifest(out)
    assert 8 <= len(man) <= 12 and res.bad_rows == len(man)
    assert {m["issue_type"] for m in man} >= {
        "unknown_carrier", "unknown_customer", "zero_rate", "negative_rate", "negative_extra_charge",
        "future_date", "invalid_date", "blank_origin"}
    assert len({m["file"] for m in man}) >= 2  # spread over several files
    flagged = {(m["file"], int(m["row_number"])) for m in man}
    assert all(m["reason"] for m in man)
    found = set()
    for f in base_files(out):
        _, rows = read_xlsx(f)
        for i, r in enumerate(rows):
            if not is_good(r):
                found.add((f.name, i + 2))  # Excel row: header is row 1
    assert found == flagged
    by_type = {}
    for m in man:
        _, rows = read_xlsx(out / m["file"])
        by_type.setdefault(m["issue_type"], []).append(rows[int(m["row_number"]) - 2])
    assert by_type["unknown_carrier"][0]["carrier_id"] not in CARRIERS
    assert by_type["zero_rate"][0]["rate_per_kg_inr"] == 0
    assert by_type["negative_rate"][0]["rate_per_kg_inr"] < 0
    assert by_type["negative_extra_charge"][0]["extra_charges_per_kg_inr"] < 0
    assert by_type["future_date"][0]["quote_date"] == "2099-01-01"
    assert by_type["invalid_date"][0]["quote_date"] == "2026-13-45"
    assert not by_type["blank_origin"][0]["origin"]
    assert by_type["unknown_customer"][0]["customer_id"] not in CUSTOMERS


def test_good_quote_dates_fall_in_28_days_up_to_data_max(shipments, tmp_path):
    out = tmp_path / "out"
    run(shipments, out)
    for f in base_files(out):
        _, rows = read_xlsx(f)
        for r in good_rows(rows):
            d = parse_date(r["quote_date"])
            assert DATA_MAX - timedelta(days=27) <= d <= DATA_MAX


def test_two_update_files_change_rates_of_existing_keys_with_later_date(shipments, tmp_path):
    out = tmp_path / "out"
    run(shipments, out)
    ups = update_files(out)
    assert len(ups) == 2
    key = lambda r: (r["carrier_id"], r["customer_id"] or "", r["origin"], r["destination"])  # noqa: E731
    for f in ups:
        car = f.name.split("_")[0]
        assert f.name == f"{car}_quotation_update_2026-01.xlsx"
        header, rows = read_xlsx(f)
        assert header == COLUMNS and 8 <= len(rows) <= 12
        _, base_rows = read_xlsx(out / f"{car}_quotation_2026-01.xlsx")
        base = {key(r): all_in(r) for r in good_rows(base_rows)}
        for r in rows:
            assert is_good(r) and r["carrier_id"] == car
            assert parse_date(r["quote_date"]) == DATA_MAX + timedelta(days=14)
            assert key(r) in base and all_in(r) != base[key(r)]


def test_fails_clearly_and_writes_nothing_when_a_quote_date_is_after_as_of(shipments, tmp_path):
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="as-of"):
        run(shipments, out, as_of=DATA_MAX + timedelta(days=3))  # update files are dated +14 days
    assert not out.exists() or not any(out.iterdir())


def test_refuses_to_overwrite_existing_outputs_unless_asked(shipments, tmp_path):
    out = tmp_path / "out"
    run(shipments, out)
    target = out / f"{CARRIERS[0]}_quotation_2026-01.xlsx"
    before = target.read_bytes()
    with pytest.raises(FileExistsError):
        run(shipments, out)
    assert target.read_bytes() == before
    run(shipments, out, overwrite=True)  # explicit flag allows it


def test_source_csv_is_never_modified(shipments, tmp_path):
    digest = lambda: hashlib.sha256(shipments.read_bytes()).hexdigest()  # noqa: E731
    before = digest()
    run(shipments, tmp_path / "out")
    assert digest() == before


def test_cli_prints_summary_and_returns_zero(shipments, tmp_path, capsys):
    out = tmp_path / "out"
    code = gen.main(["--shipments", str(shipments), "--output-dir", str(out), "--as-of", "2026-12-31"])
    text = capsys.readouterr().out
    assert code == 0
    assert "files=14" in text and "bad_rows=10" in text and "customer_rows=" in text


# ---------------------------------------------------------------------------
# Review fixes (QUOTE-M1 advisor findings): small hand-built shipment files
# ---------------------------------------------------------------------------
def ship(n: int, cust: str, day: int, cpk: float | None, *, car: str = "CAR001", o: str = "Delhi",
         d: str = "Pune", date_text: str | None = None) -> dict:
    """One shipment of 100 units x 2.0 kg (200 kg); cpk None means a missing freight_cost."""
    return {
        "shipment_id": f"SHP{n:07d}", "carrier_id": car, "customer_id": cust, "origin": o, "destination": d,
        "pickup_date": date_text or (START + timedelta(days=day)).isoformat(),
        "freight_cost": "" if cpk is None else round(cpk * 200.0, 2), "shipped_quantity": 100,
        "unit_weight_kg": 2.0, "total_weight_kg": 200.0, "freight_cost_per_kg": cpk if cpk is not None else "",
    }


def write_rows(path: Path, rows: list[dict]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    return path


def general_quotes(out: Path, car: str = "CAR001") -> dict:
    _, rows = read_xlsx([p for p in base_files(out) if p.name.startswith(car)][0])
    return {(r["origin"], r["destination"]): all_in(r) for r in good_rows(rows) if not r["customer_id"]}


def test_latest_10_are_chosen_first_then_ineligible_rows_are_skipped(tmp_path):
    rows = []
    n = 0
    # Delhi->Pune: newest 10 = 4 eligible at 100/kg + 6 with missing cost; 5 older eligible at 20/kg.
    for k in range(15):
        n += 1
        newest10 = k >= 5
        eligible_new = newest10 and k >= 11
        cpk = 100.0 if eligible_new else (None if newest10 else 20.0)
        rows.append(ship(n, "CUS0001", k, cpk))
    # Delhi->Chennai: newest 10 all ineligible, older 5 eligible: no all-customers quote at all.
    for k in range(15):
        n += 1
        rows.append(ship(n, "CUS0001", k, None if k >= 5 else 20.0, d="Chennai"))
    csv_path = write_rows(tmp_path / "s.csv", rows)
    out = tmp_path / "out"
    res = run(csv_path, out)
    quotes = general_quotes(out)
    assert set(quotes) == {("Delhi", "Pune")}  # route with no eligible row in its newest 10 is skipped
    assert abs(quotes[("Delhi", "Pune")] - 100.0) <= 100.0 * 0.05 + 0.025 + 1e-9  # not back-filled with older 20/kg
    assert res.skipped_routes == 1


def test_unparseable_pickup_date_is_excluded_before_the_latest_10_like_a_null_date(tmp_path):
    rows = [ship(1, "CUS0001", 0, 50.0), ship(2, "CUS0001", 1, 50.0), ship(3, "CUS0001", 2, 50.0),
            ship(4, "CUS0001", 3, 900.0, date_text="2026-13-45")]
    out = tmp_path / "out"
    run(write_rows(tmp_path / "s.csv", rows), out)
    quote = general_quotes(out)[("Delhi", "Pune")]
    assert abs(quote - 50.0) <= 50.0 * 0.05 + 0.025 + 1e-9


DEFECT_OF_ISSUE = {
    "unknown_carrier": "carrier", "unknown_customer": "customer", "zero_rate": "rate", "negative_rate": "rate",
    "negative_extra_charge": "extra", "future_date": "date", "invalid_date": "date", "blank_origin": "origin",
}


def defects(r: dict) -> set[str]:
    found = set()
    if r["carrier_id"] not in CARRIERS:
        found.add("carrier")
    if r["customer_id"] and r["customer_id"] not in CUSTOMERS:
        found.add("customer")
    if not (isinstance(r["rate_per_kg_inr"], (int, float)) and r["rate_per_kg_inr"] > 0):
        found.add("rate")
    if (r["extra_charges_per_kg_inr"] or 0) < 0:
        found.add("extra")
    d = parse_date(r["quote_date"])
    if d is None or d > AS_OF:
        found.add("date")
    if not r["origin"]:
        found.add("origin")
    return found


@pytest.mark.parametrize("seed", range(40))
def test_every_bad_row_has_exactly_one_defect_matching_its_manifest_reason(shipments, tmp_path, seed):
    out = tmp_path / "out"
    run(shipments, out, seed=seed)
    for m in manifest(out):
        _, rows = read_xlsx(out / m["file"])
        row = rows[int(m["row_number"]) - 2]
        assert defects(row) == {DEFECT_OF_ISSUE[m["issue_type"]]}, (m, row)


def test_overwrite_removes_only_this_generators_previous_files_and_leaves_no_temp_files(shipments, tmp_path):
    out = tmp_path / "out"
    run(shipments, out)
    stale_quote = out / "CAR099_quotation_2025-01.xlsx"
    stale_update = out / "CAR001_quotation_update_2025-12.xlsx"
    unrelated = [out / "notes.txt", out / "CAR001_other.xlsx", out / "readme_quotation_2025.xlsx"]
    for p in [stale_quote, stale_update, *unrelated]:
        p.write_bytes(b"old")
    res = run(shipments, out, overwrite=True)
    assert not stale_quote.exists() and not stale_update.exists()
    assert all(p.read_bytes() == b"old" for p in unrelated)
    assert sorted(p.name for p in out.iterdir()) == sorted(
        [p.name for p in res.files] + ["quotation_issue_manifest.csv"] + [p.name for p in unrelated])
    assert (out / "quotation_issue_manifest.csv").stat().st_size > 0


def test_customer_specific_quotes_only_use_pairs_with_at_least_5_eligible_shipments(tmp_path):
    rows, n = [], 0
    for cust, eligible, blank in (("CUS0001", 5, 0), ("CUS0002", 4, 3), ("CUS0003", 3, 0)):
        for k in range(eligible + blank):
            n += 1
            rows.append(ship(n, cust, k, 30.0 if k < eligible else None))
    out = tmp_path / "out"
    run(write_rows(tmp_path / "s.csv", rows), out)
    _, quoted = read_xlsx([p for p in base_files(out) if p.name.startswith("CAR001")][0])
    specific = {r["customer_id"] for r in good_rows(quoted) if r["customer_id"]}
    assert specific == {"CUS0001"}  # CUS0002 has 7 shipments but only 4 eligible; CUS0003 has 3


def test_all_in_quote_is_a_typical_price_median_not_the_outlier_sensitive_ratio_of_sums(tmp_path):
    # Latest 10 on the route: nine shipments at 40/kg and one at 4000/kg (all 200 kg).
    rows = [ship(k + 1, "CUS0001", k, 4000.0 if k == 14 else 40.0) for k in range(15)]
    out = tmp_path / "out"
    run(write_rows(tmp_path / "s.csv", rows), out)
    quote = general_quotes(out)[("Delhi", "Pune")]
    ratio_of_sums = (9 * 40.0 + 4000.0) / 10  # what the chatbot's actual rate would be: 436.0 per kg
    assert abs(quote - 40.0) <= 40.0 * 0.05 + 0.025 + 1e-9
    assert quote < ratio_of_sums * 0.2
