from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import odoo_model_graph


def test_extracts_name_and_inherit(tmp_path):
    repo = tmp_path / "repo"
    (repo / "sale_extra" / "models").mkdir(parents=True)
    py_file = repo / "sale_extra" / "models" / "sale_order.py"
    py_file.write_text(
        "from odoo import models, fields\n\n"
        "class SaleOrder(models.Model):\n"
        "    _inherit = 'sale.order'\n"
        "    x_extra = fields.Char()\n"
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["sale_extra/models/sale_order.py"], conn)
    rows = conn.execute(
        "SELECT model_name, kind FROM models WHERE file=?",
        ("sale_extra/models/sale_order.py",),
    ).fetchall()
    assert ("sale.order", "inherit") in rows


def test_extracts_multiple_inherits_list(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    py_file = repo / "m" / "model.py"
    py_file.write_text(
        "from odoo import models\n\n"
        "class Custom(models.Model):\n"
        "    _name = 'custom.model'\n"
        "    _inherits = {'res.partner': 'partner_id'}\n"
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/model.py"], conn)
    rows = conn.execute(
        "SELECT model_name, kind FROM models WHERE file=?", ("m/model.py",)
    ).fetchall()
    assert ("custom.model", "name") in rows
    assert ("res.partner", "inherits") in rows


def test_non_odoo_python_file_yields_nothing(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "util.py").write_text("def helper():\n    return 1\n")
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["util.py"], conn)
    count = conn.execute("SELECT COUNT(*) FROM models").fetchone()[0]
    assert count == 0


def test_rerun_replaces_stale_rows_for_same_file(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    py_file = repo / "m" / "model.py"
    py_file.write_text("from odoo import models\nclass A(models.Model):\n    _name = 'a'\n")
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/model.py"], conn)
    py_file.write_text("from odoo import models\nclass A(models.Model):\n    _name = 'b'\n")
    odoo_model_graph.build(repo, ["m/model.py"], conn)
    rows = conn.execute("SELECT model_name FROM models WHERE file='m/model.py'").fetchall()
    assert rows == [("b",)]


def test_extracts_inherit_as_list(tmp_path):
    """Test that _inherit as a list (multi-inheritance) creates separate rows for each model."""
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    py_file = repo / "m" / "model.py"
    py_file.write_text(
        "from odoo import models\n\n"
        "class MultiInherit(models.Model):\n"
        "    _inherit = ['sale.order', 'mail.thread']\n"
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/model.py"], conn)
    rows = conn.execute(
        "SELECT model_name, kind FROM models WHERE file=?", ("m/model.py",)
    ).fetchall()
    # Both inherited models should appear as separate rows
    assert ("sale.order", "inherit") in rows
    assert ("mail.thread", "inherit") in rows
    # Verify we got exactly 2 rows (both inherit entries)
    assert len(rows) == 2


FIELD_WIRING_PY = '''
from odoo import api, fields, models

class SaleOrder(models.Model):
    _inherit = "sale.order"

    tuition_total = fields.Monetary(compute="_compute_tuition_total", inverse="_inverse_tuition_total")
    partner_city = fields.Char(related="partner_id.city")

    @api.depends("order_line.price_total", "discount")
    def _compute_tuition_total(self):
        pass
'''


def test_extracts_field_wiring_strings(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m" / "models").mkdir(parents=True)
    (repo / "m" / "models" / "sale.py").write_text(FIELD_WIRING_PY)
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/models/sale.py"], conn)
    rows = set(conn.execute(
        "SELECT field_name, kind, target FROM field_wiring WHERE file='m/models/sale.py'"
    ).fetchall())
    assert ("tuition_total", "compute", "_compute_tuition_total") in rows
    assert ("tuition_total", "inverse", "_inverse_tuition_total") in rows
    assert ("partner_city", "related", "partner_id.city") in rows
    assert ("_compute_tuition_total", "depends", "order_line.price_total") in rows
    assert ("_compute_tuition_total", "depends", "discount") in rows


def test_field_wiring_rerun_is_idempotent(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m" / "models").mkdir(parents=True)
    (repo / "m" / "models" / "sale.py").write_text(FIELD_WIRING_PY)
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/models/sale.py"], conn)
    odoo_model_graph.build(repo, ["m/models/sale.py"], conn)
    count = conn.execute("SELECT COUNT(*) FROM field_wiring").fetchone()[0]
    assert count == 5


# --- model_relations (Many2one/One2many/Many2many DATA relations) ------

RELATIONS_PY = '''
from odoo import fields, models

class SaleOrder(models.Model):
    _name = "sale.order"

    partner_id = fields.Many2one("res.partner", string="Customer")
    order_line = fields.One2many('sale.order.line', 'order_id')
    tag_ids = fields.Many2many("res.partner.category", string='Tags')
    name = fields.Char()
'''


def test_extracts_all_three_relation_kinds_positional_both_quote_styles(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    (repo / "m" / "sale.py").write_text(RELATIONS_PY)
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/sale.py"], conn)
    rows = set(conn.execute(
        "SELECT model, field_name, kind, comodel FROM model_relations WHERE file='m/sale.py'"
    ).fetchall())
    assert rows == {
        ("sale.order", "partner_id", "m2o", "res.partner"),
        ("sale.order", "order_line", "o2m", "sale.order.line"),
        ("sale.order", "tag_ids", "m2m", "res.partner.category"),
    }
    # a plain Char field must never show up as a relation
    assert not any(r[1] == "name" for r in rows)


def test_comodel_name_kwarg_takes_precedence_over_positional(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    (repo / "m" / "model.py").write_text(
        "from odoo import fields, models\n\n"
        "class Thing(models.Model):\n"
        "    _name = 'm.thing'\n"
        "    owner_id = fields.Many2one(comodel_name='res.users')\n"
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/model.py"], conn)
    rows = conn.execute(
        "SELECT model, field_name, kind, comodel FROM model_relations WHERE file='m/model.py'"
    ).fetchall()
    assert rows == [("m.thing", "owner_id", "m2o", "res.users")]


def test_dynamic_comodel_is_skipped_silently(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    (repo / "m" / "model.py").write_text(
        "from odoo import fields, models\n"
        "SOME_MODEL = 'res.partner'\n\n"
        "class Thing(models.Model):\n"
        "    _name = 'm.thing'\n"
        "    dynamic_id = fields.Many2one(SOME_MODEL)\n"
        "    static_id = fields.Many2one('res.company')\n"
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/model.py"], conn)
    rows = conn.execute(
        "SELECT field_name, comodel FROM model_relations WHERE file='m/model.py'"
    ).fetchall()
    assert rows == [("static_id", "res.company")]


def test_field_attributed_to_name_when_class_only_has_name(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    (repo / "m" / "model.py").write_text(
        "from odoo import fields, models\n\n"
        "class Thing(models.Model):\n"
        "    _name = 'm.thing'\n"
        "    partner_id = fields.Many2one('res.partner')\n"
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/model.py"], conn)
    rows = conn.execute(
        "SELECT model FROM model_relations WHERE file='m/model.py'"
    ).fetchall()
    assert rows == [("m.thing",)]


def test_field_attributed_to_inherit_target_when_class_only_inherits(tmp_path):
    """A class with _inherit and no _name is extending an EXISTING model in
    place -- the fields it declares belong to that inherited model, not to
    some model named after the Python class."""
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    (repo / "m" / "model.py").write_text(
        "from odoo import fields, models\n\n"
        "class SaleOrderExtra(models.Model):\n"
        "    _inherit = 'sale.order'\n"
        "    x_extra_partner_id = fields.Many2one('res.partner')\n"
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/model.py"], conn)
    rows = conn.execute(
        "SELECT model, field_name FROM model_relations WHERE file='m/model.py'"
    ).fetchall()
    assert rows == [("sale.order", "x_extra_partner_id")]


def test_field_attributed_to_name_even_when_inherit_also_present(tmp_path):
    """When a class sets BOTH _name and _inherit (the same-name extension
    idiom), _name wins -- there is no separate 'inherit target' model to
    attribute the field to."""
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    (repo / "m" / "model.py").write_text(
        "from odoo import fields, models\n\n"
        "class SaleOrder(models.Model):\n"
        "    _name = 'sale.order'\n"
        "    _inherit = 'sale.order'\n"
        "    partner_id = fields.Many2one('res.partner')\n"
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/model.py"], conn)
    rows = conn.execute(
        "SELECT model, field_name FROM model_relations WHERE file='m/model.py'"
    ).fetchall()
    assert rows == [("sale.order", "partner_id")]


def test_model_relations_rerun_replaces_stale_rows_for_same_file(tmp_path):
    repo = tmp_path / "repo"
    (repo / "m").mkdir(parents=True)
    py_file = repo / "m" / "model.py"
    py_file.write_text(
        "from odoo import fields, models\n\n"
        "class Thing(models.Model):\n"
        "    _name = 'm.thing'\n"
        "    partner_id = fields.Many2one('res.partner')\n"
    )
    conn = db.get_db(tmp_path / "repo-map")
    odoo_model_graph.build(repo, ["m/model.py"], conn)
    py_file.write_text(
        "from odoo import fields, models\n\n"
        "class Thing(models.Model):\n"
        "    _name = 'm.thing'\n"
        "    company_id = fields.Many2one('res.company')\n"
    )
    odoo_model_graph.build(repo, ["m/model.py"], conn)
    rows = conn.execute(
        "SELECT model, field_name, comodel FROM model_relations WHERE file='m/model.py'"
    ).fetchall()
    assert rows == [("m.thing", "company_id", "res.company")]
