"""QWeb/OWL template inheritance graph. Per Odoo's own asset-bundling docs,
JS-side templates are 'read from the filesystem and concatenated' at
request time — there is no bundler graph to evaluate, just flat
t-name/t-inherit/t-call name matching (same pattern as ir.ui.view's
inherit_id, applied to a second XML dialect)."""
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path


def build(repo_root: Path, changed_files: list[str], conn: sqlite3.Connection) -> None:
    xml_files = [f for f in changed_files if f.endswith(".xml")]
    for rel_path in xml_files:
        conn.execute("DELETE FROM qweb_template WHERE file=?", (rel_path,))
        conn.execute("DELETE FROM qweb_edge WHERE from_file=?", (rel_path,))
        full_path = repo_root / rel_path
        if not full_path.exists():
            continue
        try:
            root = ET.parse(full_path).getroot()
        except ET.ParseError:
            continue
        if root.tag != "templates":
            continue  # not a JS/OWL template bundle (ir.ui.view <template> handled by odoo_view_graph)
        for t_node in root.iter("t"):
            name = t_node.get("t-name")
            if name:
                t_inherit = t_node.get("t-inherit")
                is_base = 0 if t_inherit else 1
                conn.execute(
                    "INSERT OR REPLACE INTO qweb_template (name, file, is_base) VALUES (?, ?, ?)",
                    (name, rel_path, is_base),
                )
                if t_inherit:
                    conn.execute(
                        "INSERT INTO qweb_edge (from_file, ref_kind, target_name) VALUES (?, ?, ?)",
                        (rel_path, "t-inherit", t_inherit),
                    )
            t_call = t_node.get("t-call")
            if t_call:
                conn.execute(
                    "INSERT INTO qweb_edge (from_file, ref_kind, target_name) VALUES (?, ?, ?)",
                    (rel_path, "t-call", t_call),
                )
    conn.commit()
