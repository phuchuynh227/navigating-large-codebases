import json
import os
import re
import shutil
import site
import subprocess
import sys
from pathlib import Path

import pytest
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import query_map


SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"

# tree_sitter_javascript/tree_sitter_python (used by owl_components.py and
# symbol_graph.py) are installed under the real user's site-packages
# (~/.local/lib/.../site-packages), which is derived from $HOME. Tests below
# fake $HOME so db.get_repo_map_dir() (Path.home()-based) doesn't touch the
# real ~/.claude/projects tree, but that same fake $HOME also breaks the
# *subprocess's* ability to find those user-site packages. Forwarding the
# real user site-packages dir via PYTHONPATH keeps imports working without
# affecting what db.get_repo_map_dir() resolves to.
_REAL_USER_SITE = site.getusersitepackages()


def _cli_env(fake_home):
    return {**os.environ, "HOME": str(fake_home), "PYTHONPATH": _REAL_USER_SITE}


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _head_sha(repo):
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def _init_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "t")
    (repo / "m" / "__manifest__.py").write_text("{'name': 'm', 'depends': ['base']}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def test_rebuild_then_module_impact_via_cli(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_repo(tmp_path)

    rebuild = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "query_map.py"), "rebuild", "--repo", str(repo)],
        capture_output=True, text=True, env=_cli_env(fake_home),
    )
    assert rebuild.returncode == 0, rebuild.stderr

    result = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "query_map.py"), "module-impact", "m", "--repo", str(repo)],
        capture_output=True, text=True, env=_cli_env(fake_home),
    )
    assert result.returncode == 0, result.stderr
    assert "m" in result.stdout


def _init_multi_language_repo(tmp_path):
    """A fixture repo spanning all layers the rebuild orchestrator wires
    together: two Odoo modules (manifest depends), a Python model, a
    Python call site, an ir.ui.view record, a QWeb/OWL template bundle,
    and an OWL component with a registry.category(...).add(...) call.
    Also carries 3 commits that touch two files together, to clear
    co_change's MIN_SHARED_REVS=3 threshold."""
    repo = tmp_path / "multirepo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "t")

    (repo / "module_a" / "models").mkdir(parents=True)
    (repo / "module_a" / "__manifest__.py").write_text(
        "{'name': 'module_a', 'depends': ['base']}\n"
    )
    (repo / "module_a" / "models" / "thing.py").write_text(
        "from odoo import models\n\n"
        "class Thing(models.Model):\n"
        "    _name = 'module_a.thing'\n"
    )

    (repo / "module_b" / "models").mkdir(parents=True)
    (repo / "module_b" / "views").mkdir(parents=True)
    (repo / "module_b" / "static" / "src" / "xml").mkdir(parents=True)
    (repo / "module_b" / "static" / "src" / "js").mkdir(parents=True)
    (repo / "module_b" / "__manifest__.py").write_text(
        "{'name': 'module_b', 'depends': ['module_a', 'base']}\n"
    )
    (repo / "module_b" / "models" / "util.py").write_text(
        "def do_something():\n"
        "    return 1\n"
    )
    (repo / "module_b" / "models" / "caller.py").write_text(
        "from module_b.models import util\n\n"
        "def run():\n"
        "    return util.do_something()\n"
    )
    (repo / "module_b" / "views" / "thing_view.xml").write_text(
        "<odoo>\n"
        "  <record id=\"view_thing_form\" model=\"ir.ui.view\">\n"
        "    <field name=\"name\">module_a.thing.form</field>\n"
        "    <field name=\"model\">module_a.thing</field>\n"
        "  </record>\n"
        "</odoo>\n"
    )
    (repo / "module_b" / "static" / "src" / "xml" / "templates.xml").write_text(
        "<templates>\n"
        "  <t t-name=\"module_b.Template\">\n"
        "    <div>hello</div>\n"
        "  </t>\n"
        "  <t t-name=\"module_b.Wrapper\">\n"
        "    <t t-call=\"module_b.Template\"/>\n"
        "  </t>\n"
        "</templates>\n"
    )
    (repo / "module_b" / "static" / "src" / "js" / "component.js").write_text(
        "/** @odoo-module **/\n"
        "import { Component } from \"@odoo/owl\";\n"
        "import { registry } from \"@web/core/registry\";\n\n"
        "export class ThingWidget extends Component {\n"
        "    static template = \"module_b.Template\";\n"
        "    static components = {};\n"
        "}\n\n"
        "export class ParentWidget extends Component {\n"
        "    static template = \"module_b.Wrapper\";\n"
        "    static components = { ThingWidget };\n"
        "}\n\n"
        "registry.category(\"fields\").add(\"thing_widget\", ThingWidget);\n"
    )

    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")

    # Two more commits touching util.py + caller.py together -- the init
    # commit above is the 1st of the 3 shared commits co_change requires.
    util_path = repo / "module_b" / "models" / "util.py"
    caller_path = repo / "module_b" / "models" / "caller.py"
    for i in range(2):
        util_path.write_text(util_path.read_text() + f"# rev {i}\n")
        caller_path.write_text(caller_path.read_text() + f"# rev {i}\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", f"touch both rev {i}")

    return repo


def _run_cli(fake_home, repo, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "query_map.py"), *args, "--repo", str(repo)],
        capture_output=True, text=True, env=_cli_env(fake_home),
    )


def test_rebuild_populates_all_eight_layers_for_multi_language_repo(tmp_path, monkeypatch):
    """A single rebuild over a repo spanning Python/XML/JS must populate
    every layer's table (modules, models, views, qweb_template,
    owl_component, registry_entry, symbols, co_change, file_rank) -- not
    just Layer 1 (odoo_module_graph). Renamed from '...seven_layers...':
    `_rebuild()`'s orchestrator now wires 8 build() calls (module/model/
    view graph, qweb, owl, symbol_graph, co_change, page_rank), not 7."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_multi_language_repo(tmp_path)

    rebuild = _run_cli(fake_home, repo, "rebuild")
    assert rebuild.returncode == 0, rebuild.stderr

    conn = db.get_db(db.get_repo_map_dir(repo))

    assert conn.execute("SELECT name FROM modules ORDER BY name").fetchall() == [
        ("module_a",), ("module_b",)
    ]
    assert conn.execute(
        "SELECT model_name, kind FROM models WHERE file='module_a/models/thing.py'"
    ).fetchall() == [("module_a.thing", "name")]
    assert conn.execute(
        "SELECT model, inherit_id FROM views WHERE xml_id='view_thing_form'"
    ).fetchone() == ("module_a.thing", None)
    assert conn.execute(
        "SELECT is_base FROM qweb_template WHERE name='module_b.Template'"
    ).fetchone() == (1,)
    assert conn.execute(
        "SELECT ref_kind, target_name FROM qweb_edge WHERE ref_kind='t-call'"
    ).fetchone() == ("t-call", "module_b.Template")
    assert conn.execute(
        "SELECT template_name FROM owl_component WHERE name='ThingWidget'"
    ).fetchone() == ("module_b.Template",)
    assert conn.execute(
        "SELECT subcomponent FROM owl_subcomponent WHERE component='ParentWidget'"
    ).fetchone() == ("ThingWidget",)
    assert conn.execute(
        "SELECT symbol FROM registry_entry WHERE category='fields' AND key='thing_widget'"
    ).fetchone() == ("ThingWidget",)
    assert conn.execute(
        "SELECT COUNT(*) FROM symbols WHERE name='do_something' AND kind='ref' "
        "AND file='module_b/models/caller.py'"
    ).fetchone() == (1,)
    file_rank_rows = conn.execute(
        "SELECT COUNT(*) FROM file_rank WHERE rank > 0"
    ).fetchone()
    assert file_rank_rows[0] > 0, "file_rank table must be populated by rebuild"
    co_change_row = conn.execute(
        "SELECT shared_commits FROM co_change WHERE "
        "(file_a='module_b/models/util.py' AND file_b='module_b/models/caller.py') OR "
        "(file_a='module_b/models/caller.py' AND file_b='module_b/models/util.py')"
    ).fetchone()
    assert co_change_row == (3,)


def test_module_impact_cli_lists_correct_dependents(tmp_path, monkeypatch):
    """module-impact must resolve dependency DIRECTION correctly: querying
    the dependency (module_a) should surface the dependent (module_b), not
    the other way around, and not just any module whose name happens to
    contain the query string."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_multi_language_repo(tmp_path)

    assert _run_cli(fake_home, repo, "rebuild").returncode == 0

    result = _run_cli(fake_home, repo, "module-impact", "module_a")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload == {"module": "module_a", "depended_on_by": ["module_b"]}

    # module_b is a leaf: nothing in this fixture depends on it.
    result_leaf = _run_cli(fake_home, repo, "module-impact", "module_b")
    payload_leaf = json.loads(result_leaf.stdout)
    assert payload_leaf == {"module": "module_b", "depended_on_by": []}


def test_callers_cli_finds_reference_call_site(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_multi_language_repo(tmp_path)

    assert _run_cli(fake_home, repo, "rebuild").returncode == 0

    result = _run_cli(fake_home, repo, "callers", "do_something")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["symbol"] == "do_something"
    assert {"file": "module_b/models/caller.py", "line": 4} in payload["callers"]
    assert payload["total"] == 1
    assert payload["shown"] == len(payload["callers"])


def test_co_changed_with_cli_returns_partner_file(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_multi_language_repo(tmp_path)

    assert _run_cli(fake_home, repo, "rebuild").returncode == 0

    result = _run_cli(fake_home, repo, "co-changed-with", "module_b/models/util.py")
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["file"] == "module_b/models/util.py"
    assert payload["co_changed_with"] == [
        {"file": "module_b/models/caller.py", "co_change_rate": 1.0}
    ]


def test_rebuild_twice_is_idempotent_no_duplicate_rows(tmp_path, monkeypatch):
    """Rerunning `rebuild` on unchanged input must not double any row in
    any table populated by the 7 build() calls the orchestrator wires
    together."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_multi_language_repo(tmp_path)

    tables = [
        "modules", "models", "views", "qweb_template", "qweb_edge",
        "owl_component", "owl_subcomponent", "registry_entry", "symbols",
        "co_change", "file_commit_count",
    ]

    first = _run_cli(fake_home, repo, "rebuild")
    assert first.returncode == 0, first.stderr
    conn = db.get_db(db.get_repo_map_dir(repo))
    snapshot_1 = {
        t: conn.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall() for t in tables
    }
    # Sanity: the fixture must have actually populated something in every
    # layer, otherwise "no duplicates" would be trivially true of empty
    # tables and prove nothing.
    assert all(snapshot_1[t] for t in tables), snapshot_1

    second = _run_cli(fake_home, repo, "rebuild")
    assert second.returncode == 0, second.stderr
    snapshot_2 = {
        t: conn.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall() for t in tables
    }

    assert snapshot_2 == snapshot_1


def _extend_thing_py(repo):
    """Modify exactly ONE file: append a second class to module_a's
    thing.py that `_inherit`s the existing model -- a real Odoo
    'extend a model' pattern. After a rebuild that picks this file up,
    the `models` table must gain a NEW ('inherit') row for this file
    alongside the pre-existing ('name') row."""
    thing_path = repo / "module_a" / "models" / "thing.py"
    thing_path.write_text(
        thing_path.read_text()
        + "\n\nclass ThingExtension(models.Model):\n"
        "    _name = 'module_a.thing'\n"
        "    _inherit = 'module_a.thing'\n"
    )


def _assert_incremental_rebuild_touched_only_thing_py(
    conn, views_before, owl_component_before, registry_before, co_change_before
):
    # (a) the modified file's rows reflect the NEW content.
    assert conn.execute(
        "SELECT model_name, file, kind FROM models WHERE file='module_a/models/thing.py' "
        "ORDER BY kind"
    ).fetchall() == [
        ("module_a.thing", "module_a/models/thing.py", "inherit"),
        ("module_a.thing", "module_a/models/thing.py", "name"),
    ]
    # (b) unrelated files/modules (module_b's views/owl/registry data, and
    # the util.py<->caller.py co_change edge) are byte-for-byte untouched.
    assert conn.execute(
        "SELECT xml_id, file, model, inherit_id FROM views ORDER BY xml_id"
    ).fetchall() == views_before
    assert conn.execute(
        "SELECT name, file, template_name FROM owl_component ORDER BY name"
    ).fetchall() == owl_component_before
    assert conn.execute(
        "SELECT category, key, file, symbol FROM registry_entry ORDER BY key"
    ).fetchall() == registry_before
    assert conn.execute(
        "SELECT file_a, file_b, shared_commits, degree_a, degree_b FROM co_change "
        "WHERE file_a='module_b/models/caller.py' AND file_b='module_b/models/util.py'"
    ).fetchone() == co_change_before


def test_incremental_rebuild_committed_change_updates_only_changed_file(tmp_path, monkeypatch):
    """The highest-risk wiring in `_rebuild()`: when `manifest_diff.diff()`
    returns a PARTIAL `changed` list (one committed file -- neither the
    full-rglob list of a first-ever rebuild, nor the empty list of a
    rebuild on a fully unchanged repo), that partial list must actually
    propagate through to the 6 file-scoped `build()` calls so ONLY that
    file's rows are touched, and `_meta.last_indexed_commit_sha` must
    advance to the new HEAD."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_multi_language_repo(tmp_path)

    first = _run_cli(fake_home, repo, "rebuild")
    assert first.returncode == 0, first.stderr
    first_head = _head_sha(repo)

    conn = db.get_db(db.get_repo_map_dir(repo))
    views_before = conn.execute(
        "SELECT xml_id, file, model, inherit_id FROM views ORDER BY xml_id"
    ).fetchall()
    owl_component_before = conn.execute(
        "SELECT name, file, template_name FROM owl_component ORDER BY name"
    ).fetchall()
    registry_before = conn.execute(
        "SELECT category, key, file, symbol FROM registry_entry ORDER BY key"
    ).fetchall()
    modules_before = conn.execute(
        "SELECT name, path, depends FROM modules ORDER BY name"
    ).fetchall()
    co_change_before = conn.execute(
        "SELECT file_a, file_b, shared_commits, degree_a, degree_b FROM co_change "
        "WHERE file_a='module_b/models/caller.py' AND file_b='module_b/models/util.py'"
    ).fetchone()
    # Sanity: these must be non-trivially populated, otherwise "unchanged"
    # would be vacuously true of empty results and prove nothing.
    assert views_before and owl_component_before and registry_before and modules_before
    assert co_change_before is not None
    assert conn.execute(
        "SELECT model_name, file, kind FROM models WHERE file='module_a/models/thing.py'"
    ).fetchall() == [("module_a.thing", "module_a/models/thing.py", "name")]

    _extend_thing_py(repo)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "extend module_a.thing")
    second_head = _head_sha(repo)
    assert second_head != first_head

    second = _run_cli(fake_home, repo, "rebuild")
    assert second.returncode == 0, second.stderr
    payload = json.loads(second.stdout)
    # Only the ONE committed file should have been processed -- this is
    # the direct signal that manifest_diff's partial `changed` list (not a
    # full rglob walk, not an empty list) actually reached the build() calls.
    assert payload["files_processed"] == 1

    _assert_incremental_rebuild_touched_only_thing_py(
        conn, views_before, owl_component_before, registry_before, co_change_before
    )
    # modules table is also untouched (no __manifest__.py was touched).
    assert conn.execute(
        "SELECT name, path, depends FROM modules ORDER BY name"
    ).fetchall() == modules_before

    # (c) _meta.last_indexed_commit_sha correctly advances to the new HEAD.
    stored_sha = conn.execute(
        "SELECT value FROM _meta WHERE key='last_indexed_commit_sha'"
    ).fetchone()[0]
    assert stored_sha == second_head


def test_incremental_rebuild_uncommitted_dirty_change_updates_only_changed_file(
    tmp_path, monkeypatch
):
    """Same wiring, but for the DIRTY-working-tree path: no new commit is
    made at all -- `manifest_diff.diff()` must detect the uncommitted
    change via `git status --porcelain` (per manifest_diff.py) and that
    must ALSO propagate through to reprocess only the one dirty file,
    while `_meta.last_indexed_commit_sha` stays pinned to the unchanged
    HEAD (since nothing was actually committed)."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_multi_language_repo(tmp_path)

    first = _run_cli(fake_home, repo, "rebuild")
    assert first.returncode == 0, first.stderr
    head_before = _head_sha(repo)

    conn = db.get_db(db.get_repo_map_dir(repo))
    views_before = conn.execute(
        "SELECT xml_id, file, model, inherit_id FROM views ORDER BY xml_id"
    ).fetchall()
    owl_component_before = conn.execute(
        "SELECT name, file, template_name FROM owl_component ORDER BY name"
    ).fetchall()
    registry_before = conn.execute(
        "SELECT category, key, file, symbol FROM registry_entry ORDER BY key"
    ).fetchall()
    co_change_before = conn.execute(
        "SELECT file_a, file_b, shared_commits, degree_a, degree_b FROM co_change "
        "WHERE file_a='module_b/models/caller.py' AND file_b='module_b/models/util.py'"
    ).fetchone()
    assert views_before and owl_component_before and registry_before
    assert co_change_before is not None

    _extend_thing_py(repo)  # NOTE: no `git add` / `git commit` -- stays dirty.

    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout
    assert "module_a/models/thing.py" in status  # sanity: really dirty
    assert _head_sha(repo) == head_before  # sanity: no new commit happened

    second = _run_cli(fake_home, repo, "rebuild")
    assert second.returncode == 0, second.stderr
    payload = json.loads(second.stdout)
    assert payload["files_processed"] == 1

    _assert_incremental_rebuild_touched_only_thing_py(
        conn, views_before, owl_component_before, registry_before, co_change_before
    )

    # HEAD never moved (nothing was committed) -- last_indexed_commit_sha
    # must still equal that same unchanged HEAD.
    stored_sha = conn.execute(
        "SELECT value FROM _meta WHERE key='last_indexed_commit_sha'"
    ).fetchone()[0]
    assert stored_sha == head_before


def test_full_rebuild_after_history_discontinuity_purges_deleted_files_stale_rows(
    tmp_path, monkeypatch
):
    """Finding 1+2 regression: manifest_diff.diff() reporting
    rebuild_required=True (e.g. history_discontinuity, the most common
    real-world rebase trigger) must result in a genuinely CLEAN full
    rebuild -- not just a re-walk of CURRENTLY-PRESENT files via rglob that
    leaves stale rows behind for files deleted since the prior index.
    module_b in this fixture is the SOLE contributor to views,
    qweb_template, qweb_edge, owl_component, owl_subcomponent, and
    registry_entry (module_a only contributes to modules/models) -- so
    deleting module_b entirely and forcing a full rebuild must leave every
    one of those tables empty, while module_a's own rows survive intact."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_multi_language_repo(tmp_path)

    first = _run_cli(fake_home, repo, "rebuild")
    assert first.returncode == 0, first.stderr

    conn = db.get_db(db.get_repo_map_dir(repo))
    # Sanity: module_b's rows are non-trivially populated across every one
    # of these tables before deletion -- otherwise "now empty" would be
    # vacuously true and prove nothing.
    assert conn.execute("SELECT COUNT(*) FROM views").fetchone()[0] > 0
    assert conn.execute("SELECT COUNT(*) FROM qweb_template").fetchone()[0] > 0
    assert conn.execute("SELECT COUNT(*) FROM qweb_edge").fetchone()[0] > 0
    assert conn.execute("SELECT COUNT(*) FROM owl_component").fetchone()[0] > 0
    assert conn.execute("SELECT COUNT(*) FROM owl_subcomponent").fetchone()[0] > 0
    assert conn.execute("SELECT COUNT(*) FROM registry_entry").fetchone()[0] > 0
    assert conn.execute(
        "SELECT COUNT(*) FROM symbols WHERE file LIKE 'module_b/%'"
    ).fetchone()[0] > 0
    assert conn.execute(
        "SELECT COUNT(*) FROM modules WHERE name='module_b'"
    ).fetchone()[0] == 1

    # Delete module_b entirely from disk (simulating files that vanished in
    # a rebase) and force a rebuild_required condition the same way
    # test_manifest_diff.py's test_history_rewrite_forces_full_rebuild does:
    # stomp last_indexed_commit_sha to a SHA that cannot be an ancestor of
    # HEAD.
    shutil.rmtree(repo / "module_b")
    conn.execute(
        "UPDATE _meta SET value=? WHERE key='last_indexed_commit_sha'",
        ("0" * 40,),
    )
    conn.commit()
    conn.close()

    second = _run_cli(fake_home, repo, "rebuild")
    assert second.returncode == 0, second.stderr

    conn = db.get_db(db.get_repo_map_dir(repo))
    assert conn.execute("SELECT name FROM modules").fetchall() == [("module_a",)]
    assert conn.execute("SELECT COUNT(*) FROM views").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM qweb_template").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM qweb_edge").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM owl_component").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM owl_subcomponent").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM registry_entry").fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM symbols WHERE file LIKE 'module_b/%'"
    ).fetchone()[0] == 0
    # module_a's own data must survive the clean rebuild untouched.
    assert conn.execute(
        "SELECT model_name FROM models WHERE file='module_a/models/thing.py'"
    ).fetchone() == ("module_a.thing",)


def test_rebuild_recovers_from_corrupt_sqlite_file(tmp_path, monkeypatch):
    """Minor fix: if repo-map.sqlite exists but is corrupt (truncated or
    overwritten with garbage bytes), rebuild must recover via a full
    rebuild rather than crashing with a raw sqlite3.DatabaseError."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_repo(tmp_path)

    first = _run_cli(fake_home, repo, "rebuild")
    assert first.returncode == 0, first.stderr

    db_path = db.get_repo_map_dir(repo) / db.DB_FILENAME
    assert db_path.exists()
    db_path.write_bytes(b"not a real sqlite file, just garbage bytes" * 50)
    assert not db.check_integrity(db.get_repo_map_dir(repo))

    second = _run_cli(fake_home, repo, "rebuild")
    assert second.returncode == 0, second.stderr

    conn = db.get_db(db.get_repo_map_dir(repo))
    row = conn.execute("SELECT name, depends FROM modules WHERE name='m'").fetchone()
    assert row is not None
    assert json.loads(row[1]) == ["base"]


def test_live_plan_cli_prints_query_plan_json(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_repo(tmp_path)
    assert _run_cli(fake_home, repo, "rebuild").returncode == 0

    instance_map_path = tmp_path / "instance-map.json"
    instance_map_path.write_text(json.dumps({str(repo.resolve()): "localhost:8071"}))

    result = _run_cli(fake_home, repo, "live-plan", "--instance-map", str(instance_map_path))
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["instance"] == "localhost:8071"
    models_requested = {c["model"] for c in payload["calls"]}
    assert {"ir.module.module", "ir.module.module.dependency", "ir.model",
            "ir.model.data", "ir.model.fields", "ir.ui.view"} <= models_requested


def test_live_plan_cli_reports_no_instance_configured(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_repo(tmp_path)
    assert _run_cli(fake_home, repo, "rebuild").returncode == 0

    instance_map_path = tmp_path / "instance-map.json"
    instance_map_path.write_text(json.dumps({}))

    result = _run_cli(fake_home, repo, "live-plan", "--instance-map", str(instance_map_path))
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "no_instance_configured"


def test_live_diff_cli_prints_diff_report_json(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_repo(tmp_path)
    assert _run_cli(fake_home, repo, "rebuild").returncode == 0

    results_path = tmp_path / "results.json"
    results_path.write_text(json.dumps({
        "ir.module.module": [{"id": 1, "name": "m", "state": "installed"}],
        "ir.module.module.dependency": [
            {"module_id": [1, "M"], "name": "base", "state": "installed"},
            {"module_id": [1, "M"], "name": "extra_dep", "state": "installed"},
        ],
    }))

    result = _run_cli(fake_home, repo, "live-diff", "--results", str(results_path))
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert {"module": "m", "depends_on": "extra_dep"} in payload["module_edges_missing_static"]


def _check_git_fixture(tmp_path):
    """Fixture repo written specifically for the --check tests below (and
    the --full re-walk test): two commits (an empty 'init' then one adding
    mod_a), unlike the multi-purpose `_git_fixture` defined further down
    this file. Previously this function and that one shared the name
    `_git_fixture` -- Python's late-bound module globals meant every call
    site below silently resolved to whichever definition loaded LAST
    (the one further down), so these tests were never actually exercising
    the fixture written for them. Renamed to fix the F811 shadowing and
    make the binding explicit; both fixtures keep passing under their own
    real callers."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
                    "--allow-empty", "-m", "init"], cwd=repo, check=True)
    (repo / "mod_a").mkdir()
    (repo / "mod_a" / "__manifest__.py").write_text("{'name': 'A', 'depends': []}")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "a"],
                   cwd=repo, check=True)
    return repo


def test_check_on_fresh_repo_reports_full_and_creates_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _check_git_fixture(tmp_path)
    query_map._check(repo.resolve())
    out = json.loads(capsys.readouterr().out)
    assert out["rebuild"] == "full"
    assert out["reason"] == "no_prior_index"
    assert out["repo_files"] >= 1
    assert not db.get_repo_map_dir(repo.resolve()).exists()  # strictly read-only


def test_check_after_rebuild_reports_none_and_does_not_touch_db(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _check_git_fixture(tmp_path)
    query_map._rebuild(repo.resolve())
    capsys.readouterr()
    db_path = db.get_repo_map_dir(repo.resolve()) / db.DB_FILENAME
    mtime_before = db_path.stat().st_mtime_ns
    listing_before = sorted(p.name for p in db.get_repo_map_dir(repo.resolve()).iterdir())
    query_map._check(repo.resolve())
    out = json.loads(capsys.readouterr().out)
    assert out["rebuild"] == "none"
    assert out["changed_count"] == 0
    assert db_path.stat().st_mtime_ns == mtime_before
    listing_after = sorted(p.name for p in db.get_repo_map_dir(repo.resolve()).iterdir())
    assert listing_after == listing_before  # no -wal/-shm sidecars created


def test_check_reports_incremental_with_changed_count(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _check_git_fixture(tmp_path)
    query_map._rebuild(repo.resolve())
    capsys.readouterr()
    listing_before = sorted(p.name for p in db.get_repo_map_dir(repo.resolve()).iterdir())
    (repo / "mod_a" / "models.py").write_text("x = 1\n")
    query_map._check(repo.resolve())
    out = json.loads(capsys.readouterr().out)
    assert out["rebuild"] == "incremental"
    assert out["changed_count"] == 1
    listing_after = sorted(p.name for p in db.get_repo_map_dir(repo.resolve()).iterdir())
    assert listing_after == listing_before  # no -wal/-shm sidecars created


def test_check_repo_files_matches_full_build_universe(tmp_path, monkeypatch, capsys):
    """Item 1: --check's repo_files must be the SIZE OF THE SAME universe a
    full rebuild actually walks (git ls-files (tracked) UNION untracked-
    non-ignored paths UNION vendored/nested-git prefixes), not the bare
    `git ls-files` count that historically understated one real repo's full-walk
    cost 3x (51,851 vs 162,386)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _check_git_fixture(tmp_path)
    (repo / "untracked_new.py").write_text("x = 1\n")  # untracked, not ignored
    query_map._check(repo.resolve())
    check_out = json.loads(capsys.readouterr().out)
    assert check_out["repo_files"] == len(query_map._full_build_universe(repo.resolve()))
    assert check_out["repo_files"] >= 2  # mod_a/__manifest__.py + untracked_new.py


def test_rebuild_full_flag_forces_full_rewalk(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _check_git_fixture(tmp_path)
    query_map._rebuild(repo.resolve())
    out1 = json.loads(capsys.readouterr().out)
    assert out1["files_processed"] >= 1
    query_map._rebuild(repo.resolve())  # unchanged -> incremental no-op
    out2 = json.loads(capsys.readouterr().out)
    assert out2["files_processed"] == 0
    query_map._rebuild(repo.resolve(), force_full=True)
    out3 = json.loads(capsys.readouterr().out)
    assert out3["files_processed"] == out1["files_processed"]  # full walk again


def _seed_repo_db(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    conn = db.get_db(db.get_repo_map_dir(repo))
    return repo, conn


def test_model_inherit_groups_by_kind(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO models (model_name, file, kind) VALUES (?, ?, ?)", [
        ("sale.order", "odoo/addons/sale/models/sale_order.py", "name"),
        ("sale.order", "custom_a/models/sale.py", "inherit"),
        ("sale.order", "custom_b/models/sale.py", "inherit"),
        ("sale.order", "custom_c/models/wrapper.py", "inherits"),
        ("other.model", "custom_a/models/other.py", "name"),
    ])
    conn.commit()
    query_map._model_inherit(repo, "sale.order")
    out = json.loads(capsys.readouterr().out)
    assert out == {
        "model": "sale.order",
        "defined_in": ["odoo/addons/sale/models/sale_order.py"],
        "extended_by": ["custom_a/models/sale.py", "custom_b/models/sale.py"],
        "delegated_by": ["custom_c/models/wrapper.py"],
    }


def test_views_of_lists_views_for_model(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO views (xml_id, file, model, inherit_id) VALUES (?, ?, ?, ?)", [
        ("view_order_form", "sale/views/order.xml", "sale.order", None),
        ("view_order_form_custom", "custom_a/views/order.xml", "sale.order", "view_order_form"),
        ("view_partner_form", "base/views/partner.xml", "res.partner", None),
    ])
    conn.commit()
    query_map._views_of(repo, "sale.order")
    out = json.loads(capsys.readouterr().out)
    assert out["model"] == "sale.order"
    assert {v["xml_id"] for v in out["views"]} == {"view_order_form", "view_order_form_custom"}


def test_view_inherit_shows_definitions_and_children(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO views (xml_id, file, model, inherit_id) VALUES (?, ?, ?, ?)", [
        ("view_order_form", "sale/views/order.xml", "sale.order", None),
        ("view_order_form_custom", "custom_a/views/order.xml", "sale.order", "view_order_form"),
        ("view_order_form_extra", "custom_b/views/order.xml", None, "view_order_form"),
    ])
    conn.commit()
    query_map._view_inherit(repo, "view_order_form")
    out = json.loads(capsys.readouterr().out)
    assert out["definitions"] == [{"file": "sale/views/order.xml", "model": "sale.order", "inherit_id": None}]
    assert {c["xml_id"] for c in out["inherited_by"]} == {"view_order_form_custom", "view_order_form_extra"}


def test_field_views_lists_views_referencing_field(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO views (xml_id, file, model, inherit_id) VALUES (?, ?, ?, ?)", [
        ("view_order_form", "sale/views/order.xml", "sale.order", None),
        ("view_order_form_custom", "custom_a/views/order.xml", "sale.order", "view_order_form"),
        ("view_partner_form", "base/views/partner.xml", "res.partner", None),
    ])
    conn.executemany("INSERT INTO view_fields (xml_id, file, field_name) VALUES (?, ?, ?)", [
        ("view_order_form", "sale/views/order.xml", "partner_id"),
        ("view_order_form_custom", "custom_a/views/order.xml", "partner_id"),
        ("view_partner_form", "base/views/partner.xml", "partner_id"),
        ("view_partner_form", "base/views/partner.xml", "name"),
    ])
    conn.commit()
    # _field_views uses a mode=ro&immutable=1 connection (like _check/
    # _explorer), which reads only the checkpointed main db file, not this
    # test's own WAL -- close the writer so its commit is checkpointed
    # before querying, same ordering real separate rebuild/query CLI
    # invocations get for free.
    conn.close()

    query_map._field_views(repo, "partner_id")
    out = json.loads(capsys.readouterr().out)
    assert out["field_name"] == "partner_id"
    assert out["total"] == 3
    assert out["views"] == [
        {"xml_id": "view_order_form", "file": "sale/views/order.xml",
         "model": "sale.order", "inherit_id": None},
        {"xml_id": "view_order_form_custom", "file": "custom_a/views/order.xml",
         "model": "sale.order", "inherit_id": "view_order_form"},
        {"xml_id": "view_partner_form", "file": "base/views/partner.xml",
         "model": "res.partner", "inherit_id": None},
    ]

    # A field referenced by only one view (`name`) is not pulled in by a
    # different field's query.
    capsys.readouterr()
    query_map._field_views(repo, "name")
    out2 = json.loads(capsys.readouterr().out)
    assert out2["total"] == 1
    assert out2["views"][0]["xml_id"] == "view_partner_form"


def test_field_views_model_filter(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO views (xml_id, file, model, inherit_id) VALUES (?, ?, ?, ?)", [
        ("view_order_form", "sale/views/order.xml", "sale.order", None),
        ("view_partner_form", "base/views/partner.xml", "res.partner", None),
    ])
    conn.executemany("INSERT INTO view_fields (xml_id, file, field_name) VALUES (?, ?, ?)", [
        ("view_order_form", "sale/views/order.xml", "partner_id"),
        ("view_partner_form", "base/views/partner.xml", "partner_id"),
    ])
    conn.commit()
    conn.close()  # see comment in test_field_views_lists_views_referencing_field

    query_map._field_views(repo, "partner_id", model="res.partner")
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 1
    assert out["views"] == [
        {"xml_id": "view_partner_form", "file": "base/views/partner.xml",
         "model": "res.partner", "inherit_id": None},
    ]


def test_field_views_returns_empty_without_a_prior_index(tmp_path, monkeypatch, capsys):
    """Strictly read-only: querying a field before any rebuild has ever
    run must not create the repo-map dir or sqlite file -- it just has
    nothing to report."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    query_map._field_views(repo, "partner_id")
    out = json.loads(capsys.readouterr().out)
    assert out == {"field_name": "partner_id", "views": [], "total": 0}
    assert not db.get_repo_map_dir(repo).exists()


def test_model_relations_links_to_and_linked_from_shape(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany(
        "INSERT INTO model_relations (model, field_name, kind, comodel, file) VALUES (?, ?, ?, ?, ?)",
        [
            ("sale.order", "partner_id", "m2o", "res.partner", "sale/models/sale_order.py"),
            ("sale.order", "order_line", "o2m", "sale.order.line", "sale/models/sale_order.py"),
            ("custom.thing", "order_id", "m2o", "sale.order", "custom/models/thing.py"),
        ],
    )
    conn.commit()
    conn.close()  # mode=ro&immutable=1 reads only the checkpointed file

    query_map._model_relations(repo, "sale.order")
    out = json.loads(capsys.readouterr().out)
    assert out["model"] == "sale.order"
    assert out["links_to"] == [
        {"field_name": "partner_id", "kind": "m2o", "comodel": "res.partner",
         "file": "sale/models/sale_order.py"},
        {"field_name": "order_line", "kind": "o2m", "comodel": "sale.order.line",
         "file": "sale/models/sale_order.py"},
    ]
    assert out["linked_from"] == [
        {"model": "custom.thing", "field_name": "order_id", "kind": "m2o",
         "file": "custom/models/thing.py"},
    ]
    assert out["totals"] == {"links_to": 2, "linked_from": 1}


def test_model_relations_deterministic_sort_order(tmp_path, monkeypatch, capsys):
    """links_to sorted by (comodel, field_name, file); linked_from sorted
    by (model, field_name, file) -- not insertion order."""
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany(
        "INSERT INTO model_relations (model, field_name, kind, comodel, file) VALUES (?, ?, ?, ?, ?)",
        [
            ("m.thing", "z_field", "m2o", "res.partner", "m/a.py"),
            ("m.thing", "a_field", "m2o", "res.partner", "m/a.py"),
            ("m.thing", "b_field", "m2o", "res.company", "m/a.py"),
        ],
    )
    conn.commit()
    conn.close()

    query_map._model_relations(repo, "m.thing")
    out = json.loads(capsys.readouterr().out)
    assert [r["field_name"] for r in out["links_to"]] == ["b_field", "a_field", "z_field"]


def test_model_relations_returns_empty_without_a_prior_index(tmp_path, monkeypatch, capsys):
    """Strictly read-only, same as field-views: querying before any
    rebuild has ever run must not create the repo-map dir or sqlite
    file -- it just has nothing to report."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    query_map._model_relations(repo, "sale.order")
    out = json.loads(capsys.readouterr().out)
    assert out == {
        "model": "sale.order", "links_to": [], "linked_from": [],
        "totals": {"links_to": 0, "linked_from": 0},
    }
    assert not db.get_repo_map_dir(repo).exists()


def test_search_models_substring_match_case_insensitive(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO models (model_name, file, kind) VALUES (?, ?, ?)", [
        ("hr.employee", "hr/models/employee.py", "name"),
        ("hr.employee.public", "hr/models/employee_public.py", "name"),
        ("sale.order", "sale/models/sale_order.py", "name"),
    ])
    conn.commit()
    conn.close()  # mode=ro&immutable=1 reads only the checkpointed file

    query_map._search_models(repo, "EMPLOYEE")
    out = json.loads(capsys.readouterr().out)
    assert out["query"] == "EMPLOYEE"
    assert out["total"] == 2
    assert out["shown"] == 2
    assert out["matches"] == ["hr.employee", "hr.employee.public"]


def test_search_models_respects_limit(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO models (model_name, file, kind) VALUES (?, ?, ?)", [
        ("x.thing.a", "x/a.py", "name"),
        ("x.thing.b", "x/b.py", "name"),
        ("x.thing.c", "x/c.py", "name"),
    ])
    conn.commit()
    conn.close()

    query_map._search_models(repo, "thing", limit=2)
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 3
    assert out["shown"] == 2
    assert out["matches"] == ["x.thing.a", "x.thing.b"]


def test_search_models_returns_empty_without_a_prior_index(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    query_map._search_models(repo, "anything")
    out = json.loads(capsys.readouterr().out)
    assert out == {"query": "anything", "total": 0, "shown": 0, "matches": []}
    assert not db.get_repo_map_dir(repo).exists()


def test_search_fields_unscoped_unions_all_three_tables(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO views (xml_id, file, model, inherit_id) VALUES (?, ?, ?, ?)", [
        ("view_employee_form", "hr/views/employee.xml", "hr.employee", None),
    ])
    conn.executemany("INSERT INTO view_fields (xml_id, file, field_name) VALUES (?, ?, ?)", [
        ("view_employee_form", "hr/views/employee.xml", "date_of_birth"),
    ])
    conn.executemany("INSERT INTO field_wiring (file, field_name, kind, target) VALUES (?, ?, ?, ?)", [
        ("hr/models/employee.py", "birth_country_id", "related", "date_of_birth"),
    ])
    conn.executemany(
        "INSERT INTO model_relations (model, field_name, kind, comodel, file) VALUES (?, ?, ?, ?, ?)",
        [("hr.employee", "birth_state_id", "m2o", "res.country.state", "hr/models/employee.py")],
    )
    conn.commit()
    conn.close()  # mode=ro&immutable=1 reads only the checkpointed file

    query_map._search_fields(repo, "birth")
    out = json.loads(capsys.readouterr().out)
    assert out["query"] == "birth"
    assert out["model"] is None
    assert out["total"] == 3
    assert out["matches"] == ["birth_country_id", "birth_state_id", "date_of_birth"]


def test_search_fields_model_filter_excludes_field_wiring(tmp_path, monkeypatch, capsys):
    """--model narrows view_fields (via a join to views.model) and
    model_relations (direct model column) -- field_wiring has no model
    column at all, so a scoped search never includes its rows (documented
    limitation, not a bug)."""
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO views (xml_id, file, model, inherit_id) VALUES (?, ?, ?, ?)", [
        ("view_employee_form", "hr/views/employee.xml", "hr.employee", None),
        ("view_partner_form", "base/views/partner.xml", "res.partner", None),
    ])
    conn.executemany("INSERT INTO view_fields (xml_id, file, field_name) VALUES (?, ?, ?)", [
        ("view_employee_form", "hr/views/employee.xml", "date_of_birth"),
        ("view_partner_form", "base/views/partner.xml", "date_of_signup"),
    ])
    conn.executemany("INSERT INTO field_wiring (file, field_name, kind, target) VALUES (?, ?, ?, ?)", [
        ("hr/models/employee.py", "birth_country_id", "related", "date_of_birth"),
    ])
    conn.commit()
    conn.close()

    query_map._search_fields(repo, "date", model="hr.employee")
    out = json.loads(capsys.readouterr().out)
    assert out["model"] == "hr.employee"
    assert out["matches"] == ["date_of_birth"]

    # "country" only matches field_wiring's birth_country_id (not the
    # view_fields date_of_birth row) -- scoped by model, it must come back
    # empty since field_wiring has no model column to filter on at all.
    query_map._search_fields(repo, "country", model="hr.employee")
    out2 = json.loads(capsys.readouterr().out)
    assert out2["matches"] == []

    # Unscoped, the same term DOES find it.
    query_map._search_fields(repo, "country")
    out3 = json.loads(capsys.readouterr().out)
    assert out3["matches"] == ["birth_country_id"]


def test_search_fields_returns_empty_without_a_prior_index(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = (tmp_path / "repo").resolve()
    repo.mkdir()
    query_map._search_fields(repo, "anything")
    out = json.loads(capsys.readouterr().out)
    assert out == {"query": "anything", "model": None, "total": 0, "shown": 0, "matches": []}
    assert not db.get_repo_map_dir(repo).exists()


def test_template_graph_defs_refs_and_components(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.execute("INSERT INTO qweb_template (name, file, is_base) VALUES ('m.Card', 'm/static/src/card.xml', 1)")
    conn.executemany("INSERT INTO qweb_edge (from_file, ref_kind, target_name) VALUES (?, ?, ?)", [
        ("other/static/src/list.xml", "t-call", "m.Card"),
        ("m/static/src/card.xml", "t-call", "web.Chip"),
    ])
    conn.execute("INSERT INTO owl_component (name, file, template_name) VALUES ('Card', 'm/static/src/card.js', 'm.Card')")
    conn.commit()
    query_map._template_graph(repo, "m.Card")
    out = json.loads(capsys.readouterr().out)
    assert out["defined_in"] == [{"file": "m/static/src/card.xml", "is_base": True}]
    assert out["referenced_by"] == [{"from_file": "other/static/src/list.xml", "ref_kind": "t-call"}]
    assert out["outgoing_refs"] == [{"from_file": "m/static/src/card.xml", "ref_kind": "t-call", "target_name": "web.Chip"}]
    assert out["used_by_components"] == [{"name": "Card", "file": "m/static/src/card.js"}]


def test_registry_matches_key_or_symbol_with_component_join(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.execute("INSERT INTO registry_entry (category, key, file, symbol) VALUES ('fields', 'my_badge', 'm/static/src/w.js', 'MyWidget')")
    conn.execute("INSERT INTO owl_component (name, file, template_name) VALUES ('MyWidget', 'm/static/src/w.js', 'm.MyWidget')")
    conn.execute("INSERT INTO owl_subcomponent (component, subcomponent, file) VALUES ('MyWidget', 'Sidebar', 'm/static/src/w.js')")
    conn.commit()
    query_map._registry(repo, "my_badge")
    out = json.loads(capsys.readouterr().out)
    assert out["entries"] == [{"category": "fields", "key": "my_badge", "file": "m/static/src/w.js", "symbol": "MyWidget"}]
    assert out["components"]["MyWidget"]["defined_in"] == [{"file": "m/static/src/w.js", "template_name": "m.MyWidget"}]
    assert out["components"]["MyWidget"]["subcomponents"] == ["Sidebar"]
    capsys.readouterr()
    query_map._registry(repo, "MyWidget")  # matching by symbol works too
    out2 = json.loads(capsys.readouterr().out)
    assert len(out2["entries"]) == 1


def test_module_impact_transitive_bfs(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO modules (name, path, depends) VALUES (?, ?, ?)", [
        ("base", "odoo/addons/base", "[]"),
        ("sale", "odoo/addons/sale", '["base"]'),
        ("sale_stock", "odoo/addons/sale_stock", '["sale"]'),
        ("custom_top", "custom/custom_top", '["sale_stock"]'),
        ("unrelated", "custom/unrelated", "[]"),
    ])
    conn.commit()
    query_map._module_impact(repo, "base", transitive=True)
    out = json.loads(capsys.readouterr().out)
    assert out["depended_on_by"] == ["sale"]
    assert out["transitive"] == ["custom_top", "sale_stock"]
    capsys.readouterr()
    query_map._module_impact(repo, "base")  # default shape unchanged
    out2 = json.loads(capsys.readouterr().out)
    assert "transitive" not in out2


def test_callers_limit_and_total_visible(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO symbols (name, file, kind, line) VALUES (?, ?, ?, ?)",
                     [("write", f"f{i}.py", "ref", i) for i in range(60)])
    conn.commit()
    query_map._callers(repo, "write")
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 60
    assert out["shown"] == 50
    assert len(out["callers"]) == 50


def test_callers_path_prefix_filter_and_unlimited(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO symbols (name, file, kind, line) VALUES (?, ?, ?, ?)", [
        ("compute_total", "custom_a/models/a.py", "ref", 10),
        ("compute_total", "odoo/addons/sale/models/s.py", "ref", 20),
    ])
    conn.commit()
    query_map._callers(repo, "compute_total", limit=0, path_prefix="custom_a/")
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 1
    assert out["callers"] == [{"file": "custom_a/models/a.py", "line": 10}]


def test_defs_verb_returns_definitions(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO symbols (name, file, kind, line) VALUES (?, ?, ?, ?)", [
        ("compute_total", "custom_a/models/a.py", "def", 5),
        ("compute_total", "custom_a/models/a.py", "ref", 30),
    ])
    conn.commit()
    query_map._defs(repo, "compute_total")
    out = json.loads(capsys.readouterr().out)
    assert out["defs"] == [{"file": "custom_a/models/a.py", "line": 5}]
    assert out["total"] == 1


def test_callers_includes_string_refs_from_field_wiring(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.execute("INSERT INTO symbols (name, file, kind, line) VALUES ('_compute_amount', 'a.py', 'ref', 9)")
    conn.executemany("INSERT INTO field_wiring (file, field_name, kind, target) VALUES (?, ?, ?, ?)", [
        ("custom_a/models/a.py", "amount", "compute", "_compute_amount"),
        ("odoo/addons/account/models/move.py", "amount", "compute", "_compute_amount"),
    ])
    conn.commit()
    query_map._callers(repo, "_compute_amount")
    out = json.loads(capsys.readouterr().out)
    assert out["string_refs"]["total"] == 2
    assert {e["file"] for e in out["string_refs"]["entries"]} == {
        "custom_a/models/a.py", "odoo/addons/account/models/move.py"}
    capsys.readouterr()
    query_map._callers(repo, "_compute_amount", path_prefix="custom_a/")
    out2 = json.loads(capsys.readouterr().out)
    assert out2["string_refs"]["total"] == 1


def test_path_prefix_underscore_is_literal_not_wildcard(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO symbols (name, file, kind, line) VALUES (?, ?, ?, ?)", [
        ("fn", "custom_a/models/a.py", "ref", 1),
        ("fn", "customXa/models/b.py", "ref", 2),
    ])
    conn.execute("INSERT INTO field_wiring (file, field_name, kind, target) VALUES ('customXa/models/b.py', 'f', 'compute', 'fn')")
    conn.commit()
    query_map._callers(repo, "fn", path_prefix="custom_a/")
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 1
    assert out["callers"] == [{"file": "custom_a/models/a.py", "line": 1}]
    assert out["string_refs"]["total"] == 0


def _git_fixture(tmp_path):
    """Simple fixture repo with one Odoo module for testing _rebuild."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "t")
    (repo / "mod_a").mkdir()
    (repo / "mod_a" / "__manifest__.py").write_text("{'name': 'mod_a', 'depends': ['base']}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def test_symbols_skip_nested_git_repos_by_default(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    (repo / "mod_a" / "models.py").write_text("def custom_fn():\n    pass\n")
    core = repo / "vendor_core"
    (core / ".git").mkdir(parents=True)  # nested git repo marker
    (core / "core.py").write_text("def core_fn():\n    pass\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b"],
                   cwd=repo, check=True)
    query_map._rebuild(repo.resolve())
    capsys.readouterr()
    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert any(f.startswith("mod_a/") for f in files)
    assert not any(f.startswith("vendor_core/") for f in files)
    # models layer still sees everything: vendor_core .py files ARE eligible there
    conn.close()


def test_full_symbols_flag_includes_nested_repos(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    core = repo / "vendor_core"
    (core / ".git").mkdir(parents=True)
    (core / "core.py").write_text("def core_fn():\n    pass\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b"],
                   cwd=repo, check=True)
    query_map._rebuild(repo.resolve(), full_symbols=True)
    capsys.readouterr()
    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert any(f.startswith("vendor_core/") for f in files)


def test_architecture_skeleton_emits_hubs_and_extended_models(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO modules (name, path, depends) VALUES (?, ?, ?)", [
        ("base", "odoo/addons/base", "[]"),
        ("sale", "odoo/addons/sale", '["base"]'),
        ("custom_a", "custom/custom_a", '["base", "sale"]'),
    ])
    conn.executemany("INSERT INTO models (model_name, file, kind) VALUES (?, ?, ?)", [
        ("res.partner", "odoo/addons/base/models/partner.py", "name"),
        ("res.partner", "custom/custom_a/models/partner.py", "inherit"),
        ("res.partner", "odoo/addons/sale/models/partner.py", "inherit"),
    ])
    conn.commit()
    query_map._architecture_skeleton(repo)
    out = capsys.readouterr().out
    assert "# Architecture map" in out
    assert "| base | 2 |" in out          # hub: sale + custom_a depend on base
    assert "| res.partner | 2 |" in out   # most-extended model
    assert "odoo/addons: 2 modules" in out
    assert "custom: 1 modules" in out
    assert "<!-- prose:" in out


def test_top_verb_orders_by_rank(tmp_path, monkeypatch, capsys):
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO file_rank (path, rank) VALUES (?, ?)", [
        ("hub.py", 0.5), ("mid.py", 0.3), ("leaf.py", 0.2)])
    conn.commit()
    query_map._top(repo, n=2)
    out = json.loads(capsys.readouterr().out)
    assert [r["path"] for r in out["top"]] == ["hub.py", "mid.py"]


def test_top_path_prefix_escapes_like_wildcards(tmp_path, monkeypatch, capsys):
    """Test that LIKE wildcards in path_prefix are properly escaped.
    Without ESCAPE '\\', a prefix containing '_' would match zero rows."""
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    conn.executemany("INSERT INTO file_rank (path, rank) VALUES (?, ?)", [
        ("mod_a/file.py", 0.5), ("modXa/file.py", 0.4)])
    conn.commit()
    query_map._top(repo, n=10, path_prefix="mod_a/")
    out = json.loads(capsys.readouterr().out)
    assert [r["path"] for r in out["top"]] == ["mod_a/file.py"]


def test_top_tie_break_is_path_ordered(tmp_path, monkeypatch, capsys):
    """Test that rows with equal rank are ordered by path ascending.
    Without ORDER BY path, insertion order would prevail."""
    repo, conn = _seed_repo_db(tmp_path, monkeypatch)
    # Insert in non-alphabetical order with equal ranks
    conn.executemany("INSERT INTO file_rank (path, rank) VALUES (?, ?)", [
        ("b.py", 0.25), ("c.py", 0.25), ("a.py", 0.25)])
    conn.commit()
    query_map._top(repo, n=10)
    out = json.loads(capsys.readouterr().out)
    assert [r["path"] for r in out["top"]] == ["a.py", "b.py", "c.py"]


def test_claude_dir_excluded_from_all_layers(tmp_path, monkeypatch, capsys):
    """A .claude/worktrees/<name>/ duplicate checkout (Claude Code's own
    session metadata, not a real repo file) must never be indexed by ANY
    layer -- not just symbols. Real regression found during validation:
    model-inherit returning 3x defined_in copies because the full-build
    rglob walk has no .claude/ filter."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    (repo / "mod_a" / "models.py").write_text(
        "from odoo import models\n\n"
        "class Thing(models.Model):\n"
        "    _name = 'mod_a.thing'\n"
    )
    wt = repo / ".claude" / "worktrees" / "wt1" / "mod_a"
    wt.mkdir(parents=True)
    (wt / "__manifest__.py").write_text("{'name': 'mod_a', 'depends': ['base']}\n")
    (wt / "models.py").write_text(
        "from odoo import models\n\n"
        "class Thing(models.Model):\n"
        "    _name = 'mod_a.thing'\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b"],
                   cwd=repo, check=True)

    query_map._rebuild(repo.resolve())
    capsys.readouterr()
    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    module_paths = [p for (p,) in conn.execute("SELECT path FROM modules").fetchall()]
    assert "mod_a" in module_paths
    assert not any(p.startswith(".claude/") for p in module_paths)
    model_files = [f for (f,) in conn.execute("SELECT file FROM models").fetchall()]
    assert "mod_a/models.py" in model_files
    assert not any(f.startswith(".claude/") for f in model_files)
    conn.close()


def test_vendored_core_scoped_out_of_symbols(tmp_path, monkeypatch, capsys):
    """A repo that commits its Odoo core directly (no nested .git -- e.g.
    a real vendored-core repo's odoo/ checkout) is detected via the odoo-bin marker file and
    scoped out of the symbols layer the same way a nested-git core is,
    while the Odoo layers (modules/models) keep indexing it."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    (repo / "app.py").write_text(
        "def helper():\n"
        "    return 1\n\n"
        "def run():\n"
        "    return helper()\n"
    )
    vendor = repo / "vendor"
    vendor.mkdir()
    (vendor / "odoo-bin").write_text("#!/usr/bin/env python3\n")
    (vendor / "core.py").write_text("def core_fn():\n    pass\n")
    (vendor / "__manifest__.py").write_text("{'name': 'vendor', 'depends': []}\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b"],
                   cwd=repo, check=True)

    query_map._rebuild(repo.resolve())
    capsys.readouterr()
    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert any(f.startswith("app.py") for f in files)
    assert not any(f.startswith("vendor/") for f in files)
    # Odoo layers stay global apart from the .claude/ exclusion: vendor/'s
    # own manifest is still indexed despite the odoo-bin marker sitting
    # right next to it.
    assert conn.execute("SELECT name FROM modules WHERE name='vendor'").fetchone() is not None
    assert conn.execute("SELECT name FROM modules WHERE name='mod_a'").fetchone() is not None
    conn.close()


def test_full_symbols_includes_vendored_core(tmp_path, monkeypatch, capsys):
    """--full-symbols opts the vendored-core (odoo-bin marker) directory
    back into the symbols layer, mirroring the existing nested-git bypass."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    vendor = repo / "vendor"
    vendor.mkdir()
    (vendor / "odoo-bin").write_text("#!/usr/bin/env python3\n")
    (vendor / "core.py").write_text("def core_fn():\n    pass\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b"],
                   cwd=repo, check=True)

    query_map._rebuild(repo.resolve(), full_symbols=True)
    capsys.readouterr()
    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert any(f.startswith("vendor/") for f in files)
    conn.close()


def test_vendor_js_excluded_from_symbols(tmp_path, monkeypatch, capsys):
    """Vendored/minified JS bundles (third-party addon static assets, not
    core) are excluded from the symbols layer by default via *.min.js
    suffix or static/+lib/ path segments, and re-included by
    --full-symbols. Real regression: a real repo's `top` was dominated by
    bokeh/vis-timeline/mocha bundles under addons/oca-web/.../static/lib/."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    (repo / "app.js").write_text("function appFn() {}\n")
    (repo / "web" / "static" / "lib").mkdir(parents=True)
    (repo / "web" / "static" / "lib" / "big.js").write_text("function bigFn() {}\n")
    (repo / "x").mkdir()
    (repo / "x" / "bundle.min.js").write_text("function bundleFn() {}\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b"],
                   cwd=repo, check=True)

    query_map._rebuild(repo.resolve())
    capsys.readouterr()
    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert files == {"app.js"}
    conn.close()

    query_map._rebuild(repo.resolve(), force_full=True, full_symbols=True)
    capsys.readouterr()
    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert files == {"app.js", "web/static/lib/big.js", "x/bundle.min.js"}
    conn.close()


# --- Item 1: full-build universe redesign -----------------------------


def test_gitignored_dir_excluded_from_full_build_universe(tmp_path, monkeypatch, capsys):
    """Item 1(a): a gitignored directory full of .py files must not leak
    into any layer via a full rebuild (the old bare `rglob("*")` walk
    indexed it regardless of .gitignore), and --check's `repo_files` must
    equal that same clean rebuild's `files_processed` -- proving preview
    and build finally agree on one universe."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    (repo / ".gitignore").write_text("venv/\n")
    venv = repo / "venv"
    venv.mkdir()
    (venv / "models.py").write_text(
        "from odoo import models\n\nclass Junk(models.Model):\n    _name = 'venv.junk'\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b"],
                   cwd=repo, check=True)

    query_map._check(repo.resolve())
    check_out = json.loads(capsys.readouterr().out)

    query_map._rebuild(repo.resolve())
    rebuild_out = json.loads(capsys.readouterr().out)

    assert check_out["repo_files"] == rebuild_out["files_processed"]

    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    assert conn.execute(
        "SELECT COUNT(*) FROM models WHERE file LIKE 'venv/%'"
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM symbols WHERE file LIKE 'venv/%'"
    ).fetchone()[0] == 0
    conn.close()


def test_gitignored_nested_git_subtree_still_indexed_by_odoo_layers(tmp_path, monkeypatch, capsys):
    """Item 1(b) -- the vendored-core regression guard: a directory holding its
    own REAL nested git repo (a genuine `.git` with objects/refs, not just
    an empty marker), excluded from the outer repo's tracked/untracked
    view via `.git/info/exclude` (a real repo's actual layout for its odoo/
    core and addons/* OCA checkouts), must still be walked directly into
    the full-build universe -- git ls-files/status alone would never see
    it. A pure ls-files+untracked universe would shrink such a repo's
    index catastrophically; this proves the prefix-rglob union prevents
    that."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    core = repo / "vendor" / "core_addon"
    core.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=core, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=core, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=core, check=True)
    (core / "__manifest__.py").write_text("{'name': 'core_addon', 'depends': []}\n")
    (core / "models.py").write_text(
        "from odoo import models\n\nclass CoreThing(models.Model):\n    _name = 'core_addon.thing'\n"
    )
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"], cwd=core, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "nested"],
                    cwd=core, check=True)
    (repo / ".git" / "info").mkdir(parents=True, exist_ok=True)
    (repo / ".git" / "info" / "exclude").write_text("vendor/\n")

    # Sanity: the outer repo genuinely cannot see this subtree via git
    # itself -- if it could, this test would prove nothing about the
    # prefix-rglob union specifically.
    ls_files = subprocess.run(["git", "ls-files"], cwd=repo, capture_output=True, text=True,
                               check=True).stdout
    status = subprocess.run(["git", "status", "--porcelain=v1", "--untracked-files=all"],
                             cwd=repo, capture_output=True, text=True, check=True).stdout
    assert "vendor/" not in ls_files
    assert "vendor/" not in status

    query_map._rebuild(repo.resolve())
    capsys.readouterr()
    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    assert conn.execute(
        "SELECT name FROM modules WHERE name='core_addon'"
    ).fetchone() is not None
    assert conn.execute(
        "SELECT model_name FROM models WHERE file='vendor/core_addon/models.py'"
    ).fetchone() == ("core_addon.thing",)
    conn.close()


def test_noop_incremental_rebuild_skips_prefix_tree_walk(tmp_path, monkeypatch, capsys):
    """Minor #6 / pile 5-6: a no-op incremental rebuild (changed_files ==
    []) must not pay for the nested-git/vendored-core prefix rglob walk at
    all -- guarded with `if changed_files:` since it's only needed to
    scope files that are actually about to be (re)indexed."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    query_map._rebuild(repo.resolve())
    capsys.readouterr()

    calls = []
    real = query_map._marker_prefixes

    def _spy(repo_root, marker):
        calls.append(marker)
        return real(repo_root, marker)

    monkeypatch.setattr(query_map, "_marker_prefixes", _spy)

    query_map._rebuild(repo.resolve())  # unchanged -> no-op incremental
    out = json.loads(capsys.readouterr().out)
    assert out["files_processed"] == 0
    assert calls == []


# --- Item 2: --full-symbols mode decay ---------------------------------


def test_default_build_then_full_symbols_rebuild_forces_full(tmp_path, monkeypatch, capsys):
    """Item 2: a plain default-scoped build followed by `rebuild
    --full-symbols` with NO file changes must not be a silent no-op --
    the stored symbols_scope ('default') no longer matches the requested
    one ('full'), forcing a genuine full rebuild that actually reaches
    into the vendored core."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    core = repo / "vendor_core"
    (core / ".git").mkdir(parents=True)
    (core / "core.py").write_text("def core_fn():\n    pass\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b"],
                   cwd=repo, check=True)

    query_map._rebuild(repo.resolve())  # default scope
    out1 = json.loads(capsys.readouterr().out)

    query_map._rebuild(repo.resolve(), full_symbols=True)  # no file changes, mode switched
    out2 = json.loads(capsys.readouterr().out)

    assert out2["files_processed"] > 0
    assert out2["files_processed"] == out1["files_processed"]  # forced full, same universe

    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert any(f.startswith("vendor_core/") for f in files)
    conn.close()


def test_full_symbols_build_then_default_rebuild_forces_full(tmp_path, monkeypatch, capsys):
    """Item 2, the actual decay scenario the brief names: a --full-symbols
    build followed by a PLAIN default rebuild with no file changes must
    purge the now-out-of-scope core symbols via a forced full rebuild --
    not leave them indexed forever because an incremental no-op never
    touches them."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    core = repo / "vendor_core"
    (core / ".git").mkdir(parents=True)
    (core / "core.py").write_text("def core_fn():\n    pass\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b"],
                   cwd=repo, check=True)

    query_map._rebuild(repo.resolve(), full_symbols=True)
    out1 = json.loads(capsys.readouterr().out)
    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files_before = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert any(f.startswith("vendor_core/") for f in files_before)  # sanity: core WAS indexed

    query_map._rebuild(repo.resolve())  # default scope, no file changes
    out2 = json.loads(capsys.readouterr().out)

    assert out2["files_processed"] > 0
    assert out2["files_processed"] == out1["files_processed"]  # forced full, not a 0-file no-op

    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files_after = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert not any(f.startswith("vendor_core/") for f in files_after)  # stale core symbols purged
    conn.close()


def test_same_mode_rebuild_stays_incremental(tmp_path, monkeypatch, capsys):
    """Item 2: requesting the SAME mode twice must not spuriously force a
    full rebuild -- only an actual mode switch does."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    query_map._rebuild(repo.resolve())
    out1 = json.loads(capsys.readouterr().out)
    assert out1["files_processed"] >= 1

    (repo / "mod_a" / "extra.py").write_text("x = 1\n")
    query_map._rebuild(repo.resolve())  # same mode (default), one new untracked file
    out2 = json.loads(capsys.readouterr().out)
    assert out2["files_processed"] == 1  # incremental, not a full re-walk


# --- Item 3: _check on a non-git directory -----------------------------


def test_check_on_non_git_dir_prints_one_json_error_and_exits_nonzero(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    non_git = tmp_path / "not_a_repo"
    non_git.mkdir()
    with pytest.raises(SystemExit) as exc_info:
        query_map._check(non_git.resolve())
    assert exc_info.value.code != 0
    out = capsys.readouterr().out.strip()
    assert out.count("\n") == 0  # exactly one line -> exactly one JSON object
    payload = json.loads(out)
    assert payload == {"error": f"not a git repository: {non_git.resolve()}"}


# --- Cheap regression tests (review Minor #8) --------------------------


def test_odoo_bin_at_repo_root_does_not_empty_symbols(tmp_path, monkeypatch, capsys):
    """parent==repo_root guard: an odoo-bin file sitting directly in the
    analyzed repo's OWN root (not inside a vendored subtree) must not be
    treated as a vendored-core boundary -- that would produce a nonsense
    './' prefix, would make _full_build_universe's vendored-rglob term
    degenerate into a full raw rglob of the entire repo (the very
    gitignored-junk regression Item 1 exists to prevent), and would empty
    the symbols layer for the whole repo via the exclusion filter."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    (repo / "odoo-bin").write_text("#!/usr/bin/env python3\n")
    (repo / "mod_a" / "models.py").write_text("def custom_fn():\n    pass\n")
    (repo / ".gitignore").write_text("junk/\n")
    (repo / "junk").mkdir()
    (repo / "junk" / "trash.py").write_text("def trash_fn():\n    pass\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b"],
                   cwd=repo, check=True)

    assert query_map._vendored_core_prefixes(repo.resolve()) == []

    query_map._rebuild(repo.resolve())
    capsys.readouterr()
    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert "mod_a/models.py" in files
    assert not any(f.startswith("junk/") for f in files)
    conn.close()


def test_is_vendor_js_segment_match_not_substring():
    """review Minor #8 (2): a directory literally named 'mystatic' must
    not be mistaken for a static/ segment -- 'static' and 'lib' must each
    be a whole path SEGMENT, not a substring match."""
    assert query_map._is_vendor_js("mystatic/library.js") is False
    assert query_map._is_vendor_js("a/static/src/lib/b.js") is True
    assert query_map._is_vendor_js("x.min.js") is True
    # 'libs' (plural) is the same convention -- found live on a real repo:
    # a vendored static/libs/simplebar/simplebar.js
    # ranked #1 in `top` because the singular-only rule let it through.
    assert query_map._is_vendor_js("a/static/libs/simplebar/simplebar.js") is True
    assert query_map._is_vendor_js("mylibs/static.js") is False


def test_claude_dir_excluded_from_incremental_rebuild(tmp_path, monkeypatch, capsys):
    """pile 15, proven load-bearing: .claude/ is untracked but NOT
    gitignored in this fixture, so `git status` DOES report a new
    .claude/worktrees/.../*.py file as changed -- if _exclude_claude_dir
    weren't also applied to manifest_diff's INCREMENTAL 'changed' list
    (not just the full-rebuild rglob/universe walk), it would leak into
    the very next incremental rebuild."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    query_map._rebuild(repo.resolve())
    capsys.readouterr()

    wt = repo / ".claude" / "worktrees" / "wt" / "mod"
    wt.mkdir(parents=True)
    (wt / "models.py").write_text(
        "from odoo import models\n\nclass Thing(models.Model):\n    _name = 'wt.thing'\n"
    )

    query_map._rebuild(repo.resolve())
    out = json.loads(capsys.readouterr().out)
    assert out["files_processed"] == 0  # .claude/ filtered out entirely

    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    assert conn.execute(
        "SELECT COUNT(*) FROM models WHERE file LIKE '.claude/%'"
    ).fetchone()[0] == 0
    conn.close()


def test_incremental_rebuild_indexes_new_untracked_directory_symbols(tmp_path, monkeypatch, capsys):
    """pile 10: a prior index + a brand-new untracked directory (never
    committed) must have its .py files' symbols picked up by the very next
    incremental rebuild -- git status --porcelain reports untracked dirs
    one file at a time, and that list must actually reach the symbols
    layer's build() call."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    query_map._rebuild(repo.resolve())
    capsys.readouterr()

    new_mod = repo / "mod_new"
    new_mod.mkdir()
    (new_mod / "helper.py").write_text("def new_fn():\n    pass\n")

    query_map._rebuild(repo.resolve())
    capsys.readouterr()

    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert "mod_new/helper.py" in files
    conn.close()


def test_unicode_filenames_are_indexed(tmp_path, monkeypatch, capsys):
    """git's default core.quotePath=true C-quotes non-ASCII paths in git
    ls-files output (e.g., "mod_a/b\303\241o_c\303\241o.py" instead of the
    raw UTF-8 path). This test verifies that _full_build_universe and the
    rebuild pipeline correctly handle unicode filenames by passing
    -c core.quotepath=false to git commands, so the tracked file with
    unicode name appears in the index and symbols table."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)

    # Add a tracked Python file with unicode characters in the filename
    (repo / "mod_a" / "models").mkdir()
    unicode_file = repo / "mod_a" / "models" / "báo_cáo.py"
    unicode_file.write_text("def report_data():\n    pass\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "add unicode filename")

    # Run full rebuild
    result = query_map._rebuild(repo.resolve())
    output = capsys.readouterr().out
    rebuild_out = json.loads(output)

    # Assert the file was processed (files_processed count includes it)
    assert rebuild_out["files_processed"] > 0, f"No files processed: {rebuild_out}"

    # Assert the file appears in symbols
    conn = db.get_db(db.get_repo_map_dir(repo.resolve()))
    files = {f for (f,) in conn.execute("SELECT DISTINCT file FROM symbols").fetchall()}
    assert "mod_a/models/báo_cáo.py" in files, f"Unicode file not found in symbols. Found: {files}"

    # Assert the function definition was indexed
    def_row = conn.execute(
        "SELECT name FROM symbols WHERE file='mod_a/models/báo_cáo.py' AND kind='def'"
    ).fetchone()
    assert def_row is not None, "Function definition not found in symbols"
    assert def_row[0] == "report_data"
    conn.close()


# --- Task 15: explorer verb --------------------------------------------


def _init_explorer_fixture(tmp_path):
    """Richer variant of `_init_multi_language_repo` for the explorer
    verb's own tests: adds a model-inherit chain (via `_extend_thing_py`,
    already defined above for the incremental-rebuild tests) and a
    compute= field so `field_wiring` is non-empty too, on top of the
    modules-with-deps / models / symbols-with-refs / file_rank the base
    fixture already exercises (`test_rebuild_populates_all_eight_layers_...`
    asserts file_rank is non-empty for this same base fixture)."""
    repo = _init_multi_language_repo(tmp_path)
    thing_path = repo / "module_a" / "models" / "thing.py"
    thing_path.write_text(
        "from odoo import fields, models\n\n"
        "class Thing(models.Model):\n"
        "    _name = 'module_a.thing'\n"
        "    display_name = fields.Char(compute='_compute_display_name')\n"
    )
    _extend_thing_py(repo)  # appends a second class that _inherit's module_a.thing
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "extend thing + add field wiring")
    return repo


def test_explorer_generates_html(tmp_path, monkeypatch):
    """Full CLI round trip: rebuild a rich fixture, then explorer -- exactly
    one parseable JSON object with the 5 documented keys, the file it names
    actually exists at the default path, `bytes` matches the real file
    size, the embedded payload carries real fixture data through into the
    HTML text, and the /*__DATA__*/ placeholder itself is gone (replaced,
    not merely present alongside real data)."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_explorer_fixture(tmp_path)

    rebuild = _run_cli(fake_home, repo, "rebuild")
    assert rebuild.returncode == 0, rebuild.stderr

    result = _run_cli(fake_home, repo, "explorer")
    assert result.returncode == 0, result.stderr
    out_lines = result.stdout.strip().splitlines()
    assert len(out_lines) == 1  # exactly one JSON object on stdout
    payload = json.loads(out_lines[0])
    assert set(payload.keys()) == {"explorer", "bytes", "modules", "models", "symbols"}
    assert payload["modules"] == 2  # module_a + module_b
    assert payload["models"] >= 1
    assert payload["symbols"] >= 1

    explorer_path = Path(payload["explorer"])
    expected_path = db.get_repo_map_dir(repo.resolve()) / "explorer.html"
    assert explorer_path == expected_path
    assert explorer_path.exists()
    assert explorer_path.is_absolute()
    assert payload["bytes"] == explorer_path.stat().st_size

    html = explorer_path.read_text()
    assert "/*__DATA__*/" not in html
    # real fixture data actually made it into the embedded payload:
    assert "module_a" in html          # a module name
    assert "module_a.thing" in html    # a model name
    assert "do_something" in html      # a symbol name (def + ref)

    # Task 16: vendored Three.js + OrbitControls injected at their own
    # placeholders -- both gone (replaced, not merely present alongside
    # real content), the vendored MIT license header survives verbatim
    # and exactly once, and OrbitControls' own global-export line is
    # present (proves the whole vendored file text made it through, not
    # a truncated/partial copy).
    assert "/*__THREE__*/" not in html
    assert "/*__ORBIT__*/" not in html
    assert html.count("SPDX-License-Identifier: MIT") == 1
    assert "THREE.OrbitControls = OrbitControls" in html

    # Extract and validate the embedded payload JSON from the HTML
    match = re.search(r"var DATA = ({.*?});", html, re.DOTALL)
    assert match, "Could not find embedded DATA object in HTML"
    embedded_json = match.group(1)
    embedded_payload = json.loads(embedded_json)

    # Verify all 10 top-level keys exist
    expected_keys = {"meta", "modules", "excluded_prefixes", "models", "model_relations",
                     "views", "symbols", "field_wiring", "file_rank", "co_change"}
    assert set(embedded_payload.keys()) == expected_keys, \
        f"Missing or extra keys. Expected {expected_keys}, got {set(embedded_payload.keys())}"

    # Verify meta.counts matches the actual row counts from the fixture
    assert "counts" in embedded_payload["meta"]
    meta_counts = embedded_payload["meta"]["counts"]
    assert meta_counts["modules"] == 2  # module_a + module_b
    assert meta_counts["models"] >= 1
    assert meta_counts["symbols"] >= 1
    assert len(embedded_payload["modules"]) == meta_counts["modules"]
    assert len(embedded_payload["models"]) == meta_counts["models"]
    assert len(embedded_payload["symbols"]) == meta_counts["symbols"]


def test_explorer_model_relations_excludes_core_file_rows(tmp_path, monkeypatch, capsys):
    """The payload's `model_relations` key: present as 4-element
    [model, field_name, kind, comodel] arrays, sorted by (model,
    field_name, comodel), and rows whose `file` falls under an excluded
    core prefix (the same odoo-bin-marker vendored-core prefix
    `test_vendored_core_scoped_out_of_symbols` fabricates) are dropped --
    while a custom file's own relation survives."""
    monkeypatch.setenv("HOME", str(tmp_path))
    repo = _git_fixture(tmp_path)
    (repo / "mod_a" / "models").mkdir(parents=True)
    (repo / "mod_a" / "models" / "thing.py").write_text(
        "from odoo import fields, models\n\n"
        "class Thing(models.Model):\n"
        "    _name = 'mod_a.thing'\n"
        "    partner_id = fields.Many2one('res.partner')\n"
    )
    vendor = repo / "vendor"
    vendor.mkdir()
    (vendor / "odoo-bin").write_text("#!/usr/bin/env python3\n")
    (vendor / "core.py").write_text(
        "from odoo import fields, models\n\n"
        "class ResPartner(models.Model):\n"
        "    _inherit = 'res.partner'\n"
        "    company_id = fields.Many2one('res.company')\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b"],
                   cwd=repo, check=True)

    query_map._rebuild(repo.resolve())
    capsys.readouterr()

    out_path = tmp_path / "explorer.html"
    query_map._explorer(repo.resolve(), out_path=out_path)
    capsys.readouterr()

    html = out_path.read_text()
    match = re.search(r"var DATA = ({.*?});", html, re.DOTALL)
    assert match, "Could not find embedded DATA object in HTML"
    payload = json.loads(match.group(1))

    assert "model_relations" in payload
    assert payload["model_relations"] == [
        ["mod_a.thing", "partner_id", "m2o", "res.partner"],
    ]
    # the vendored core.py row (res.partner.company_id) must not appear at all
    assert not any(row[0] == "res.partner" for row in payload["model_relations"])


def _init_explorer_views_fixture(tmp_path):
    """Dedicated fixture for the explorer verb's per-module `views` key --
    kept separate from `_init_explorer_fixture` so its own module/view
    shape doesn't perturb that fixture's `modules == 2` etc. assertions.
    Exercises: two views under the SAME module (one with model+inherit_id
    set, one with neither -- NULL columns), a SECOND module nested inside
    the first module's own directory (so grouping must pick the longer,
    more specific module-path match rather than the outer one), a view
    row whose file sits outside every module's directory entirely (must
    be dropped, not misattributed), a module with a manifest but no views
    of its own (must be absent from the dict, not present with an empty
    list), and xml_ids written out of sorted order in the XML itself (so
    passing proves the payload sorts, rather than preserving file/DOM
    order by accident). Module *names* come from the manifest's directory
    basename (odoo_module_graph.build), not the manifest dict's own
    'name' key, so the two are kept identical here to avoid confusion."""
    repo = tmp_path / "viewsrepo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "t")

    (repo / "module_outer" / "views").mkdir(parents=True)
    (repo / "module_outer" / "__manifest__.py").write_text(
        "{'name': 'module_outer', 'depends': ['base']}\n"
    )
    # view_zzz_last is written BEFORE view_aaa_first in DOM order, and
    # view_aaa_first has neither a model nor an inherit_id field at all.
    (repo / "module_outer" / "views" / "thing_view.xml").write_text(
        "<odoo>\n"
        "  <record id=\"view_zzz_last\" model=\"ir.ui.view\">\n"
        "    <field name=\"name\">outer.zzz</field>\n"
        "    <field name=\"model\">outer.thing</field>\n"
        "    <field name=\"inherit_id\" ref=\"view_aaa_first\"/>\n"
        "  </record>\n"
        "  <record id=\"view_aaa_first\" model=\"ir.ui.view\">\n"
        "    <field name=\"name\">outer.aaa</field>\n"
        "  </record>\n"
        "</odoo>\n"
    )

    # "inner" lives INSIDE module_outer's own directory tree -- its path
    # ("module_outer/inner") is a longer, more specific prefix of its own
    # view's file than module_outer's path is.
    (repo / "module_outer" / "inner" / "views").mkdir(parents=True)
    (repo / "module_outer" / "inner" / "__manifest__.py").write_text(
        "{'name': 'inner', 'depends': ['module_outer']}\n"
    )
    (repo / "module_outer" / "inner" / "views" / "inner_view.xml").write_text(
        "<odoo>\n"
        "  <record id=\"view_inner_form\" model=\"ir.ui.view\">\n"
        "    <field name=\"name\">inner.form</field>\n"
        "    <field name=\"model\">inner.thing</field>\n"
        "  </record>\n"
        "</odoo>\n"
    )

    # A module with a manifest but no views of its own -- must simply be
    # absent from the `views` dict, not show up with an empty list.
    (repo / "module_empty").mkdir(parents=True)
    (repo / "module_empty" / "__manifest__.py").write_text(
        "{'name': 'module_empty', 'depends': ['base']}\n"
    )

    # A view record living outside every module's directory entirely (no
    # __manifest__.py anywhere above it) -- must be skipped.
    (repo / "orphan_views").mkdir(parents=True)
    (repo / "orphan_views" / "stray_view.xml").write_text(
        "<odoo>\n"
        "  <record id=\"view_stray\" model=\"ir.ui.view\">\n"
        "    <field name=\"name\">stray.form</field>\n"
        "    <field name=\"model\">stray.thing</field>\n"
        "  </record>\n"
        "</odoo>\n"
    )

    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init views fixture")
    return repo


def test_explorer_views_grouped_by_longest_module_path(tmp_path, monkeypatch):
    """The embedded payload's `views` key: rows grouped under the
    longest-prefix-matching module, sorted by xml_id (then model), NULL
    model/inherit_id columns serialized as "", a file outside any module
    path dropped, and a module with zero views absent from the dict."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_explorer_views_fixture(tmp_path)

    assert _run_cli(fake_home, repo, "rebuild").returncode == 0
    result = _run_cli(fake_home, repo, "explorer")
    assert result.returncode == 0, result.stderr

    explorer_path = Path(json.loads(result.stdout.strip().splitlines()[0])["explorer"])
    html = explorer_path.read_text()
    match = re.search(r"var DATA = ({.*?});", html, re.DOTALL)
    assert match, "Could not find embedded DATA object in HTML"
    payload = json.loads(match.group(1))

    views = payload["views"]
    assert set(views.keys()) == {"module_outer", "inner"}

    # sorted by xml_id ascending; NULL model/inherit_id -> "" (not "null"
    # or None); view_aaa_first sorts BEFORE view_zzz_last even though it
    # appears second in the source XML.
    assert views["module_outer"] == [
        ["view_aaa_first", "", ""],
        ["view_zzz_last", "outer.thing", "view_aaa_first"],
    ]

    # grouped under the MORE SPECIFIC nested module, not the outer one.
    assert views["inner"] == [
        ["view_inner_form", "inner.thing", ""],
    ]

    # zero-view module absent, not present with an empty list.
    assert "module_empty" not in views

    # view file outside any module's directory: dropped, not attributed
    # to the nearest module and not silently crashing the build.
    all_xml_ids = {row[0] for rows in views.values() for row in rows}
    assert "view_stray" not in all_xml_ids


def test_explorer_without_index_errors(tmp_path, monkeypatch):
    """No prior rebuild -> single-line JSON error, non-zero exit, and
    absolutely nothing created in (or as) the repo-map dir -- not the
    sqlite file, not a sidecar, not the html itself."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _git_fixture(tmp_path)

    repo_map_dir = db.get_repo_map_dir(repo.resolve())
    assert not repo_map_dir.exists()

    result = _run_cli(fake_home, repo, "explorer")
    assert result.returncode != 0
    out_lines = result.stdout.strip().splitlines()
    assert len(out_lines) == 1
    payload = json.loads(out_lines[0])
    assert payload == {"error": "no index — run rebuild first"}
    assert not repo_map_dir.exists()  # nothing created at all, not even the dir


def test_explorer_readonly(tmp_path, monkeypatch):
    """Same read-only discipline as the --check tests: generating the
    explorer must not touch repo-map.sqlite's mtime and must not create a
    -wal/-shm sidecar -- the only new thing in the directory listing is
    explorer.html itself."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_explorer_fixture(tmp_path)
    assert _run_cli(fake_home, repo, "rebuild").returncode == 0

    repo_map_dir = db.get_repo_map_dir(repo.resolve())
    db_path = repo_map_dir / db.DB_FILENAME
    mtime_before = db_path.stat().st_mtime_ns
    listing_before = sorted(p.name for p in repo_map_dir.iterdir())

    result = _run_cli(fake_home, repo, "explorer")
    assert result.returncode == 0, result.stderr

    assert db_path.stat().st_mtime_ns == mtime_before
    listing_after = sorted(p.name for p in repo_map_dir.iterdir())
    assert set(listing_after) - set(listing_before) == {"explorer.html"}
    assert not any(name.endswith("-wal") or name.endswith("-shm") for name in listing_after)


def test_explorer_escapes_script_breakout():
    """Unit-test the payload serialization helper directly (real files
    named `</script>` are impractical, per the brief): given a dict
    containing a literal "</script>"-shaped string, the injected text
    must contain no raw `</script` substring anywhere -- it must survive
    being embedded inside the template's own <script> tag unbroken."""
    payload = {"modules": [{"name": "evil</script><script>alert(1)</script>"}]}
    serialized = query_map._serialize_payload(payload)
    assert "</script" not in serialized
    # round-trips back to the exact original string once the escape is undone,
    # proving this is an escape (not corruption/truncation of the data).
    restored = json.loads(serialized.replace("<\\/", "</"))
    assert restored["modules"][0]["name"] == "evil</script><script>alert(1)</script>"


def test_explorer_custom_output_path(tmp_path, monkeypatch):
    """-o/--out honored: writes to the given path (creating parent dirs as
    needed), the printed `explorer` path matches it, and the DEFAULT path
    is left untouched (never created as a side effect)."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_explorer_fixture(tmp_path)
    assert _run_cli(fake_home, repo, "rebuild").returncode == 0

    out_path = tmp_path / "custom_dir" / "myexplorer.html"
    result = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "query_map.py"), "explorer",
         "--repo", str(repo), "-o", str(out_path)],
        capture_output=True, text=True, env=_cli_env(fake_home),
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip())
    assert payload["explorer"] == str(out_path.resolve())
    assert out_path.exists()

    default_path = db.get_repo_map_dir(repo.resolve()) / "explorer.html"
    assert not default_path.exists()


def test_explorer_unreadable_index_errors(tmp_path, monkeypatch):
    """Corrupt or truncated repo-map.sqlite (e.g., overwritten with garbage
    bytes) must return exactly one JSON object with an 'error' key and exit
    non-zero, NOT a Python traceback. The HTML file is not created, and stderr
    contains no traceback."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo = _init_explorer_fixture(tmp_path)
    assert _run_cli(fake_home, repo, "rebuild").returncode == 0

    # Corrupt the database by overwriting it with garbage bytes
    repo_map_dir = db.get_repo_map_dir(repo.resolve())
    db_path = repo_map_dir / db.DB_FILENAME
    db_path.write_bytes(b"not a sqlite file")

    result = _run_cli(fake_home, repo, "explorer")

    # Must exit non-zero
    assert result.returncode != 0, f"stderr: {result.stderr}"

    # Must print exactly one JSON object with an error key
    out_lines = result.stdout.strip().splitlines()
    assert len(out_lines) == 1, f"Expected 1 line, got {len(out_lines)}: stdout={out_lines}, stderr={result.stderr}"
    payload = json.loads(out_lines[0])
    assert "error" in payload
    assert "unreadable index" in payload["error"]

    # Must not have traceback in stderr
    assert "Traceback" not in result.stderr

    # Must not create explorer.html
    explorer_path = repo_map_dir / "explorer.html"
    assert not explorer_path.exists()
