import subprocess
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import co_change


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _commit(repo, files_content: dict, message):
    for name, content in files_content.items():
        (repo / name).write_text(content)
    _git(repo, "add", *files_content.keys())
    _git(repo, "commit", "-q", "-m", message)


def _init_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "t")
    return repo


def test_files_changed_together_get_recorded(tmp_path):
    repo = _init_repo(tmp_path)
    for i in range(4):
        _commit(repo, {"a.py": f"v{i}", "b.py": f"v{i}"}, f"commit {i}")
    conn = db.get_db(tmp_path / "repo-map")
    co_change.build(repo, conn, since="10 years ago")
    row = conn.execute(
        "SELECT shared_commits FROM co_change WHERE (file_a=? AND file_b=?) OR (file_a=? AND file_b=?)",
        ("a.py", "b.py", "b.py", "a.py"),
    ).fetchone()
    assert row is not None
    assert row[0] == 4


def test_below_min_shared_revs_is_dropped(tmp_path):
    repo = _init_repo(tmp_path)
    _commit(repo, {"a.py": "v0", "c.py": "v0"}, "only once")
    conn = db.get_db(tmp_path / "repo-map")
    co_change.build(repo, conn, since="10 years ago")
    row = conn.execute(
        "SELECT * FROM co_change WHERE (file_a='a.py' AND file_b='c.py') OR (file_a='c.py' AND file_b='a.py')"
    ).fetchone()
    assert row is None  # MIN_SHARED_REVS default is 3, one shared commit must not qualify


def test_mass_changeset_is_excluded_as_noise(tmp_path):
    repo = _init_repo(tmp_path)
    for iteration in range(4):
        many_files = {f"f{i}.py": f"v{iteration}" for i in range(60)}
        _commit(repo, many_files, "mass reformat")
    conn = db.get_db(tmp_path / "repo-map")
    co_change.build(repo, conn, since="10 years ago")
    count = conn.execute("SELECT COUNT(*) FROM co_change").fetchone()[0]
    assert count == 0  # MAX_CHANGESET_SIZE default is 50, 60-file commits must be dropped entirely


def test_build_is_idempotent_on_rerun(tmp_path):
    """Verify that calling build() twice produces identical results (no row duplication)."""
    repo = _init_repo(tmp_path)
    # Create commits touching a.py and b.py together
    for i in range(4):
        _commit(repo, {"a.py": f"v{i}", "b.py": f"v{i}"}, f"shared commit {i}")
    # Create a commit touching c.py and d.py together to have another pair
    _commit(repo, {"c.py": "v0", "d.py": "v0"}, "third pair - solo instance (will not be recorded)")

    conn = db.get_db(tmp_path / "repo-map")

    # First build
    co_change.build(repo, conn, since="10 years ago")
    first_count = conn.execute("SELECT COUNT(*) FROM co_change").fetchone()[0]
    first_rows = conn.execute(
        "SELECT file_a, file_b, shared_commits FROM co_change ORDER BY file_a, file_b"
    ).fetchall()

    # Second build (idempotency test)
    co_change.build(repo, conn, since="10 years ago")
    second_count = conn.execute("SELECT COUNT(*) FROM co_change").fetchone()[0]
    second_rows = conn.execute(
        "SELECT file_a, file_b, shared_commits FROM co_change ORDER BY file_a, file_b"
    ).fetchall()

    # Assert same row count after rerun
    assert first_count == second_count
    # Assert same exact rows after rerun
    assert first_rows == second_rows


def test_asymmetric_degree_a_and_degree_b(tmp_path):
    """Verify degree_a and degree_b are correctly calculated for files with different total_commits."""
    repo = _init_repo(tmp_path)

    # Create 3 commits touching only a.py (solo commits)
    for i in range(3):
        _commit(repo, {"a.py": f"solo_v{i}"}, f"a.py solo commit {i}")

    # Create 3 commits touching both a.py and b.py (shared commits)
    for i in range(3):
        _commit(repo, {"a.py": f"shared_v{i}", "b.py": f"shared_v{i}"}, f"shared commit {i}")

    conn = db.get_db(tmp_path / "repo-map")
    co_change.build(repo, conn, since="10 years ago")

    # Fetch the co_change row
    row = conn.execute(
        "SELECT shared_commits, degree_a, degree_b FROM co_change WHERE (file_a=? AND file_b=?) OR (file_a=? AND file_b=?)",
        ("a.py", "b.py", "b.py", "a.py"),
    ).fetchone()

    assert row is not None
    shared_commits, degree_a, degree_b = row

    # a.py total commits = 3 (solo) + 3 (shared) = 6
    # b.py total commits = 3 (shared) = 3
    # shared_commits = 3
    assert shared_commits == 3

    # degree_a = 3 / 6 = 0.5
    expected_degree_a = 3 / 6
    # degree_b = 3 / 3 = 1.0
    expected_degree_b = 3 / 3

    assert abs(degree_a - expected_degree_a) < 1e-9, f"Expected degree_a={expected_degree_a}, got {degree_a}"
    assert abs(degree_b - expected_degree_b) < 1e-9, f"Expected degree_b={expected_degree_b}, got {degree_b}"
    assert degree_a != degree_b, "degree_a and degree_b should be different when files have different total_commits"
