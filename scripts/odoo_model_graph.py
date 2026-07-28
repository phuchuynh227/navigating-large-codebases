"""Custom AST extractor for Odoo model _name/_inherit/_inherits class
attributes. Odoo's registry links these across files purely by string-key
lookup at runtime — no import statement, no shared AST node — so no
generic tool (tree-sitter, LSP, SCIP) can ever see this edge. This is the
primary, highest-leverage layer."""
import ast
import sqlite3
from pathlib import Path


def _assign_literal(stmt: ast.Assign):
    """ast.literal_eval() a class-level assignment's RHS, or None if it
    isn't a literal Python can safely evaluate (a computed expression, a
    variable reference, ...) -- shared by every _name/_inherit/_inherits
    extraction site so the same guard exists in exactly one place."""
    try:
        return ast.literal_eval(stmt.value)
    except (ValueError, SyntaxError):
        return None


def _iter_odoo_class_attrs(source: str, filename: str):
    """Yield (kind, model_names) for every _name/_inherit/_inherits
    class-level assignment found in any class body."""
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for stmt in node.body:
            if not isinstance(stmt, ast.Assign):
                continue
            targets = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
            if "_name" in targets:
                value = _assign_literal(stmt)
                if isinstance(value, str):
                    yield ("name", [value])
            elif "_inherit" in targets:
                value = _assign_literal(stmt)
                if isinstance(value, str):
                    yield ("inherit", [value])
                elif isinstance(value, list):
                    yield ("inherit", value)
            elif "_inherits" in targets:
                value = _assign_literal(stmt)
                if isinstance(value, dict):
                    yield ("inherits", list(value.keys()))


def _class_resolved_model_names(node: ast.ClassDef) -> list[str]:
    """The model name(s) a field declared directly in this class body
    belongs to: its own `_name` if the class defines one (even alongside
    an `_inherit`, e.g. the classic same-name _name+_inherit extension
    idiom -- `_name` wins), otherwise its `_inherit` target(s) when the
    class only extends an existing model in place. Walks the same
    _name/_inherit shape `_iter_odoo_class_attrs` does, one class at a
    time rather than flattened across the whole tree, since field
    attribution needs to know which single class a field assignment
    sits inside."""
    name_value = None
    inherit_values: list[str] = []
    for stmt in node.body:
        if not isinstance(stmt, ast.Assign):
            continue
        targets = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
        if "_name" in targets:
            value = _assign_literal(stmt)
            if isinstance(value, str):
                name_value = value
        elif "_inherit" in targets:
            value = _assign_literal(stmt)
            if isinstance(value, str):
                inherit_values = [value]
            elif isinstance(value, list):
                inherit_values = list(value)
    return [name_value] if name_value is not None else inherit_values


def _iter_field_wiring(source: str, filename: str):
    """Yield (field_name, kind, target) for Odoo's string-keyed field wiring:
    compute=/inverse=/related= kwargs on field declarations, and
    @api.depends("...") decorator arguments. These are exactly the
    references a call-site symbol graph can never see (they are strings,
    not calls) -- the project's own core thesis applied at field level."""
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for stmt in node.body:
            if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call):
                targets = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
                if len(targets) != 1:
                    continue
                field_name = targets[0]
                for kw in stmt.value.keywords:
                    if kw.arg in ("compute", "inverse", "related") and \
                            isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        yield (field_name, kw.arg, kw.value.value)
            elif isinstance(stmt, ast.FunctionDef):
                for deco in stmt.decorator_list:
                    if not (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)
                            and deco.func.attr == "depends"):
                        continue
                    for arg in deco.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            yield (stmt.name, "depends", arg.value)


_RELATION_FIELD_KIND = {"Many2one": "m2o", "One2many": "o2m", "Many2many": "m2m"}


def _relation_field_kind(call: ast.Call) -> str | None:
    """'m2o'/'o2m'/'m2m' if `call` is a Many2one/One2many/Many2many field
    constructor -- matched on the call's own trailing attribute/name
    (`fields.Many2one(...)` or a directly-imported `Many2one(...)`), None
    for every other field type (Char, Integer, Selection, ...)."""
    func = call.func
    if isinstance(func, ast.Attribute):
        name = func.attr
    elif isinstance(func, ast.Name):
        name = func.id
    else:
        return None
    return _RELATION_FIELD_KIND.get(name)


def _relation_comodel(call: ast.Call) -> str | None:
    """The declared comodel string for a Many2one/One2many/Many2many call:
    the `comodel_name=` kwarg if present (wins even if both forms are
    somehow given -- matching Odoo's own keyword-first resolution),
    otherwise the first positional argument. Either way, only a string
    literal counts -- a variable or expression is a dynamic comodel no
    static parser (this one included) can resolve, and yields None so
    the caller skips the declaration silently."""
    for kw in call.keywords:
        if kw.arg == "comodel_name":
            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                return kw.value.value
            return None
    if call.args and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str):
        return call.args[0].value
    return None


def _iter_model_relations(source: str, filename: str):
    """Yield (model, field_name, kind, comodel) for every
    Many2one/One2many/Many2many field declared in any class body,
    attributed to that class's resolved model (see
    _class_resolved_model_names) -- Odoo's model-to-model DATA relations,
    invisible to a generic syntax tool for the same reason _name/_inherit
    linkage is: the comodel is a string, not an import or a call target.
    A class that resolves to no model at all (an _inherit-list class
    whose _inherit is itself dynamic, or a plain non-Odoo class) yields
    nothing for the fields inside it."""
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        models_for_class = _class_resolved_model_names(node)
        if not models_for_class:
            continue
        for stmt in node.body:
            if not (isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call)):
                continue
            targets = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
            if len(targets) != 1:
                continue
            kind = _relation_field_kind(stmt.value)
            if kind is None:
                continue
            comodel = _relation_comodel(stmt.value)
            if comodel is None:
                continue
            field_name = targets[0]
            for model in models_for_class:
                yield (model, field_name, kind, comodel)


def build(repo_root: Path, changed_files: list[str], conn: sqlite3.Connection) -> None:
    py_files = [f for f in changed_files if f.endswith(".py")]
    for rel_path in py_files:
        conn.execute("DELETE FROM models WHERE file=?", (rel_path,))
        conn.execute("DELETE FROM field_wiring WHERE file=?", (rel_path,))
        conn.execute("DELETE FROM model_relations WHERE file=?", (rel_path,))
        full_path = repo_root / rel_path
        if not full_path.exists():
            continue
        try:
            source = full_path.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        try:
            for kind, model_names in _iter_odoo_class_attrs(source, rel_path):
                for model_name in model_names:
                    conn.execute(
                        "INSERT OR REPLACE INTO models (model_name, file, kind) VALUES (?, ?, ?)",
                        (model_name, rel_path, kind),
                    )
            for field_name, kind, target in _iter_field_wiring(source, rel_path):
                conn.execute(
                    "INSERT INTO field_wiring (file, field_name, kind, target) VALUES (?, ?, ?, ?)",
                    (rel_path, field_name, kind, target),
                )
            for model_name, field_name, kind, comodel in _iter_model_relations(source, rel_path):
                conn.execute(
                    "INSERT OR REPLACE INTO model_relations "
                    "(model, field_name, kind, comodel, file) VALUES (?, ?, ?, ?, ?)",
                    (model_name, field_name, kind, comodel, rel_path),
                )
        except SyntaxError:
            continue  # unparsable file — skip, don't crash the whole build
    conn.commit()
