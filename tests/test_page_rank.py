from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import page_rank


def _seed(conn, rows):
    conn.executemany("INSERT INTO symbols (name, file, kind, line) VALUES (?, ?, ?, ?)", rows)
    conn.commit()


def test_hub_file_ranks_first(tmp_path):
    conn = db.get_db(tmp_path / "repo-map")
    _seed(conn, [
        ("helper", "hub.py", "def", 1),
        ("helper", "a.py", "ref", 5),
        ("helper", "b.py", "ref", 5),
        ("helper", "c.py", "ref", 5),
        ("lonely", "a.py", "def", 1),
    ])
    page_rank.build(conn)
    top = conn.execute("SELECT path FROM file_rank ORDER BY rank DESC LIMIT 1").fetchone()[0]
    assert top == "hub.py"


def test_rerun_is_idempotent(tmp_path):
    conn = db.get_db(tmp_path / "repo-map")
    _seed(conn, [("helper", "hub.py", "def", 1), ("helper", "a.py", "ref", 5)])
    page_rank.build(conn)
    first = conn.execute("SELECT path, rank FROM file_rank ORDER BY path").fetchall()
    page_rank.build(conn)
    second = conn.execute("SELECT path, rank FROM file_rank ORDER BY path").fetchall()
    assert first == second


def test_empty_symbols_table_is_noop(tmp_path):
    conn = db.get_db(tmp_path / "repo-map")
    page_rank.build(conn)  # must not raise
    assert conn.execute("SELECT COUNT(*) FROM file_rank").fetchone()[0] == 0
