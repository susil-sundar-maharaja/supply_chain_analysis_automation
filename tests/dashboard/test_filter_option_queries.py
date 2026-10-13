"""Real SQLAlchemy mapping-result regressions for dashboard filter options."""

from types import SimpleNamespace

import pytest
from sqlalchemy import Column, MetaData, Table, Text, create_engine, insert

from supply_chain_analytics.dashboard import queries


@pytest.fixture
def option_database(monkeypatch):
    metadata = MetaData()
    dimensions = SimpleNamespace(
        customers=Table(
            "customers", metadata,
            Column("customer_id", Text, primary_key=True),
            Column("customer_name", Text),
        ),
        products=Table(
            "products", metadata,
            Column("product_id", Text, primary_key=True),
            Column("product_category", Text),
        ),
        plants=Table("plants", metadata, Column("plant_id", Text, primary_key=True)),
        warehouses=Table("warehouses", metadata, Column("warehouse_id", Text, primary_key=True)),
        carriers=Table(
            "carriers", metadata,
            Column("carrier_id", Text, primary_key=True),
            Column("carrier_name", Text),
        ),
    )
    engine = create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(engine)
    monkeypatch.setattr(queries, "tables", dimensions)
    monkeypatch.setattr(queries, "get_engine", lambda: engine)
    try:
        yield engine, dimensions
    finally:
        engine.dispose()


def _populate(engine, dimensions) -> None:
    with engine.begin() as connection:
        connection.execute(insert(dimensions.customers), [
            {"customer_id": "C-2", "customer_name": "Beta Works"},
            {"customer_id": "C-3", "customer_name": None},
            {"customer_id": "C-1", "customer_name": "Alpha Works"},
        ])
        connection.execute(insert(dimensions.products), [
            {"product_id": "PR-2", "product_category": "Zeta"},
            {"product_id": "PR-3", "product_category": "Alpha"},
            {"product_id": "PR-1", "product_category": "Alpha"},
            {"product_id": "PR-4", "product_category": None},
        ])
        connection.execute(insert(dimensions.plants), [
            {"plant_id": "P-2"}, {"plant_id": "P-1"},
        ])
        connection.execute(insert(dimensions.warehouses), [
            {"warehouse_id": "W-2"}, {"warehouse_id": "W-1"},
        ])
        connection.execute(insert(dimensions.carriers), [
            {"carrier_id": "CA-2", "carrier_name": None},
            {"carrier_id": "CA-1", "carrier_name": "Atlas Freight"},
        ])


BASE_OPTIONS = {
    "customers": (
        ("C-1", "Alpha Works"),
        ("C-2", "Beta Works"),
        ("C-3", "C-3"),
    ),
    "categories": ("Alpha", "Zeta"),
}


@pytest.mark.parametrize(
    ("page", "extra"),
    [
        ("Executive Overview", {}),
        ("Manufacturing", {"plants": (("P-1", "P-1"), ("P-2", "P-2"))}),
        ("Inventory", {"warehouses": (("W-1", "W-1"), ("W-2", "W-2"))}),
        ("Delivery & Freight", {"carriers": (("CA-1", "Atlas Freight"), ("CA-2", "CA-2"))}),
        ("Customer & Product", {}),
    ],
)
def test_populated_page_filter_options_use_named_mappings(option_database, page, extra) -> None:
    engine, dimensions = option_database
    _populate(engine, dimensions)

    assert queries.get_filter_options.__wrapped__(page) == BASE_OPTIONS | extra


@pytest.mark.parametrize(
    ("page", "keys"),
    [
        ("Executive Overview", ("customers", "categories")),
        ("Manufacturing", ("customers", "categories", "plants")),
        ("Inventory", ("customers", "categories", "warehouses")),
        ("Delivery & Freight", ("customers", "categories", "carriers")),
    ],
)
def test_empty_page_filter_options(option_database, page, keys) -> None:
    assert queries.get_filter_options.__wrapped__(page) == {key: () for key in keys}


def test_individual_filter_option_queries_use_named_mappings(option_database) -> None:
    engine, dimensions = option_database
    _populate(engine, dimensions)

    assert queries.get_plant_options.__wrapped__() == (("P-1", "P-1"), ("P-2", "P-2"))
    assert queries.get_warehouse_options.__wrapped__() == (("W-1", "W-1"), ("W-2", "W-2"))
    assert queries.get_customer_options.__wrapped__() == BASE_OPTIONS["customers"]
    assert queries.get_product_category_options.__wrapped__() == BASE_OPTIONS["categories"]
    assert queries.get_carrier_options.__wrapped__() == (("CA-1", "Atlas Freight"), ("CA-2", "CA-2"))


def test_individual_filter_option_queries_handle_empty_tables(option_database) -> None:
    assert queries.get_plant_options.__wrapped__() == ()
    assert queries.get_warehouse_options.__wrapped__() == ()
    assert queries.get_customer_options.__wrapped__() == ()
    assert queries.get_product_category_options.__wrapped__() == ()
    assert queries.get_carrier_options.__wrapped__() == ()
