import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import live_registry_diff


def test_flags_edge_present_live_but_missing_static(tmp_path):
    conn = db.get_db(tmp_path / "repo-map")
    conn.execute(
        "INSERT INTO modules (name, path, depends) VALUES (?, ?, ?)",
        ("sale_extra", "sale_extra", json.dumps(["base"])),
    )
    conn.commit()
    results = {
        # Realistic Odoo data: display_name (shortdesc) differs from the
        # technical name -- this is exactly what the buggy module_ref[1]
        # resolution got wrong.
        "ir.module.module": [
            {"id": 1, "name": "sale_extra", "state": "installed"}
        ],
        "ir.module.module.dependency": [
            {"module_id": [1, "Sale Extra Features"], "name": "base", "state": "installed"},
            {"module_id": [1, "Sale Extra Features"], "name": "sale", "state": "installed"},
        ],
    }
    report = live_registry_diff.diff_report(conn, results)
    assert {"module": "sale_extra", "depends_on": "sale"} in report["module_edges_missing_static"]


def test_no_mismatch_yields_empty_report(tmp_path):
    conn = db.get_db(tmp_path / "repo-map")
    conn.execute(
        "INSERT INTO modules (name, path, depends) VALUES (?, ?, ?)",
        ("m", "m", json.dumps(["base"])),
    )
    conn.commit()
    results = {
        # Realistic Odoo data: display_name ("M Custom Module") differs from
        # the technical name ("m") stored in the static modules table.
        "ir.module.module": [{"id": 1, "name": "m", "state": "installed"}],
        "ir.module.module.dependency": [
            {"module_id": [1, "M Custom Module"], "name": "base", "state": "installed"},
        ],
    }
    report = live_registry_diff.diff_report(conn, results)
    assert report["module_edges_missing_static"] == []
    assert report["module_edges_missing_live"] == []


def test_plain_string_module_id_resolves_correctly(tmp_path):
    # Real XML-RPC many2one fields are never returned as a plain string, but
    # the code keeps a defensive branch for it -- make sure it's exercised.
    conn = db.get_db(tmp_path / "repo-map")
    conn.execute(
        "INSERT INTO modules (name, path, depends) VALUES (?, ?, ?)",
        ("sale_extra", "sale_extra", json.dumps(["base", "sale"])),
    )
    conn.commit()
    results = {
        "ir.module.module": [{"id": 1, "name": "sale_extra", "state": "installed"}],
        "ir.module.module.dependency": [
            {"module_id": "sale_extra", "name": "base", "state": "installed"},
            {"module_id": "sale_extra", "name": "sale", "state": "installed"},
        ],
    }
    report = live_registry_diff.diff_report(conn, results)
    assert report["module_edges_missing_static"] == []
    assert report["module_edges_missing_live"] == []


def test_live_edge_for_module_absent_from_static_table_does_not_crash(tmp_path):
    # The live registry can report modules that were never vendored into the
    # local repo (no row in the static `modules` table at all). The diff
    # must not crash and must surface the edge as missing from static.
    conn = db.get_db(tmp_path / "repo-map")
    conn.execute(
        "INSERT INTO modules (name, path, depends) VALUES (?, ?, ?)",
        ("sale_extra", "sale_extra", json.dumps(["base"])),
    )
    conn.commit()
    results = {
        "ir.module.module": [
            {"id": 1, "name": "sale_extra", "state": "installed"},
            {"id": 2, "name": "third_party_only_module", "state": "installed"},
        ],
        "ir.module.module.dependency": [
            {"module_id": [1, "Sale Extra Features"], "name": "base", "state": "installed"},
            {"module_id": [2, "Third Party Only Module"], "name": "base", "state": "installed"},
        ],
    }
    report = live_registry_diff.diff_report(conn, results)
    assert {
        "module": "third_party_only_module",
        "depends_on": "base",
    } in report["module_edges_missing_static"]
