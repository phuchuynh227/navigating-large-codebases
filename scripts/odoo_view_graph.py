"""Custom XML extractor for ir.ui.view inherit_id — the second half of the
Odoo cross-module linkage that no generic syntax tool can see. Also indexes
which fields a view's arch references (view_fields), so a BA-type "adjusting
field X affects which views?" question can be answered by a join instead of
a re-read of every arch by hand."""
import re
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path

# An inherited view's xpath `expr` attribute locates the node an
# add/replace/move operation patches, e.g.
#   expr="//field[@name='partner_id']"
#   expr="//page[@name='other']//field[@name='x']"
# `expr` targets the INHERITED view's rendered arch, not this static XML
# tree, so it is matched as a plain string rather than parsed as XPath.
# One pattern -- a bare `@name='X'` / `@name="X"` attribute match, either
# quote style -- covers both the `field[@name=...]` bracket form named
# above (that substring itself contains `@name='X'`) and a standalone
# `@name=...` predicate on some other element.
_EXPR_FIELD_NAME_RE = re.compile(r"""@name=(['"])([^'"]*)\1""")


def _fields_referenced_by_arch(arch_field: ET.Element) -> set[str]:
    """Field names an ir.ui.view's arch references, gathered three ways:
    every `<field name="...">` element at any depth, every `<label for=
    "...">`'s target field, and every field name named by a descendant's
    xpath `expr` attribute. Pure function of the parsed `<field name="arch">`
    element -- no I/O -- so it is unit-testable the same way as the rest of
    this module.
    """
    names: set[str] = set()
    for field_el in arch_field.findall(".//field"):
        name = field_el.get("name")
        if name:
            names.add(name)
    for label_el in arch_field.findall(".//label"):
        for_name = label_el.get("for")
        if for_name:
            names.add(for_name)
    for el in arch_field.iter():
        expr = el.get("expr")
        if expr:
            names.update(m.group(2) for m in _EXPR_FIELD_NAME_RE.finditer(expr))
    return names


def build(repo_root: Path, changed_files: list[str], conn: sqlite3.Connection) -> None:
    xml_files = [f for f in changed_files if f.endswith(".xml")]
    for rel_path in xml_files:
        conn.execute("DELETE FROM views WHERE file=?", (rel_path,))
        conn.execute("DELETE FROM view_fields WHERE file=?", (rel_path,))
        full_path = repo_root / rel_path
        if not full_path.exists():
            continue
        try:
            root = ET.parse(full_path).getroot()
        except ET.ParseError:
            continue
        for record in root.iter("record"):
            if record.get("model") != "ir.ui.view":
                continue
            xml_id = record.get("id")
            if not xml_id:
                continue
            model = None
            inherit_id = None
            arch_field = None
            for field in record.findall("field"):
                fname = field.get("name")
                if fname == "model":
                    model = field.text
                elif fname == "inherit_id":
                    inherit_id = field.get("ref")
                elif fname == "arch":
                    arch_field = field
            conn.execute(
                "INSERT OR REPLACE INTO views (xml_id, file, model, inherit_id) VALUES (?, ?, ?, ?)",
                (xml_id, rel_path, model, inherit_id),
            )
            if arch_field is not None:
                for field_name in _fields_referenced_by_arch(arch_field):
                    conn.execute(
                        "INSERT OR IGNORE INTO view_fields (xml_id, file, field_name) VALUES (?, ?, ?)",
                        (xml_id, rel_path, field_name),
                    )
    conn.commit()
