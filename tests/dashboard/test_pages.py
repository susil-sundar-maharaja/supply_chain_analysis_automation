from supply_chain_analytics.dashboard.app import NAVIGATION


EXPECTED_PAGES = (
    "Executive Overview",
    "Manufacturing",
    "Inventory",
    "Delivery & Freight",
    "Customer & Product",
    "Data Quality",
    "AI Insights",
    "Run History",
)


def test_navigation_has_exact_eight_page_contract() -> None:
    assert tuple(title for title, _, _ in NAVIGATION) == EXPECTED_PAGES


def test_business_kpi_calls_are_confined_to_dashboard_query_adapter() -> None:
    from pathlib import Path

    package = Path(__file__).resolve().parents[2] / "src" / "supply_chain_analytics" / "dashboard"
    page_sources = (package / "pages").glob("*.py")
    for path in page_sources:
        source = path.read_text(encoding="utf-8")
        assert "supply_chain_analytics.kpi.queries" not in source
        assert "database.tables" not in source
        assert "create_engine(" not in source
