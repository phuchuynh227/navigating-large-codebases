from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import qweb_templates

TEMPLATES_XML = """<templates>
    <t t-name="mymodule.Base">
        <div>base content</div>
    </t>
    <t t-name="mymodule.Extended" t-inherit="mymodule.Base" t-inherit-mode="extension">
        <xpath expr="//div" position="inside">
            <span>extra</span>
        </xpath>
    </t>
</templates>
"""


def test_extracts_base_and_inherit_templates(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m" / "static" / "src").mkdir(parents=True)
    f = repo / "m" / "static" / "src" / "templates.xml"
    f.write_text(TEMPLATES_XML)
    conn = db.get_db(tmp_path / "repo-map")
    qweb_templates.build(repo, ["m/static/src/templates.xml"], conn)

    base = conn.execute(
        "SELECT is_base FROM qweb_template WHERE name='mymodule.Base'"
    ).fetchone()
    assert base == (1,)

    extended = conn.execute(
        "SELECT is_base FROM qweb_template WHERE name='mymodule.Extended'"
    ).fetchone()
    assert extended == (0,)

    edge = conn.execute(
        "SELECT ref_kind, target_name FROM qweb_edge WHERE from_file=?",
        ("m/static/src/templates.xml",),
    ).fetchall()
    assert ("t-inherit", "mymodule.Base") in edge


def test_t_call_is_recorded_as_edge(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    f = repo / "m" / "t.xml"
    f.write_text(
        '<templates><t t-name="m.A"><t t-call="m.B"/></t></templates>'
    )
    conn = db.get_db(tmp_path / "repo-map")
    qweb_templates.build(repo, ["m/t.xml"], conn)
    edges = conn.execute(
        "SELECT ref_kind, target_name FROM qweb_edge WHERE from_file='m/t.xml'"
    ).fetchall()
    assert ("t-call", "m.B") in edges


def test_non_templates_root_file_is_skipped(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    f = repo / "view.xml"
    f.write_text(
        '<odoo><record id="view_a" model="ir.ui.view"><field name="t-name">test</field></record></odoo>'
    )
    conn = db.get_db(tmp_path / "repo-map")
    qweb_templates.build(repo, ["view.xml"], conn)
    count = conn.execute("SELECT COUNT(*) FROM qweb_template").fetchone()[0]
    assert count == 0


def test_malformed_xml_does_not_crash_build(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    f = repo / "broken.xml"
    f.write_text("<templates><t t-name='a'  ")
    conn = db.get_db(tmp_path / "repo-map")
    qweb_templates.build(repo, ["broken.xml"], conn)  # must not raise
    count = conn.execute("SELECT COUNT(*) FROM qweb_template").fetchone()[0]
    assert count == 0
