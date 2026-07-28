"""OWL component <-> template <-> subcomponent <-> registry-key graph.
Odoo's OWL convention is stereotyped enough that all relationships resolve
via flat class-name/string-key matching, with no need for real ES6 import
resolution or a JS type checker -- mirrors the same simplifying assumption
already accepted for the Python _inherit case. Per-file read/parse/decode
failures are isolated so one malformed .js file cannot abort the whole
batch, mirroring the AST/XML extractors in odoo_model_graph.py and
qweb_templates.py."""
import sqlite3
from pathlib import Path

import tree_sitter_javascript as tsjs
from tree_sitter import Language, Parser

_LANGUAGE = Language(tsjs.language())
_PARSER = Parser(_LANGUAGE)


def _static_field_string_value(field_def_node, source: bytes) -> str | None:
    """For `static template = "x.Y";` return "x.Y". Returns None for
    non-string values (e.g. inline `xml\\`...\\`` templates -- out of scope
    for v1, tracked as a known gap)."""
    for child in field_def_node.children:
        if child.type == "string":
            text = source[child.start_byte:child.end_byte].decode("utf-8")
            return text.strip("\"'")
    return None


def _static_field_object_keys(field_def_node, source: bytes) -> list[str]:
    """For `static components = { A, B };` return ["A", "B"]."""
    keys = []
    for child in field_def_node.children:
        if child.type != "object":
            continue
        for prop in child.children:
            if prop.type in ("shorthand_property_identifier", "property_identifier"):
                keys.append(source[prop.start_byte:prop.end_byte].decode("utf-8"))
            elif prop.type == "pair":
                key_node = prop.child_by_field_name("key")
                if key_node is not None:
                    keys.append(source[key_node.start_byte:key_node.end_byte].decode("utf-8"))
    return keys


def _walk_class_declarations(node):
    # Iterative pre-order walk: bundled/minified JS in real Odoo checkouts
    # nests deeper than CPython's recursion limit, so no walker in this
    # module may recurse per tree level.
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == "class_declaration":
            yield current
        stack.extend(reversed(current.children))


def _find_category(node, source: bytes) -> str | None:
    """Resolve the registry category a `.add(...)` call belongs to.

    `node` is expected to be the `object` of a `.add(...)` call's callee
    member_expression -- i.e. the thing `.add` was called on. That thing is
    itself a call_expression, either `registry.category("cat")` directly, or
    another `.add(...)` link earlier in a chain (since Odoo's real
    `registry.add()` returns `this`, chains like
    `.category("fields").add("a", A).add("b", B)` are a real, supported
    pattern). We walk up through zero or more `.add(...)` links until we
    reach the `.category(...)` call and return its own first argument.
    Returns None if the chain doesn't bottom out at a `.category(...)` call.
    """
    while True:
        if node.type != "call_expression":
            return None
        callee = node.child_by_field_name("function")
        if callee is None or callee.type != "member_expression":
            return None
        prop = callee.child_by_field_name("property")
        if prop is None:
            return None
        prop_name = source[prop.start_byte:prop.end_byte]
        if prop_name == b"category":
            args = node.child_by_field_name("arguments")
            if args is None:
                return None
            arg_nodes = [c for c in args.children if c.type not in ("(", ")", ",")]
            if not arg_nodes:
                return None
            return source[arg_nodes[0].start_byte:arg_nodes[0].end_byte].decode("utf-8").strip("\"'")
        if prop_name == b"add":
            obj = callee.child_by_field_name("object")
            if obj is None:
                return None
            node = obj
            continue
        return None


def _extract_registry_calls(node, source: bytes):
    """Find `registry.category("cat").add("key", Identifier)` call
    expressions, including every link of a chain such as
    `registry.category("fields").add("a", A).add("b", B).add("c", C)` --
    each `.add(...)` call node in the tree independently resolves its
    category by walking up through any intermediate `.add(...)` links (see
    `_find_category`) and yields its own `(category, key, symbol)` tuple.
    The walk visits every descendant node, so each independent
    registry.category(...).add(...) statement in a file is matched on its
    own, regardless of how many other such statements or unrelated
    expressions surround it."""
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == "call_expression":
            callee = current.child_by_field_name("function")
            if callee is not None and callee.type == "member_expression":
                prop = callee.child_by_field_name("property")
                obj = callee.child_by_field_name("object")
                if prop is not None and source[prop.start_byte:prop.end_byte] == b"add" and obj is not None:
                    category = _find_category(obj, source)
                    if category is not None:
                        args = current.child_by_field_name("arguments")
                        if args is not None:
                            arg_nodes = [c for c in args.children if c.type not in ("(", ")", ",")]
                            if len(arg_nodes) >= 2:
                                key = source[arg_nodes[0].start_byte:arg_nodes[0].end_byte].decode("utf-8").strip("\"'")
                                symbol = source[arg_nodes[1].start_byte:arg_nodes[1].end_byte].decode("utf-8")
                                yield (category, key, symbol)
        stack.extend(reversed(current.children))


def build(repo_root: Path, changed_files: list[str], conn: sqlite3.Connection) -> None:
    js_files = [f for f in changed_files if f.endswith(".js")]
    for rel_path in js_files:
        # owl_subcomponent carries its own `file` column (schema v2), so
        # this delete is scoped directly to the file being reprocessed --
        # no cross-table subquery needed. Schema v1 used to scope this
        # delete by component NAME only (via a subquery into
        # owl_component), which meant two unrelated files each defining a
        # same-named component (e.g. two addons both with a `Widget`
        # class) would wipe out each other's subcomponent rows the moment
        # either file was reprocessed -- a real edge-loss bug even during
        # an otherwise-clean full rebuild.
        conn.execute("DELETE FROM owl_subcomponent WHERE file=?", (rel_path,))
        conn.execute("DELETE FROM owl_component WHERE file=?", (rel_path,))
        conn.execute("DELETE FROM registry_entry WHERE file=?", (rel_path,))
        full_path = repo_root / rel_path
        if not full_path.exists():
            continue
        try:
            source = full_path.read_bytes()
        except OSError:
            continue

        # Buffer this file's rows locally and only touch the database once
        # the ENTIRE file has been extracted without raising. This keeps
        # per-file processing all-or-nothing: if a later class in a
        # multi-class file triggers a UnicodeDecodeError, we must not have
        # already committed-pending INSERTs for earlier classes in the same
        # file -- that would leave a "skipped" file partially represented.
        component_rows: list[tuple[str, str, str | None]] = []
        subcomponent_rows: list[tuple[str, str, str]] = []
        registry_rows: list[tuple[str, str, str, str]] = []
        try:
            tree = _PARSER.parse(source)

            for class_node in _walk_class_declarations(tree.root_node):
                name_node = class_node.child_by_field_name("name")
                if name_node is None:
                    continue
                class_name = source[name_node.start_byte:name_node.end_byte].decode("utf-8")
                template_name = None
                subcomponents: list[str] = []
                body = class_node.child_by_field_name("body")
                if body is None:
                    continue
                for member in body.children:
                    if member.type != "field_definition":
                        continue
                    prop_node = member.child_by_field_name("property")
                    if prop_node is None:
                        continue
                    prop_name = source[prop_node.start_byte:prop_node.end_byte].decode("utf-8")
                    if prop_name == "template":
                        template_name = _static_field_string_value(member, source)
                    elif prop_name == "components":
                        subcomponents = _static_field_object_keys(member, source)
                if template_name is not None or subcomponents:
                    component_rows.append((class_name, rel_path, template_name))
                    for sub in subcomponents:
                        subcomponent_rows.append((class_name, sub, rel_path))

            for category, key, symbol in _extract_registry_calls(tree.root_node, source):
                registry_rows.append((category, key, rel_path, symbol))
        except UnicodeDecodeError:
            # non-UTF-8 source somewhere in the file -- discard whatever was
            # buffered for this file so far and skip it entirely, don't
            # crash the whole build and don't partially insert.
            continue

        for row in component_rows:
            conn.execute(
                "INSERT OR REPLACE INTO owl_component (name, file, template_name) VALUES (?, ?, ?)",
                row,
            )
        for row in subcomponent_rows:
            conn.execute(
                "INSERT INTO owl_subcomponent (component, subcomponent, file) VALUES (?, ?, ?)",
                row,
            )
        for row in registry_rows:
            conn.execute(
                "INSERT INTO registry_entry (category, key, file, symbol) VALUES (?, ?, ?, ?)",
                row,
            )
    conn.commit()
