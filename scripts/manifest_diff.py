"""Cheap incremental change detection: prefer git's own status/diff over
reimplementing stat-cache comparison (offloads the 'racy git' correctness
problem to git's already-hardened implementation)."""
import sqlite3
import subprocess
from pathlib import Path

import db as db_module  # used below for the SCHEMA_VERSION cross-check


def _run_git(repo_root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args], cwd=repo_root, capture_output=True, text=True, check=True
    )
    return result.stdout


def diff(
    repo_root: Path,
    conn: sqlite3.Connection,
    requested_symbols_scope: str | None = None,
) -> dict:
    """`requested_symbols_scope` is the mode ("default"/"full") the CALLER
    is about to build/preview with -- pass it whenever the caller actually
    knows its own mode (query_map.py's `_rebuild`/`_check` always do).
    Left `None` (the default) skips the mode check entirely, which is what
    every pre-Item-2 caller/test that only ever passed 2 positional args
    still gets -- this parameter is purely additive."""
    row = conn.execute(
        "SELECT value FROM _meta WHERE key='last_indexed_commit_sha'"
    ).fetchone()
    if row is None:
        return {"changed": [], "rebuild_required": True, "reason": "no_prior_index"}
    last_sha = row[0]

    version_row = conn.execute(
        "SELECT value FROM _meta WHERE key='schema_version'"
    ).fetchone()
    schema_mismatch = version_row is None
    if not schema_mismatch:
        try:
            schema_mismatch = int(version_row[0]) != db_module.SCHEMA_VERSION
        except (TypeError, ValueError):
            # Corrupted/non-numeric schema_version: treat like a mismatch
            # rather than letting a stale/corrupt index crash the caller.
            schema_mismatch = True
    if schema_mismatch:
        return {"changed": [], "rebuild_required": True, "reason": "schema_version_mismatch"}

    if requested_symbols_scope is not None:
        # Finding 2 (whole-round review): a --full-symbols index decays
        # silently under a later default rebuild (and vice versa) because
        # nothing remembered which mode built the CURRENT symbols table --
        # an incremental rebuild only touches changed_files, so switching
        # modes with no other changes would otherwise be a total no-op,
        # leaving stale (or missing) core symbols indexed forever. Riding
        # the same rebuild_required machinery as schema_version_mismatch
        # forces one clean full rebuild on any mode switch, which --check
        # previews too.
        scope_row = conn.execute(
            "SELECT value FROM _meta WHERE key='symbols_scope'"
        ).fetchone()
        # A missing key (index built before this feature existed, or never
        # rebuilt since) is treated as "default" -- the mode every build
        # used before --full-symbols existed at all -- rather than forcing
        # a spurious full rebuild the first time this check runs.
        stored_scope = scope_row[0] if scope_row is not None else "default"
        if stored_scope != requested_symbols_scope:
            return {"changed": [], "rebuild_required": True, "reason": "symbols_scope_mismatch"}

    ancestor_check = subprocess.run(
        ["git", "merge-base", "--is-ancestor", last_sha, "HEAD"],
        cwd=repo_root, capture_output=True,
    )
    if ancestor_check.returncode != 0:
        return {"changed": [], "rebuild_required": True, "reason": "history_discontinuity"}

    committed = _run_git(repo_root, "diff", "--name-only", last_sha, "HEAD")
    dirty = _run_git(repo_root, "status", "--porcelain=v1", "--untracked-files=all")
    dirty_files = []
    for line in dirty.splitlines():
        if not line.strip():
            continue
        path = line[3:]
        if " -> " in path:
            # Rename/copy entries look like "old_name.py -> new_name.py";
            # the file that actually needs re-indexing is the new path.
            path = path.split(" -> ", 1)[1]
        dirty_files.append(path)
    changed = sorted(set(committed.splitlines()) | set(dirty_files))
    changed = [f for f in changed if f]  # drop empty strings

    return {"changed": changed, "rebuild_required": False, "reason": None}
