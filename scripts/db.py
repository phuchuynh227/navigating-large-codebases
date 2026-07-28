"""Shared SQLite schema and connection helper for navigating-large-codebases.
Owns the ONLY CREATE TABLE statements in this project — every other script
imports get_db()/get_repo_map_dir() from here rather than touching schema.
"""
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 9

DB_FILENAME = "repo-map.sqlite"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS _meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    mtime REAL,
    size INTEGER,
    content_hash TEXT,
    indexed_at TEXT
);
CREATE TABLE IF NOT EXISTS modules (
    name TEXT PRIMARY KEY,
    path TEXT,
    depends TEXT
);
CREATE TABLE IF NOT EXISTS models (
    model_name TEXT NOT NULL,
    file TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (model_name, file, kind)
);
CREATE TABLE IF NOT EXISTS views (
    xml_id TEXT NOT NULL,
    file TEXT NOT NULL,
    model TEXT,
    inherit_id TEXT,
    PRIMARY KEY (xml_id, file)
);
CREATE TABLE IF NOT EXISTS view_fields (
    xml_id TEXT NOT NULL,
    file TEXT NOT NULL,
    field_name TEXT NOT NULL,
    PRIMARY KEY (xml_id, file, field_name)
);
CREATE TABLE IF NOT EXISTS qweb_template (
    name TEXT NOT NULL,
    file TEXT NOT NULL,
    is_base INTEGER NOT NULL,
    PRIMARY KEY (name, file)
);
CREATE TABLE IF NOT EXISTS qweb_edge (
    from_file TEXT NOT NULL,
    ref_kind TEXT NOT NULL,
    target_name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS owl_component (
    name TEXT NOT NULL,
    file TEXT NOT NULL,
    template_name TEXT,
    PRIMARY KEY (name, file)
);
CREATE TABLE IF NOT EXISTS owl_subcomponent (
    component TEXT NOT NULL,
    subcomponent TEXT NOT NULL,
    file TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS registry_entry (
    category TEXT NOT NULL,
    key TEXT NOT NULL,
    file TEXT NOT NULL,
    symbol TEXT
);
CREATE TABLE IF NOT EXISTS symbols (
    name TEXT NOT NULL,
    file TEXT NOT NULL,
    kind TEXT NOT NULL,
    line INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS co_change (
    file_a TEXT NOT NULL,
    file_b TEXT NOT NULL,
    shared_commits INTEGER NOT NULL,
    degree_a REAL NOT NULL,
    degree_b REAL NOT NULL,
    PRIMARY KEY (file_a, file_b)
);
CREATE TABLE IF NOT EXISTS file_commit_count (
    path TEXT PRIMARY KEY,
    total_commits INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS field_wiring (
    file TEXT NOT NULL,
    field_name TEXT NOT NULL,
    kind TEXT NOT NULL,
    target TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS file_rank (
    path TEXT PRIMARY KEY,
    rank REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS model_relations (
    model TEXT NOT NULL,
    field_name TEXT NOT NULL,
    kind TEXT NOT NULL,
    comodel TEXT NOT NULL,
    file TEXT NOT NULL,
    PRIMARY KEY (model, field_name, file)
);
"""


def get_repo_map_dir(repo_root: Path) -> Path:
    """Mirrors Claude Code's own auto-memory path convention
    (~/.claude/projects/<slug>/memory/) so generated data never
    lives inside the analyzed repo."""
    slug = str(repo_root.resolve()).replace("/", "-")
    return Path.home() / ".claude" / "projects" / slug / "repo-map"


def get_db(repo_map_dir: Path) -> sqlite3.Connection:
    repo_map_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(repo_map_dir / DB_FILENAME)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(SCHEMA_SQL)
    conn.execute(
        "INSERT OR IGNORE INTO _meta (key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()
    return conn


def delete_db_files(repo_map_dir: Path) -> None:
    """Remove the sqlite file AND its WAL sidecars. A stale -wal/-shm file
    sitting next to a freshly recreated database is a corruption vector, so
    no caller may unlink the db file directly."""
    for suffix in ("-wal", "-shm", ""):
        (repo_map_dir / (DB_FILENAME + suffix)).unlink(missing_ok=True)


def check_integrity(repo_map_dir: Path) -> bool:
    """Return True if repo-map.sqlite is either absent (nothing to check --
    a fresh build will create it) or passes `PRAGMA quick_check`. Return
    False if the file exists but is corrupt: opening it or running the
    pragma raises, or the pragma reports anything other than a single 'ok'
    row. Callers (query_map.py's rebuild orchestrator) should treat a False
    result the same as any other rebuild trigger -- delete the file and
    rebuild from scratch -- rather than let a corrupt file crash get_db()'s
    own CREATE TABLE / _meta reads."""
    db_path = repo_map_dir / DB_FILENAME
    if not db_path.exists():
        return True
    try:
        conn = sqlite3.connect(db_path)
        try:
            result = conn.execute("PRAGMA quick_check").fetchone()
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return False
    return result is not None and result[0] == "ok"
