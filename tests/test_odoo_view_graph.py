from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import odoo_view_graph

VIEW_XML = """<odoo>
    <record id="view_sale_order_form_inherit" model="ir.ui.view">
        <field name="name">sale.order.form.inherit</field>
        <field name="model">sale.order</field>
        <field name="inherit_id" ref="sale.view_order_form"/>
        <field name="arch" type="xml">
            <xpath expr="//field[@name='partner_id']" position="after">
                <field name="x_extra"/>
            </xpath>
        </field>
    </record>
</odoo>
"""


def test_extracts_inherit_id_ref(tmp_path):
    repo = tmp_path / "repo"
    (repo / "sale_extra" / "views").mkdir(parents=True)
    xml_file = repo / "sale_extra" / "views" / "sale_view.xml"
    xml_file.write_text(VIEW_XML)
    conn = db.get_db(tmp_path / "repo-map")
    odoo_view_graph.build(repo, ["sale_extra/views/sale_view.xml"], conn)
    row = conn.execute(
        "SELECT xml_id, model, inherit_id FROM views WHERE file=?",
        ("sale_extra/views/sale_view.xml",),
    ).fetchone()
    assert row == ("view_sale_order_form_inherit", "sale.order", "sale.view_order_form")


def test_non_view_record_is_ignored(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    xml_file = repo / "data.xml"
    xml_file.write_text(
        '<odoo><record id="a" model="ir.cron"><field name="name">x</field></record></odoo>'
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_view_graph.build(repo, ["data.xml"], conn)
    count = conn.execute("SELECT COUNT(*) FROM views").fetchone()[0]
    assert count == 0
    # A non-view record's own <field name="name"> must not be mistaken for
    # an arch field reference either.
    vf_count = conn.execute("SELECT COUNT(*) FROM view_fields").fetchone()[0]
    assert vf_count == 0


def test_malformed_xml_does_not_crash_build(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "broken.xml").write_text("<odoo><record id='a'  ")
    conn = db.get_db(tmp_path / "repo-map")
    odoo_view_graph.build(repo, ["broken.xml"], conn)  # must not raise
    count = conn.execute("SELECT COUNT(*) FROM views").fetchone()[0]
    assert count == 0


def _view_fields(conn, xml_id):
    return {
        row[0] for row in conn.execute(
            "SELECT field_name FROM view_fields WHERE xml_id=?", (xml_id,)
        ).fetchall()
    }


def test_plain_field_element_extracted(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    (repo / "m" / "view.xml").write_text(
        """<odoo>
  <record id="view_thing_form" model="ir.ui.view">
    <field name="model">m.thing</field>
    <field name="arch" type="xml">
      <form>
        <field name="partner_id"/>
      </form>
    </field>
  </record>
</odoo>
"""
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_view_graph.build(repo, ["m/view.xml"], conn)
    assert _view_fields(conn, "view_thing_form") == {"partner_id"}


def test_nested_deep_field_extracted(tmp_path):
    """A <field> buried several levels below <form> (notebook > page >
    group) must still be found -- the walk is depth-independent."""
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    (repo / "m" / "view.xml").write_text(
        """<odoo>
  <record id="view_thing_form" model="ir.ui.view">
    <field name="model">m.thing</field>
    <field name="arch" type="xml">
      <form>
        <notebook>
          <page>
            <group>
              <field name="deep_field"/>
            </group>
          </page>
        </notebook>
      </form>
    </field>
  </record>
</odoo>
"""
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_view_graph.build(repo, ["m/view.xml"], conn)
    assert _view_fields(conn, "view_thing_form") == {"deep_field"}


def test_xpath_expr_both_quote_styles_extracted(tmp_path):
    """expr="//field[@name='x']" (single-quoted name value inside a
    double-quoted attribute) and expr='//field[@name="y"]' (the reverse
    nesting) must both yield their field name, alongside the <field
    name="..."> elements the xpath operations themselves insert."""
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    (repo / "m" / "view.xml").write_text(
        """<odoo>
  <record id="view_thing_form_inherit" model="ir.ui.view">
    <field name="model">m.thing</field>
    <field name="inherit_id" ref="view_thing_form"/>
    <field name="arch" type="xml">
      <xpath expr="//field[@name='single_quoted']" position="after">
        <field name="new_a"/>
      </xpath>
      <xpath expr='//field[@name="double_quoted"]' position="after">
        <field name="new_b"/>
      </xpath>
    </field>
  </record>
</odoo>
"""
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_view_graph.build(repo, ["m/view.xml"], conn)
    assert _view_fields(conn, "view_thing_form_inherit") == {
        "single_quoted", "double_quoted", "new_a", "new_b",
    }


def test_label_for_extracted(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    (repo / "m" / "view.xml").write_text(
        """<odoo>
  <record id="view_thing_form" model="ir.ui.view">
    <field name="model">m.thing</field>
    <field name="arch" type="xml">
      <form>
        <label for="lonely_label_field"/>
      </form>
    </field>
  </record>
</odoo>
"""
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_view_graph.build(repo, ["m/view.xml"], conn)
    assert _view_fields(conn, "view_thing_form") == {"lonely_label_field"}


def test_repeated_field_name_deduped(tmp_path):
    """The same field name appearing twice in one arch (once at top level,
    once nested inside a group) must produce exactly one view_fields row --
    the (xml_id, file, field_name) primary key, not a count of occurrences."""
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    (repo / "m" / "view.xml").write_text(
        """<odoo>
  <record id="view_thing_form" model="ir.ui.view">
    <field name="model">m.thing</field>
    <field name="arch" type="xml">
      <form>
        <field name="partner_id"/>
        <group>
          <field name="partner_id"/>
        </group>
      </form>
    </field>
  </record>
</odoo>
"""
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_view_graph.build(repo, ["m/view.xml"], conn)
    rows = conn.execute(
        "SELECT field_name FROM view_fields WHERE xml_id=?", ("view_thing_form",)
    ).fetchall()
    assert rows == [("partner_id",)]


def test_rerun_replaces_stale_view_fields_rows_for_same_file(tmp_path):
    """Same 'rerun on a changed file' regression test_odoo_model_graph.py's
    test_rerun_replaces_stale_rows_for_same_file covers for `models` --
    applied here to view_fields (and views), since build() re-derives both
    tables from the same per-file DELETE-then-reinsert pattern."""
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    xml_file = repo / "m" / "view.xml"
    xml_file.write_text(
        """<odoo>
  <record id="view_thing_form" model="ir.ui.view">
    <field name="model">m.thing</field>
    <field name="arch" type="xml">
      <form>
        <field name="old_field"/>
      </form>
    </field>
  </record>
</odoo>
"""
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_view_graph.build(repo, ["m/view.xml"], conn)
    assert _view_fields(conn, "view_thing_form") == {"old_field"}

    xml_file.write_text(
        """<odoo>
  <record id="view_thing_form" model="ir.ui.view">
    <field name="model">m.thing</field>
    <field name="arch" type="xml">
      <form>
        <field name="new_field"/>
      </form>
    </field>
  </record>
</odoo>
"""
    )
    odoo_view_graph.build(repo, ["m/view.xml"], conn)
    assert _view_fields(conn, "view_thing_form") == {"new_field"}
    assert conn.execute(
        "SELECT COUNT(*) FROM view_fields WHERE file=?", ("m/view.xml",)
    ).fetchone()[0] == 1
