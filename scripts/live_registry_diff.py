"""Diffs the static module-dependency graph against live ir.module.module
+ ir.module.module.dependency reads Claude fetched via the existing MCP
tool. v1 scope is module-edges only (highest-value, per design spec) —
model/field/view diffing is documented future work, not stubbed here."""
import json
import sqlite3


def diff_report(conn: sqlite3.Connection, results: dict) -> dict:
    static_edges: set[tuple[str, str]] = set()
    for row in conn.execute("SELECT name, depends FROM modules"):
        module_name, depends_json = row
        for dep in json.loads(depends_json):
            static_edges.add((module_name, dep))

    # ir.module.module's search_read rows (Task 10's query plan) implicitly
    # include "id" alongside the requested fields on every row. Build an
    # id -> technical name lookup so many2one module_id refs can be resolved
    # correctly instead of trusting their display name.
    id_to_name = {row["id"]: row["name"] for row in results.get("ir.module.module", [])}

    live_edges: set[tuple[str, str]] = set()
    for row in results.get("ir.module.module.dependency", []):
        module_ref = row.get("module_id")
        if isinstance(module_ref, list):
            # Odoo's search_read returns many2one fields as [id, display_name].
            # ir.module.module sets _rec_name = "shortdesc", so display_name
            # here is a human-readable title (e.g. "Sales"), NOT the
            # technical name (e.g. "sale") -- resolve the id instead. Fall
            # back to the display name only if the id is missing from the
            # lookup (shouldn't normally happen, since Task 10's plan queries
            # all modules with no domain filter, but degrade gracefully
            # rather than crashing or silently dropping the edge).
            module_name = id_to_name.get(module_ref[0], module_ref[1])
        else:
            # Real XML-RPC many2one fields are never returned as a plain
            # string, but keep this branch for robustness/defensive coding.
            module_name = module_ref
        live_edges.add((module_name, row["name"]))

    missing_static = live_edges - static_edges
    missing_live = static_edges - live_edges

    return {
        "module_edges_missing_static": [
            {"module": m, "depends_on": d} for m, d in sorted(missing_static)
        ],
        "module_edges_missing_live": [
            {"module": m, "depends_on": d} for m, d in sorted(missing_live)
        ],
    }
