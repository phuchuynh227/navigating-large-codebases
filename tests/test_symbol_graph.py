from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import symbol_graph

PY_SOURCE = """
def compute_total(order):
    return _sum_lines(order)

def _sum_lines(order):
    return sum(l.price for l in order.lines)
"""

JS_SOURCE = """
function computeTotal(order) {
    return sumLines(order);
}

function sumLines(order) {
    return order.lines.length;
}
"""


def test_extracts_function_definitions(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "sale.py").write_text(PY_SOURCE)
    conn = db.get_db(tmp_path / "repo-map")
    symbol_graph.build(repo, ["sale.py"], conn)
    defs = {row[0] for row in conn.execute(
        "SELECT name FROM symbols WHERE file='sale.py' AND kind='def'"
    )}
    assert "compute_total" in defs
    assert "_sum_lines" in defs


def test_extracts_call_references(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "sale.py").write_text(PY_SOURCE)
    conn = db.get_db(tmp_path / "repo-map")
    symbol_graph.build(repo, ["sale.py"], conn)
    refs = {row[0] for row in conn.execute(
        "SELECT name FROM symbols WHERE file='sale.py' AND kind='ref'"
    )}
    assert "_sum_lines" in refs


def test_extracts_javascript_function_definitions(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "sale.js").write_text(JS_SOURCE)
    conn = db.get_db(tmp_path / "repo-map")
    symbol_graph.build(repo, ["sale.js"], conn)
    defs = {row[0] for row in conn.execute(
        "SELECT name FROM symbols WHERE file='sale.js' AND kind='def'"
    )}
    assert "computeTotal" in defs
    assert "sumLines" in defs


def test_extracts_javascript_call_references(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "sale.js").write_text(JS_SOURCE)
    conn = db.get_db(tmp_path / "repo-map")
    symbol_graph.build(repo, ["sale.js"], conn)
    refs = {row[0] for row in conn.execute(
        "SELECT name FROM symbols WHERE file='sale.js' AND kind='ref'"
    )}
    assert "sumLines" in refs


def test_rerun_replaces_rows_for_changed_file(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    f = repo / "sale.py"
    f.write_text("def a():\n    pass\n")
    conn = db.get_db(tmp_path / "repo-map")
    symbol_graph.build(repo, ["sale.py"], conn)
    f.write_text("def b():\n    pass\n")
    symbol_graph.build(repo, ["sale.py"], conn)
    defs = {row[0] for row in conn.execute(
        "SELECT name FROM symbols WHERE file='sale.py' AND kind='def'"
    )}
    assert defs == {"b"}


def test_rerun_build_twice_on_unchanged_file_has_no_duplicates(tmp_path):
    """Calling build() twice on the SAME unchanged file must not double up
    rows -- the DELETE-then-INSERT pattern must actually clear old rows for
    a file before re-inserting, not just append."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "sale.py").write_text(PY_SOURCE)
    conn = db.get_db(tmp_path / "repo-map")

    symbol_graph.build(repo, ["sale.py"], conn)
    symbol_graph.build(repo, ["sale.py"], conn)

    rows = conn.execute(
        "SELECT name, kind FROM symbols WHERE file='sale.py'"
    ).fetchall()
    def_count = sum(1 for _, kind in rows if kind == "def")
    assert def_count == 2  # compute_total + _sum_lines, not 4


def test_malformed_file_does_not_corrupt_good_file_in_same_batch(tmp_path):
    """A bad entry processed in the same build() call as a good file must
    not drop or corrupt the good file's rows -- per-file failure isolation
    must actually be per-file, not batch-wide.

    tree-sitter's parser is error-tolerant by design: malformed *syntax*
    never raises (confirmed by manual inspection -- feeding invalid UTF-8
    bytes into an identifier position yields zero captures, not an
    exception, since the lexer simply refuses to tokenize invalid bytes as
    part of an identifier). The realistic failure mode this extractor can
    actually hit is an OSError at read time, e.g. a changed_files entry
    that turns out to be a directory rather than a real file (or one that's
    unreadable). We reproduce that here: "broken.py" is a directory, so
    full_path.read_bytes() raises IsADirectoryError.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    broken = repo / "broken.py"
    broken.mkdir()  # a directory named *.py -- read_bytes() will raise OSError
    good = repo / "sale.py"
    good.write_text(PY_SOURCE)
    conn = db.get_db(tmp_path / "repo-map")

    symbol_graph.build(repo, ["broken.py", "sale.py"], conn)  # must not raise

    broken_rows = conn.execute(
        "SELECT name FROM symbols WHERE file='broken.py'"
    ).fetchall()
    assert broken_rows == []  # bad entry discarded, nothing inserted for it

    good_defs = {row[0] for row in conn.execute(
        "SELECT name FROM symbols WHERE file='sale.py' AND kind='def'"
    )}
    assert good_defs == {"compute_total", "_sum_lines"}
