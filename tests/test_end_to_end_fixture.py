import os
import site
import subprocess
import sys
import json
from pathlib import Path


SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"

# tree_sitter_javascript/tree_sitter_python (used by owl_components.py and
# symbol_graph.py) are installed under the real user's site-packages
# (~/.local/lib/.../site-packages), which is derived from $HOME. This test
# fakes $HOME so db.get_repo_map_dir() (Path.home()-based) doesn't touch the
# real ~/.claude/projects tree, but that same fake $HOME also breaks the
# *subprocess's* ability to find those user-site packages. Forwarding the
# real user site-packages dir via PYTHONPATH keeps imports working without
# affecting what db.get_repo_map_dir() resolves to. (Same fix as
# test_query_map.py's _cli_env, needed here for the same reason.)
_REAL_USER_SITE = site.getusersitepackages()


def _cli_env(fake_home):
    return {**os.environ, "HOME": str(fake_home), "PYTHONPATH": _REAL_USER_SITE}


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _build_fixture_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "sale").mkdir(parents=True)
    (repo / "sale" / "__manifest__.py").write_text("{'name': 'sale', 'depends': ['base']}\n")
    (repo / "sale_extra").mkdir(parents=True)
    (repo / "sale_extra" / "__manifest__.py").write_text(
        "{'name': 'sale_extra', 'depends': ['sale']}\n"
    )
    (repo / "sale_extra" / "models").mkdir()
    (repo / "sale_extra" / "models" / "sale_order.py").write_text(
        "from odoo import models, fields\n\n"
        "class SaleOrder(models.Model):\n"
        "    _inherit = 'sale.order'\n"
        "    x_extra = fields.Char()\n"
    )
    # No JS/OWL anywhere in this fixture -- simulates an Odoo-12-style module.
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def test_full_rebuild_populates_odoo_layer_and_leaves_owl_empty(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _build_fixture_repo(tmp_path)

    rebuild = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "query_map.py"), "rebuild", "--repo", str(repo)],
        capture_output=True, text=True, env=_cli_env(fake_home),
    )
    assert rebuild.returncode == 0, rebuild.stderr

    impact = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "query_map.py"), "module-impact", "sale", "--repo", str(repo)],
        capture_output=True, text=True, env=_cli_env(fake_home),
    )
    data = json.loads(impact.stdout)
    assert "sale_extra" in data["depended_on_by"]

    sys.path.insert(0, str(SCRIPTS_DIR))
    import db as db_module
    conn = db_module.get_db(db_module.get_repo_map_dir(repo))
    model_row = conn.execute(
        "SELECT model_name FROM models WHERE kind='inherit'"
    ).fetchone()
    assert model_row == ("sale.order",)

    owl_count = conn.execute("SELECT COUNT(*) FROM owl_component").fetchone()[0]
    assert owl_count == 0  # correct: no OWL in this fixture, not a bug
