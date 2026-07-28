import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import odoo_module_graph


def _make_module(root, name, depends):
    mod_dir = root / name
    mod_dir.mkdir(parents=True)
    manifest = mod_dir / "__manifest__.py"
    manifest.write_text(
        "{\n    'name': '%s',\n    'depends': %r,\n}\n" % (name, depends)
    )
    return manifest


def test_build_reads_manifest_depends(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_module(repo, "sale_extra", ["sale", "base"])
    conn = db.get_db(tmp_path / "repo-map")

    odoo_module_graph.build(repo, ["sale_extra/__manifest__.py"], conn)

    row = conn.execute(
        "SELECT name, path, depends FROM modules WHERE name='sale_extra'"
    ).fetchone()
    assert row is not None
    name, path, depends_json = row
    assert path == "sale_extra"
    assert json.loads(depends_json) == ["sale", "base"]


def test_build_is_idempotent_on_rerun(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _make_module(repo, "m1", ["base"])
    conn = db.get_db(tmp_path / "repo-map")
    odoo_module_graph.build(repo, ["m1/__manifest__.py"], conn)
    odoo_module_graph.build(repo, ["m1/__manifest__.py"], conn)
    count = conn.execute("SELECT COUNT(*) FROM modules WHERE name='m1'").fetchone()[0]
    assert count == 1


def test_ignores_changed_files_that_are_not_manifests(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "some_module").mkdir()
    conn = db.get_db(tmp_path / "repo-map")
    odoo_module_graph.build(repo, ["some_module/models/sale.py"], conn)
    count = conn.execute("SELECT COUNT(*) FROM modules").fetchone()[0]
    assert count == 0


def test_build_skips_malformed_manifest_but_keeps_processing_others(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    # Malformed: invalid Python syntax (SyntaxError on ast.parse).
    broken_dir = repo / "broken_module"
    broken_dir.mkdir()
    (broken_dir / "__manifest__.py").write_text("{\n    'name': 'broken',\n    'depends': [\n")
    # Valid manifest in the same batch.
    _make_module(repo, "sale_extra", ["sale", "base"])
    conn = db.get_db(tmp_path / "repo-map")

    odoo_module_graph.build(
        repo,
        ["broken_module/__manifest__.py", "sale_extra/__manifest__.py"],
        conn,
    )

    broken_row = conn.execute(
        "SELECT name FROM modules WHERE name='broken_module'"
    ).fetchone()
    assert broken_row is None

    row = conn.execute(
        "SELECT name, path, depends FROM modules WHERE name='sale_extra'"
    ).fetchone()
    assert row is not None
    name, path, depends_json = row
    assert path == "sale_extra"
    assert json.loads(depends_json) == ["sale", "base"]
