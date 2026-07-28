import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import live_registry_plan


def test_plan_includes_core_metadata_models(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    instance_map = tmp_path / "instance-map.json"
    instance_map.write_text(json.dumps({str(repo_root.resolve()): "localhost:8071"}))
    conn = db.get_db(tmp_path / "repo-map")
    plan = live_registry_plan.build_query_plan(conn, instance_map, repo_root)
    assert plan["instance"] == "localhost:8071"
    models_requested = {c["model"] for c in plan["calls"]}
    assert {"ir.module.module", "ir.module.module.dependency", "ir.model",
            "ir.model.data", "ir.model.fields", "ir.ui.view"} <= models_requested


def test_no_instance_configured_returns_none(tmp_path):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    instance_map = tmp_path / "instance-map.json"
    instance_map.write_text(json.dumps({}))
    conn = db.get_db(tmp_path / "repo-map")
    plan = live_registry_plan.build_query_plan(conn, instance_map, repo_root)
    assert plan is None
