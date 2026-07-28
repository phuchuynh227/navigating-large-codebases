from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import owl_components

OWL_JS = """
import { Component } from "@odoo/owl";
import { Sidebar } from "./sidebar";

class MyWidget extends Component {
    static template = "mymodule.MyWidget";
    static components = { Sidebar };
    static props = ["record"];
}

import { registry } from "@web/core/registry";
registry.category("fields").add("my_badge", MyWidget);
"""


def test_extracts_template_subcomponents_and_registry_entry(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m" / "static" / "src").mkdir(parents=True)
    f = repo / "m" / "static" / "src" / "widget.js"
    f.write_text(OWL_JS)
    conn = db.get_db(tmp_path / "repo-map")
    owl_components.build(repo, ["m/static/src/widget.js"], conn)

    comp = conn.execute(
        "SELECT template_name FROM owl_component WHERE name='MyWidget'"
    ).fetchone()
    assert comp == ("mymodule.MyWidget",)

    sub = conn.execute(
        "SELECT subcomponent FROM owl_subcomponent WHERE component='MyWidget'"
    ).fetchall()
    assert ("Sidebar",) in sub

    registry_row = conn.execute(
        "SELECT category, key, symbol FROM registry_entry WHERE file=?",
        ("m/static/src/widget.js",),
    ).fetchone()
    assert registry_row == ("fields", "my_badge", "MyWidget")


CHAINED_JS = """
import { registry } from "@web/core/registry";
class A {}
class B {}
class C {}
registry.category("fields").add("a", A).add("b", B).add("c", C);
"""


def test_chained_add_calls_all_extracted(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m" / "static" / "src").mkdir(parents=True)
    f = repo / "m" / "static" / "src" / "chained.js"
    f.write_text(CHAINED_JS)
    conn = db.get_db(tmp_path / "repo-map")
    owl_components.build(repo, ["m/static/src/chained.js"], conn)

    rows = conn.execute(
        "SELECT category, key, symbol FROM registry_entry WHERE file=?",
        ("m/static/src/chained.js",),
    ).fetchall()
    assert ("fields", "a", "A") in rows
    assert ("fields", "b", "B") in rows
    assert ("fields", "c", "C") in rows
    assert len(rows) == 3


def test_rerun_build_is_idempotent(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m" / "static" / "src").mkdir(parents=True)
    f = repo / "m" / "static" / "src" / "widget.js"
    f.write_text(OWL_JS)
    conn = db.get_db(tmp_path / "repo-map")

    owl_components.build(repo, ["m/static/src/widget.js"], conn)
    owl_components.build(repo, ["m/static/src/widget.js"], conn)

    comp_count = conn.execute("SELECT COUNT(*) FROM owl_component").fetchone()[0]
    assert comp_count == 1

    sub_count = conn.execute("SELECT COUNT(*) FROM owl_subcomponent").fetchone()[0]
    assert sub_count == 1

    reg_count = conn.execute("SELECT COUNT(*) FROM registry_entry").fetchone()[0]
    assert reg_count == 1


def test_second_class_decode_failure_discards_whole_file_atomically(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m" / "static" / "src").mkdir(parents=True)
    f = repo / "m" / "static" / "src" / "two.js"
    f.write_bytes(
        b'class FirstOk extends Component {\n'
        b'    static template = "mymodule.FirstOk";\n'
        b'}\n'
        b'class SecondBroken extends Component {\n'
        b'    static template = "\xff\xfe";\n'
        b'}\n'
    )
    conn = db.get_db(tmp_path / "repo-map")

    owl_components.build(repo, ["m/static/src/two.js"], conn)  # must not raise

    rows = conn.execute(
        "SELECT name FROM owl_component WHERE file=?",
        ("m/static/src/two.js",),
    ).fetchall()
    assert rows == []  # neither class's row present -- all-or-nothing per file


def test_plain_js_file_with_no_owl_yields_nothing(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    f = repo / "m" / "util.js"
    f.write_text("export function helper() { return 1; }\n")
    conn = db.get_db(tmp_path / "repo-map")
    owl_components.build(repo, ["m/util.js"], conn)
    count = conn.execute("SELECT COUNT(*) FROM owl_component").fetchone()[0]
    assert count == 0


def test_same_named_component_in_two_files_keeps_independent_subcomponents(tmp_path):
    """Finding 4 regression: two unrelated files each defining an OWL
    component class with the SAME name (e.g. two addons both declaring a
    `Widget` component) must not let processing one file's component wipe
    out the other file's subcomponent rows. owl_subcomponent must be
    scoped by `file`, not just by component name -- the old name-scoped
    delete (`component IN (SELECT name FROM owl_component WHERE file=?)`)
    caused real edge loss even during an otherwise-clean full rebuild."""
    repo = tmp_path / "repo"
    (repo / "addon_one").mkdir(parents=True)
    (repo / "addon_two").mkdir(parents=True)
    (repo / "addon_one" / "widget.js").write_text(
        "class Widget extends Component {\n"
        '    static template = "addon_one.Widget";\n'
        "    static components = { FromOne };\n"
        "}\n"
    )
    (repo / "addon_two" / "widget.js").write_text(
        "class Widget extends Component {\n"
        '    static template = "addon_two.Widget";\n'
        "    static components = { FromTwo };\n"
        "}\n"
    )
    conn = db.get_db(tmp_path / "repo-map")

    owl_components.build(repo, ["addon_one/widget.js", "addon_two/widget.js"], conn)

    one_subs = {
        row[0] for row in conn.execute(
            "SELECT subcomponent FROM owl_subcomponent WHERE file='addon_one/widget.js'"
        )
    }
    two_subs = {
        row[0] for row in conn.execute(
            "SELECT subcomponent FROM owl_subcomponent WHERE file='addon_two/widget.js'"
        )
    }
    assert one_subs == {"FromOne"}
    assert two_subs == {"FromTwo"}

    # Reprocessing ONLY addon_two/widget.js (as an incremental rebuild
    # would after a change to that file alone) must not touch
    # addon_one/widget.js's rows -- with the old component-name-scoped
    # delete, both files sharing the class name "Widget" meant this
    # reprocessing would wipe addon_one's subcomponent row too.
    owl_components.build(repo, ["addon_two/widget.js"], conn)
    still_there = {
        row[0] for row in conn.execute(
            "SELECT subcomponent FROM owl_subcomponent WHERE file='addon_one/widget.js'"
        )
    }
    assert still_there == {"FromOne"}


def test_invalid_utf8_js_file_is_skipped_but_others_still_processed(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m" / "static" / "src").mkdir(parents=True)
    # Malformed: a static template string containing a byte sequence that
    # is not valid UTF-8, so decoding it raises UnicodeDecodeError.
    broken = repo / "m" / "static" / "src" / "broken.js"
    broken.write_bytes(
        b'class Broken extends Component {\n    static template = "\xff\xfe";\n}\n'
    )
    # Valid file in the same batch.
    good = repo / "m" / "static" / "src" / "widget.js"
    good.write_text(OWL_JS)
    conn = db.get_db(tmp_path / "repo-map")

    owl_components.build(
        repo,
        ["m/static/src/broken.js", "m/static/src/widget.js"],
        conn,
    )  # must not raise

    broken_row = conn.execute(
        "SELECT name FROM owl_component WHERE file=?",
        ("m/static/src/broken.js",),
    ).fetchone()
    assert broken_row is None

    comp = conn.execute(
        "SELECT template_name FROM owl_component WHERE name='MyWidget'"
    ).fetchone()
    assert comp == ("mymodule.MyWidget",)


def test_deeply_nested_real_world_js_does_not_hit_recursion_limit(tmp_path):
    # Bundled/minified JS shipped inside real Odoo checkouts produces syntax
    # trees far deeper than CPython's default ~1000-frame recursion limit,
    # so the tree walkers must be iterative, not recursive.
    depth = 3000
    deep_expr = "(" * depth + "1" + ")" * depth
    js = (
        'import { Component } from "@odoo/owl";\n'
        f"const deep = {deep_expr};\n"
        "class DeepOk extends Component {\n"
        '    static template = "mymodule.DeepOk";\n'
        "    static components = { Sub };\n"
        "}\n"
        'import { registry } from "@web/core/registry";\n'
        'registry.category("fields").add("deep_ok", DeepOk);\n'
    )
    repo = tmp_path / "repo"
    (repo / "m" / "static" / "src").mkdir(parents=True)
    (repo / "m" / "static" / "src" / "deep.js").write_text(js)
    conn = db.get_db(tmp_path / "repo-map")
    owl_components.build(repo, ["m/static/src/deep.js"], conn)

    comp = conn.execute(
        "SELECT template_name FROM owl_component WHERE name='DeepOk'"
    ).fetchone()
    assert comp == ("mymodule.DeepOk",)
    sub = conn.execute(
        "SELECT subcomponent FROM owl_subcomponent WHERE component='DeepOk'"
    ).fetchall()
    assert ("Sub",) in sub
    registry_row = conn.execute(
        "SELECT category, key, symbol FROM registry_entry WHERE file=?",
        ("m/static/src/deep.js",),
    ).fetchone()
    assert registry_row == ("fields", "deep_ok", "DeepOk")
