"""A dbt project's models as jobs on the tables odd-collector already found.

odd-collector catalogues the warehouse's tables and, through its Superset
adapter, which dashboard reads which of them. What it cannot see is how a
mart got built from the raw tables: dbt ran a select in the same database and
left only the result behind. odd-collector does have a `dbt` adapter, but it
mints its own `//dbt/...` ODDRNs, so its models sit in a graph of their own
beside the Postgres tables the dashboards point at -- the chain from a raw
table to a dashboard stays broken (ADR 0014, *On upgrade*).

So this reads dbt's `manifest.json` and publishes each model as a
`DataTransformer` whose inputs and output are the **ODDRNs odd-collector's
`postgresql` adapter mints** for the same relations. The tables and views
stay the collector's; only the jobs between them are ours.

* A view or materialized view is `.../views/<name>`, everything else
  `.../tables/<name>`, because that is how the collector names them. dbt's
  `catalog.json` (`dbt docs generate`) says which a relation actually is;
  without it a model's materialisation decides and a source or seed counts as
  a table.
* An ephemeral model is no relation: its own inputs stand in for it.
* A relation the catalog does not have was never built, and an edge to it
  would point at nothing. It is named, not published -- a lineage that quietly
  lost an edge still looks complete.

    python integrations/odd/dbt_lineage.py --manifest target/manifest.json \\
        --catalog target/catalog.json --host db --url http://odd-platform:8080
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from odd_models.models import DataEntity, DataEntityType, DataTransformer
from oddrn_generator import PostgresqlGenerator

from core.runner import HOST
from integrations.odd.from_datacontract import ensure_datasource, post
from integrations.odd.mapper import entity_list

_RELATIONS = ("model", "seed", "snapshot", "source")
_VIEW_TYPES = {"view", "materialized view", "materialized_view"}


def _node(manifest: dict, unique_id: str) -> dict | None:
    return manifest["nodes"].get(unique_id) or manifest["sources"].get(unique_id)


def _is_view(node: dict, catalog: dict | None) -> bool | None:
    """Whether the collector calls this relation a view; None if it is not
    in the database at all (only knowable with a catalog)."""
    if catalog is not None:
        entry = (catalog.get("nodes", {}).get(node["unique_id"])
                 or catalog.get("sources", {}).get(node["unique_id"]))
        if entry is None:
            return None
        return str(entry["metadata"]["type"]).lower() in _VIEW_TYPES
    return node.get("config", {}).get("materialized") in _VIEW_TYPES


def oddrn(node: dict, host: str, catalog: dict | None) -> str | None:
    """The ODDRN odd-collector's postgresql adapter gives this relation."""
    view = _is_view(node, catalog)
    if view is None:
        return None
    path = "views" if view else "tables"
    name = node.get("identifier") or node.get("alias") or node["name"]
    return PostgresqlGenerator(
        host_settings=host, databases=node["database"], schemas=node["schema"],
        **{path: name}).get_oddrn_by_path(path)


def _parents(manifest: dict, unique_id: str) -> list[str]:
    """The relations a node reads, looking through ephemeral models."""
    out: list[str] = []
    for parent in manifest["parent_map"].get(unique_id, []):
        node = _node(manifest, parent)
        if node is None or node["resource_type"] not in _RELATIONS:
            continue
        if node.get("config", {}).get("materialized") == "ephemeral":
            out += [p for p in _parents(manifest, parent) if p not in out]
        elif parent not in out:
            out.append(parent)
    return out


def build(manifest: dict, host: str, catalog: dict | None = None
          ) -> tuple[list[DataEntity], dict[str, list[str]]]:
    """One job per built model with at least one input; and, per model, the
    relations that could not be placed in the catalogue."""
    entities, unresolved = [], {}
    for uid, node in manifest["nodes"].items():
        if node["resource_type"] not in ("model", "snapshot"):
            continue
        if node.get("config", {}).get("materialized") == "ephemeral":
            continue
        output = oddrn(node, host, catalog)
        inputs, missing = [], []
        for parent in _parents(manifest, uid):
            found = oddrn(_node(manifest, parent), host, catalog)
            (inputs if found else missing).append(found or parent)
        if output is None:
            missing.insert(0, uid)
        if missing:
            unresolved[uid] = missing
        if output is None or not inputs:
            continue
        entities.append(DataEntity(
            # Under our host, so a job is never mistaken for a collected table.
            oddrn=f"//datafletch/host/{HOST}/transformers/dbt_{node['name']}",
            name=node["name"],
            type=DataEntityType.JOB,
            metadata=None,
            data_transformer=DataTransformer(
                inputs=inputs, outputs=[output],
                sql=node.get("compiled_code") or node.get("raw_code"))))
    return entities, unresolved


def _load(path: str | None) -> dict | None:
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True, help="dbt's target/manifest.json")
    ap.add_argument("--catalog", help="dbt's target/catalog.json, from `dbt docs generate`")
    ap.add_argument("--host", default="db",
                    help="the host odd-collector's postgresql plugin names the warehouse by")
    ap.add_argument("--url", default="http://odd-platform:8080")
    ap.add_argument("--dry-run", action="store_true", help="print, publish nothing")
    a = ap.parse_args()

    entities, unresolved = build(_load(a.manifest), a.host, _load(a.catalog))
    for uid, missing in unresolved.items():
        print(f"  ! {uid}: cannot place {', '.join(missing)}")
    print(f"{len(entities)} model(s) as jobs, {len(unresolved)} with an unplaced relation")
    if a.dry_run or not entities:
        return
    ensure_datasource(a.url)
    post(a.url, entity_list(entities, HOST).model_dump(mode="json", exclude_none=True))
    print(f"published {len(entities)} transformer(s)")


if __name__ == "__main__":
    main()
