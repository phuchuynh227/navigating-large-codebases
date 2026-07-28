"""Logical coupling / co-change mining, modeled directly on code-maat's
own guardrails (min shared revisions, max changeset size) rather than
inventing new thresholds. Surfaced as its own query — never merged into
structural edges, since this is a probabilistic historical signal, not a
fact (per design spec)."""
import itertools
import sqlite3
import subprocess
from collections import defaultdict
from pathlib import Path

MIN_SHARED_REVS = 3
MAX_CHANGESET_SIZE = 50


def _iter_commits(repo_root: Path, since: str):
    output = subprocess.run(
        ["git", "log", f"--since={since}", "--name-only", "--pretty=format:@@%H"],
        cwd=repo_root, capture_output=True, text=True, check=True,
    ).stdout
    current_files: list[str] = []
    for line in output.splitlines():
        if line.startswith("@@"):
            if current_files:
                yield current_files
            current_files = []
        elif line.strip():
            current_files.append(line.strip())
    if current_files:
        yield current_files


def build(repo_root: Path, conn: sqlite3.Connection, since: str = "18 months ago") -> None:
    conn.execute("DELETE FROM co_change")
    conn.execute("DELETE FROM file_commit_count")

    total_commits: dict[str, int] = defaultdict(int)
    shared: dict[tuple[str, str], int] = defaultdict(int)

    for files in _iter_commits(repo_root, since):
        if len(files) > MAX_CHANGESET_SIZE:
            continue
        for f in files:
            total_commits[f] += 1
        for a, b in itertools.combinations(sorted(set(files)), 2):
            shared[(a, b)] += 1

    for path, count in total_commits.items():
        conn.execute(
            "INSERT INTO file_commit_count (path, total_commits) VALUES (?, ?)",
            (path, count),
        )

    for (a, b), count in shared.items():
        if count < MIN_SHARED_REVS:
            continue
        degree_a = count / total_commits[a] if total_commits[a] else 0.0
        degree_b = count / total_commits[b] if total_commits[b] else 0.0
        conn.execute(
            "INSERT OR REPLACE INTO co_change (file_a, file_b, shared_commits, degree_a, degree_b) VALUES (?, ?, ?, ?, ?)",
            (a, b, count, degree_a, degree_b),
        )
    conn.commit()
