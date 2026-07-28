import subprocess
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import db
import manifest_diff


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _init_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t.com")
    _git(repo, "config", "user.name", "t")
    (repo / "a.py").write_text("x = 1\n")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def test_no_cache_forces_full_rebuild(tmp_path):
    repo = _init_repo(tmp_path)
    conn = db.get_db(tmp_path / "repo-map")
    result = manifest_diff.diff(repo, conn)
    assert result["rebuild_required"] is True
    assert result["reason"] == "no_prior_index"


def test_unchanged_repo_reports_no_changes(tmp_path):
    repo = _init_repo(tmp_path)
    conn = db.get_db(tmp_path / "repo-map")
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    conn.execute(
        "INSERT INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)",
        (head_sha,),
    )
    conn.commit()
    result = manifest_diff.diff(repo, conn)
    assert result["rebuild_required"] is False
    assert result["changed"] == []


def test_new_commit_lists_changed_files(tmp_path):
    repo = _init_repo(tmp_path)
    conn = db.get_db(tmp_path / "repo-map")
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    conn.execute(
        "INSERT INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)",
        (head_sha,),
    )
    conn.commit()
    (repo / "b.py").write_text("y = 2\n")
    _git(repo, "add", "b.py")
    _git(repo, "commit", "-q", "-m", "add b")
    result = manifest_diff.diff(repo, conn)
    assert result["rebuild_required"] is False
    assert result["changed"] == ["b.py"]


def test_uncommitted_edit_is_reported_as_changed(tmp_path):
    repo = _init_repo(tmp_path)
    conn = db.get_db(tmp_path / "repo-map")
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    conn.execute(
        "INSERT INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)",
        (head_sha,),
    )
    conn.commit()
    (repo / "a.py").write_text("x = 999\n")
    result = manifest_diff.diff(repo, conn)
    assert "a.py" in result["changed"]


def test_history_rewrite_forces_full_rebuild(tmp_path):
    repo = _init_repo(tmp_path)
    conn = db.get_db(tmp_path / "repo-map")
    conn.execute(
        "INSERT INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)",
        ("0" * 40,),  # SHA that cannot be an ancestor of HEAD
    )
    conn.commit()
    result = manifest_diff.diff(repo, conn)
    assert result["rebuild_required"] is True
    assert result["reason"] == "history_discontinuity"


def test_schema_version_mismatch_forces_full_rebuild(tmp_path):
    repo = _init_repo(tmp_path)
    conn = db.get_db(tmp_path / "repo-map")
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    conn.execute(
        "INSERT INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)",
        (head_sha,),
    )
    # db.get_db() already seeded the current schema_version; overwrite it
    # with a stale value so the mismatch branch (not no_prior_index) fires.
    conn.execute(
        "INSERT OR REPLACE INTO _meta (key, value) VALUES ('schema_version', ?)",
        (str(db.SCHEMA_VERSION - 1),),
    )
    conn.commit()
    result = manifest_diff.diff(repo, conn)
    assert result["rebuild_required"] is True
    assert result["reason"] == "schema_version_mismatch"


def test_corrupted_schema_version_forces_full_rebuild_without_raising(tmp_path):
    repo = _init_repo(tmp_path)
    conn = db.get_db(tmp_path / "repo-map")
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    conn.execute(
        "INSERT INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)",
        (head_sha,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO _meta (key, value) VALUES ('schema_version', ?)",
        ("corrupted",),
    )
    conn.commit()
    result = manifest_diff.diff(repo, conn)
    assert result["rebuild_required"] is True
    assert result["reason"] == "schema_version_mismatch"


def test_symbols_scope_mismatch_forces_full_rebuild(tmp_path):
    """Item 2 (final-fix brief): an index built in one symbols mode
    ('default'/'full') must force a full rebuild when the CALLER requests
    the other mode, riding the same rebuild_required machinery as
    schema_version_mismatch -- this is what stops a later default
    incremental rebuild from silently leaving a --full-symbols index's
    core symbols stale forever."""
    repo = _init_repo(tmp_path)
    conn = db.get_db(tmp_path / "repo-map")
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    conn.execute(
        "INSERT INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)",
        (head_sha,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO _meta (key, value) VALUES ('symbols_scope', ?)",
        ("default",),
    )
    conn.commit()
    result = manifest_diff.diff(repo, conn, "full")
    assert result["rebuild_required"] is True
    assert result["reason"] == "symbols_scope_mismatch"


def test_symbols_scope_match_does_not_force_full_rebuild(tmp_path):
    repo = _init_repo(tmp_path)
    conn = db.get_db(tmp_path / "repo-map")
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    conn.execute(
        "INSERT INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)",
        (head_sha,),
    )
    conn.execute(
        "INSERT OR REPLACE INTO _meta (key, value) VALUES ('symbols_scope', ?)",
        ("full",),
    )
    conn.commit()
    result = manifest_diff.diff(repo, conn, "full")
    assert result["rebuild_required"] is False


def test_symbols_scope_missing_key_treated_as_default(tmp_path):
    """An index with no symbols_scope key at all (predates this feature)
    must not spuriously force a full rebuild the first time this check
    runs against a 'default' request -- only an actual mode SWITCH should."""
    repo = _init_repo(tmp_path)
    conn = db.get_db(tmp_path / "repo-map")
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    conn.execute(
        "INSERT INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)",
        (head_sha,),
    )
    conn.commit()
    result = manifest_diff.diff(repo, conn, "default")
    assert result["rebuild_required"] is False


def test_rename_reports_new_path_not_arrow_garbage(tmp_path):
    repo = _init_repo(tmp_path)
    conn = db.get_db(tmp_path / "repo-map")
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    conn.execute(
        "INSERT INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)",
        (head_sha,),
    )
    conn.commit()
    _git(repo, "mv", "a.py", "b.py")
    result = manifest_diff.diff(repo, conn)
    assert result["rebuild_required"] is False
    assert "b.py" in result["changed"]
    assert not any("->" in f for f in result["changed"])
    assert "a.py -> b.py" not in result["changed"]


def test_untracked_dir_files_listed_individually(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
                    "--allow-empty", "-m", "init"], cwd=repo, check=True)
    conn = db.get_db(tmp_path / "repo-map")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True,
                          text=True, check=True).stdout.strip()
    conn.execute("INSERT OR REPLACE INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)", (head,))
    conn.commit()
    (repo / "new_module").mkdir()
    (repo / "new_module" / "models.py").write_text("x = 1\n")
    result = manifest_diff.diff(repo, conn)
    assert "new_module/models.py" in result["changed"]  # not just "new_module/"
