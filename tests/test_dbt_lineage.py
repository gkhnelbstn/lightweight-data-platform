"""dbt models as jobs on the collector's Postgres ODDRNs.

What is pinned: an edge lands on the exact ODDRN odd-collector's postgresql
adapter mints (tables vs views, host as configured), an ephemeral model is
looked through, tests and macros are not relations, and a relation the
database does not have is named rather than dropped.
"""
from __future__ import annotations

import pytest

pytest.importorskip("odd_models")
from integrations.odd.dbt_lineage import build, oddrn  # noqa: E402

PG = "//postgresql/host/db/databases/abc_bi/schemas"


def _model(name, schema, materialized, **extra):
    return {"unique_id": f"model.p.{name}", "resource_type": "model", "name": name,
            "alias": name, "database": "abc_bi", "schema": schema,
            "config": {"materialized": materialized}, "raw_code": f"select 1 -- {name}",
            **extra}


SOURCE = {"unique_id": "source.p.raw.orders", "resource_type": "source", "name": "orders",
          "identifier": "orders", "database": "abc_bi", "schema": "raw_siber"}

MANIFEST = {
    "nodes": {
        "model.p.stg_orders": _model("stg_orders", "stg_siber", "view"),
        "model.p.int_orders": _model("int_orders", "stg_siber", "ephemeral"),
        "model.p.mart_orders": _model("mart_orders", "analytics", "table",
                                      compiled_code="select * from stg"),
        "seed.p.region": {"unique_id": "seed.p.region", "resource_type": "seed",
                          "name": "region", "alias": "region", "database": "abc_bi",
                          "schema": "seeds", "config": {"materialized": "seed"}},
        "test.p.not_null": {"unique_id": "test.p.not_null", "resource_type": "test",
                            "name": "not_null", "config": {"materialized": "test"}},
    },
    "sources": {"source.p.raw.orders": SOURCE},
    "parent_map": {
        "model.p.stg_orders": ["source.p.raw.orders"],
        "model.p.int_orders": ["model.p.stg_orders"],
        "model.p.mart_orders": ["model.p.int_orders", "seed.p.region", "macro.p.x"],
        "test.p.not_null": ["model.p.mart_orders"],
    },
}


def _jobs(catalog=None):
    entities, unresolved = build(MANIFEST, "db", catalog)
    return {e.name: e.data_transformer for e in entities}, unresolved


def test_an_edge_lands_on_the_collectors_own_oddrn():
    jobs, unresolved = _jobs()
    assert jobs["stg_orders"].inputs == [f"{PG}/raw_siber/tables/orders"]
    assert jobs["stg_orders"].outputs == [f"{PG}/stg_siber/views/stg_orders"]
    assert not unresolved


def test_an_ephemeral_model_is_looked_through_not_published():
    jobs, _ = _jobs()
    assert "int_orders" not in jobs
    assert jobs["mart_orders"].inputs == [f"{PG}/stg_siber/views/stg_orders",
                                          f"{PG}/seeds/tables/region"]
    assert jobs["mart_orders"].outputs == [f"{PG}/analytics/tables/mart_orders"]


def test_the_job_carries_the_compiled_sql_when_there_is_one():
    jobs, _ = _jobs()
    assert jobs["mart_orders"].sql == "select * from stg"
    assert jobs["stg_orders"].sql.startswith("select 1")


def test_the_catalog_decides_table_or_view_over_the_materialisation():
    """A source dbt does not build can still be a view in the database."""
    catalog = {"nodes": {u: {"metadata": {"type": "BASE TABLE"}} for u in
                         ("model.p.stg_orders", "model.p.mart_orders", "seed.p.region")},
               "sources": {"source.p.raw.orders": {"metadata": {"type": "VIEW"}}}}
    jobs, unresolved = _jobs(catalog)
    assert jobs["stg_orders"].inputs == [f"{PG}/raw_siber/views/orders"]
    assert jobs["stg_orders"].outputs == [f"{PG}/stg_siber/tables/stg_orders"]
    assert not unresolved


def test_a_relation_the_database_lacks_is_named_not_dropped():
    catalog = {"nodes": {"model.p.mart_orders": {"metadata": {"type": "BASE TABLE"}},
                         "seed.p.region": {"metadata": {"type": "BASE TABLE"}}},
               "sources": {}}
    jobs, unresolved = _jobs(catalog)
    assert "stg_orders" not in jobs
    assert unresolved["model.p.stg_orders"] == ["model.p.stg_orders", "source.p.raw.orders"]
    # mart_orders keeps the edge it can place and names the one it cannot.
    assert jobs["mart_orders"].inputs == [f"{PG}/seeds/tables/region"]
    assert unresolved["model.p.mart_orders"] == ["model.p.stg_orders"]


def test_the_host_is_the_one_the_collector_was_given():
    assert oddrn(SOURCE, "warehouse.local", None) == (
        "//postgresql/host/warehouse.local/databases/abc_bi/schemas/raw_siber/tables/orders")
