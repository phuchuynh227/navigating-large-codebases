"""Odoo module manifest dependency graph. Parses __manifest__.py files
with a small stdlib-only `ast`-based parser (a manifest is always a
single dict literal, per Odoo convention), rather than depending on the
external manifestoo/manifestoo-core package — this parsing task is small
enough that self-writing it is cheaper and lower-risk than adding a
dependency."""
import ast
import json
import sqlite3
from pathlib import Path


def _parse_manifest(manifest_path: Path) -> dict:
    """Safe literal-eval parse of a __manifest__.py file (it is always a
    single dict literal, per Odoo convention)."""
    tree = ast.parse(manifest_path.read_text(), filename=str(manifest_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            return ast.literal_eval(node)
    return {}


def build(repo_root: Path, changed_files: list[str], conn: sqlite3.Connection) -> None:
    manifest_rel_paths = [f for f in changed_files if f.endswith("__manifest__.py")]
    for rel_path in manifest_rel_paths:
        manifest_path = repo_root / rel_path
        if not manifest_path.exists():
            module_name = Path(rel_path).parent.name
            conn.execute("DELETE FROM modules WHERE name=?", (module_name,))
            continue
        try:
            manifest_data = _parse_manifest(manifest_path)
            module_name = manifest_path.parent.name
            module_rel_dir = str(Path(rel_path).parent)
            depends = manifest_data.get("depends", [])
        except (SyntaxError, ValueError):
            # Malformed manifest (invalid Python, or a non-literal value
            # such as a dynamically computed field): skip this one file
            # rather than aborting the whole batch.
            continue
        conn.execute(
            "INSERT OR REPLACE INTO modules (name, path, depends) VALUES (?, ?, ?)",
            (module_name, module_rel_dir, json.dumps(depends)),
        )
    conn.commit()
