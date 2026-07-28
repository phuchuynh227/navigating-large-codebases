"""Aider-style importance ranking, at file granularity: a ref in file A to a
name defined in file B is an edge A->B; damped PageRank over that graph.
Stdlib only, recomputed on every rebuild (cheap once the symbols layer is
scoped), stored in file_rank for the `top` verb and future result ordering."""
import sqlite3

DAMPING = 0.85
ITERATIONS = 20


def build(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM file_rank")
    defs: dict[str, set[str]] = {}
    for name, file in conn.execute("SELECT name, file FROM symbols WHERE kind='def'"):
        defs.setdefault(name, set()).add(file)
    edges: dict[str, dict[str, int]] = {}
    files: set[str] = {f for targets in defs.values() for f in targets}
    for name, file in conn.execute("SELECT name, file FROM symbols WHERE kind='ref'"):
        files.add(file)
        for target in defs.get(name, ()):
            if target != file:
                edges.setdefault(file, {})
                edges[file][target] = edges[file].get(target, 0) + 1
    if not files:
        conn.commit()
        return
    n = len(files)
    rank = {f: 1.0 / n for f in files}
    for _ in range(ITERATIONS):
        new = {f: (1.0 - DAMPING) / n for f in files}
        dangling = sum(rank[f] for f in files if f not in edges)
        for f in files:
            new[f] += DAMPING * dangling / n
        for src, targets in edges.items():
            total_weight = sum(targets.values())
            share = DAMPING * rank[src]
            for dst, weight in targets.items():
                new[dst] += share * (weight / total_weight)
        rank = new
    conn.executemany("INSERT INTO file_rank (path, rank) VALUES (?, ?)", rank.items())
    conn.commit()
