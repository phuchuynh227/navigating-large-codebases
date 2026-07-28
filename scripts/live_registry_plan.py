"""Emits the exact read-only search_read calls needed to cross-check the
static graph against a live Odoo registry. Does NOT perform any network
call itself (see Task 10 header note) — Claude executes these via the
user's configured Odoo MCP tool's instance_call_read, then Task 11 (
live_registry_diff.py) consumes the results."""
import json
import sqlite3
from pathlib import Path


def build_query_plan(conn: sqlite3.Connection, instance_map_path: Path, repo_root: Path) -> dict | None:
    if not instance_map_path.exists():
        return None
    instance_map = json.loads(instance_map_path.read_text())
    instance = instance_map.get(str(repo_root.resolve()))
    if instance is None:
        return None

    model_names = [row[0] for row in conn.execute("SELECT DISTINCT model_name FROM models")]

    calls = [
        {"model": "ir.module.module", "domain": [], "fields": ["name", "state", "latest_version"]},
        {"model": "ir.module.module.dependency", "domain": [], "fields": ["module_id", "name", "depend_id", "state"]},
        {"model": "ir.model", "domain": [["model", "in", model_names]], "fields": ["id", "model", "name", "state", "modules"]},
        {"model": "ir.model.data", "domain": [["model", "=", "ir.model"]], "fields": ["name", "module", "model", "res_id"]},
        {"model": "ir.model.fields", "domain": [["model", "in", model_names]], "fields": ["model", "name", "ttype", "relation", "relation_field", "store", "compute", "modules"]},
        {"model": "ir.ui.view", "domain": [["model", "in", model_names]], "fields": ["id", "name", "model", "type", "inherit_id", "mode", "priority", "active", "key"]},
    ]
    return {"instance": instance, "calls": calls}
