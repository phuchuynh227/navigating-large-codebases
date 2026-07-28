import sqlite3
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db

def test_get_repo_map_dir_mirrors_claude_project_slug(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    repo_root = tmp_path / "code" / "myrepo"
    repo_root.mkdir(parents=True)
    result = db.get_repo_map_dir(repo_root)
    expected_slug = str(repo_root.resolve()).replace("/", "-")
    assert result == fake_home / ".claude" / "projects" / expected_slug / "repo-map"

def test_get_db_creates_schema_and_is_idempotent(tmp_path):
    repo_map_dir = tmp_path / "repo-map"
    conn = db.get_db(repo_map_dir)
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    assert {"files", "modules", "models", "views", "qweb_template", "qweb_edge",
            "owl_component", "owl_subcomponent", "registry_entry", "symbols",
            "co_change", "file_commit_count", "_meta"} <= tables
    conn.close()
    # Reopening must not fail or duplicate schema
    conn2 = db.get_db(repo_map_dir)
    version = conn2.execute("SELECT value FROM _meta WHERE key='schema_version'").fetchone()[0]
    assert version == str(db.SCHEMA_VERSION)
    conn2.close()


def test_get_db_uses_wal_mode_and_busy_timeout(tmp_path):
    conn = db.get_db(tmp_path / "repo-map")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_reader_not_blocked_by_uncommitted_writer(tmp_path):
    repo_map = tmp_path / "repo-map"
    writer = db.get_db(repo_map)
    writer.executemany(
        "INSERT INTO symbols (name, file, kind, line) VALUES (?, ?, ?, ?)",
        [(f"sym{i}", f"f{i}.py", "ref", i) for i in range(100000)],
    )
    # no commit -- large writer transaction forces dirty pages to spill;
    # without WAL a fresh reader now hits "database is locked"
    reader = sqlite3.connect(repo_map / db.DB_FILENAME)
    count = reader.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
    assert count == 0  # WAL snapshot: pre-write state, no "database is locked"
    reader.close()
    writer.rollback()


def test_delete_db_files_removes_db_and_sidecars(tmp_path):
    repo_map = tmp_path / "repo-map"
    conn = db.get_db(repo_map)
    conn.close()
    (repo_map / (db.DB_FILENAME + "-wal")).write_bytes(b"x")
    (repo_map / (db.DB_FILENAME + "-shm")).write_bytes(b"x")
    db.delete_db_files(repo_map)
    assert not (repo_map / db.DB_FILENAME).exists()
    assert not (repo_map / (db.DB_FILENAME + "-wal")).exists()
    assert not (repo_map / (db.DB_FILENAME + "-shm")).exists()
    assert repo_map.exists()  # the directory itself stays


def test_delete_db_files_on_missing_files_is_noop(tmp_path):
    repo_map = tmp_path / "repo-map"
    repo_map.mkdir(parents=True)
    db.delete_db_files(repo_map)  # must not raise
