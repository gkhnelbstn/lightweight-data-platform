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
  `.../tables/<name>`, because that is how the collector names them. Before
  publishing, the relations the collector has catalogued are read from ODD,
  and that decides which of the two a relation is.
* An edge to a relation ODD does not have is named, not published. ODD would
  create it *hollow*, and on 0.29 a hollow view the collector later finds
  fails that collector's whole ingestion with a 500 (`oldAttr` is null in
  `DataTransformerAttributes`). It also means the model was not built yet, or
  the collector has not run since -- either way a lineage that quietly lost
  an edge still looks complete, so it is listed.
* An ephemeral model is no relation: its own inputs stand in for it.

    python integrations/odd/dbt_lineage.py --manifest target/manifest.json \\
        --host db --url http://odd-platform:8080
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from odd_models.models import DataEntity, DataEntityType, DataTransformer
from oddrn_generator import PostgresqlGenerator

from core.runner import HOST
from integrations.odd.entity_page import _get, _send
from integrations.odd.from_datacontract import ensure_datasource, post
from integrations.odd.mapper import entity_list

_RELATIONS = ("model", "seed", "snapshot", "source")
_VIEW_TYPES = {"view", "materialized_view"}


def _node(manifest: dict, unique_id: str) -> dict | None:
    return manifest["nodes"].get(unique_id) or manifest["sources"].get(unique_id)


def oddrn(node: dict, host: str, known: set[str] | None = None) -> str | None:
    """The ODDRN odd-collector's postgresql adapter gives this relation.

    With `known` -- what ODD holds -- the relation is whichever of table or
    view is there, and None if neither is. Without it, a model's
    materialisation decides and a source or seed counts as a table.
    """
    name = node.get("identifier") or node.get("alias") or node["name"]
    as_path = {path: PostgresqlGenerator(
        host_settings=host, databases=node["database"], schemas=node["schema"],
        **{path: name}).get_oddrn_by_path(path) for path in ("tables", "views")}
    if known is not None:
        return next((o for o in as_path.values() if o in known), None)
    view = node.get("config", {}).get("materialized") in _VIEW_TYPES
    return as_path["views" if view else "tables"]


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


def build(manifest: dict, host: str, known: set[str] | None = None
          ) -> tuple[list[DataEntity], dict[str, list[str]]]:
    """One job per built model with at least one input; and, per model, the
    relations that could not be placed in the catalogue."""
    entities, unresolved = [], {}
    for uid, node in manifest["nodes"].items():
        if node["resource_type"] not in ("model", "snapshot"):
            continue
        if node.get("config", {}).get("materialized") == "ephemeral":
            continue
        output = oddrn(node, host, known)
        inputs, missing = [], []
        for parent in _parents(manifest, uid):
            found = oddrn(_node(manifest, parent), host, known)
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


def catalogued(url: str, source_oddrn: str) -> set[str]:
    """The ODDRNs ODD holds, not hollow, for one collected data source.

    Search filtered on the data source lists them; it leaves hollow entities
    out. Its `hasNext` stays true past the last page, so the total decides.
    """
    base = url.rstrip("/")
    sources = _get(f"{base}/api/datasources?page=1&size=1000").get("items", [])
    ds = next((d["id"] for d in sources if d["oddrn"] == source_oddrn), None)
    if ds is None:
        raise SystemExit(f"ODD has no data source {source_oddrn}: run odd-collector first")
    sid = _send(f"{base}/api/search", {"query": "", "filters": {
        "datasources": [{"entity_id": ds, "selected": True}]}})["search_id"]
    found: list[str] = []
    page = 1
    while True:
        results = _get(f"{base}/api/search/{sid}/results?page={page}&size=100")
        found += [i["oddrn"] for i in results.get("items", [])]
        if not results.get("items") or len(found) >= results["page_info"]["total"]:
            return set(found)
        page += 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", required=True, help="dbt's target/manifest.json")
    ap.add_argument("--host", default="db",
                    help="the host odd-collector's postgresql plugin names the warehouse by")
    ap.add_argument("--url", default="http://odd-platform:8080")
    ap.add_argument("--dry-run", action="store_true", help="print, publish nothing")
    ap.add_argument("--only", nargs="*", help="publish just these models (a first try)")
    a = ap.parse_args()

    manifest = json.loads(Path(a.manifest).read_text(encoding="utf-8"))
    databases = {n["database"] for n in manifest["nodes"].values() if n.get("database")}
    known: set[str] = set()
    for database in databases:
        known |= catalogued(a.url, PostgresqlGenerator(
            host_settings=a.host, databases=database).get_oddrn_by_path("databases"))
    entities, unresolved = build(manifest, a.host, known)
    if a.only:
        entities = [e for e in entities if e.name in a.only]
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
