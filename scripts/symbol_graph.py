"""Generic def/ref symbol extraction via tree-sitter, scoped SECONDARY to
the Odoo-specific layer (Task 4-7) -- meant to be consulted only inside
files that layer has already flagged as relevant. Uses tree-sitter's Query
API against the vendored tag files from Task 8 Step 1 (copied verbatim from
Aider's aider/queries/tree-sitter-language-pack/*.scm) which follow the
standard tree-sitter tagging convention: definitions are captured as
@name.definition.* and usages as @name.reference.* -- every other capture
in those files (@definition.*, @reference.*, @doc, ...) wraps a larger
enclosing span for context and is not itself a symbol name, so it's
skipped.

Per-file read/parse failures are isolated so one bad entry in
changed_files cannot abort the whole batch, mirroring the AST/XML
extractors in odoo_model_graph.py and owl_components.py. tree-sitter's
parser is error-tolerant by design and does not raise on malformed syntax
(confirmed by manual inspection: invalid UTF-8 fed into an identifier
position simply yields zero captures, not an exception -- the lexer never
tokenizes invalid bytes as part of an identifier). The realistic failure
mode here is an OSError at read time (e.g. a changed_files entry that is
actually a directory, or an unreadable file)."""
import sqlite3
from pathlib import Path

import tree_sitter_javascript as tsjavascript
import tree_sitter_python as tspython
from tree_sitter import Language, Parser, Query, QueryCursor

_QUERIES_DIR = Path(__file__).parent / "queries"

_LANGUAGES = {
    ".py": (Language(tspython.language()), "python-tags.scm"),
    ".js": (Language(tsjavascript.language()), "javascript-tags.scm"),
}


def _load_query(language: Language, query_filename: str) -> Query:
    query_text = (_QUERIES_DIR / query_filename).read_text()
    return Query(language, query_text)


# Built once per language at import time -- the query files never change at
# runtime, so there's no need to re-read and re-compile them on every file.
_QUERIES = {
    suffix: _load_query(language, query_filename)
    for suffix, (language, query_filename) in _LANGUAGES.items()
}


def build(repo_root: Path, changed_files: list[str], conn: sqlite3.Connection) -> None:
    relevant = [f for f in changed_files if Path(f).suffix in _LANGUAGES]
    for rel_path in relevant:
        conn.execute("DELETE FROM symbols WHERE file=?", (rel_path,))
        full_path = repo_root / rel_path
        if not full_path.exists():
            continue
        try:
            source = full_path.read_bytes()
        except OSError:
            continue  # e.g. a changed_files entry that's actually a directory

        suffix = Path(rel_path).suffix
        language, _ = _LANGUAGES[suffix]
        query = _QUERIES[suffix]

        # Buffer this file's rows locally and only touch the database once
        # the ENTIRE file has been extracted without raising -- keeps
        # per-file processing all-or-nothing, matching the convention used
        # by owl_components.py and odoo_model_graph.py.
        rows: list[tuple[str, str, str, int]] = []
        try:
            parser = Parser(language)
            tree = parser.parse(source)
            cursor = QueryCursor(query)
            captures = cursor.captures(tree.root_node)
            for capture_name, nodes in captures.items():
                if capture_name.startswith("name.definition."):
                    kind = "def"
                elif capture_name.startswith("name.reference."):
                    kind = "ref"
                else:
                    continue  # e.g. @definition.function, @doc -- not a name
                for node in nodes:
                    text = source[node.start_byte:node.end_byte].decode("utf-8")
                    line = node.start_point[0] + 1
                    rows.append((text, rel_path, kind, line))
        except UnicodeDecodeError:
            continue  # discard whatever was buffered for this file, skip it

        for row in rows:
            conn.execute(
                "INSERT INTO symbols (name, file, kind, line) VALUES (?, ?, ?, ?)",
                row,
            )
    conn.commit()
