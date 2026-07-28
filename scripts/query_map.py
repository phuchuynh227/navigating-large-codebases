#!/usr/bin/env python3
# scripts/query_map.py
"""On-demand CLI Claude invokes via Bash — the query interface that
replaces Aider's static per-turn injection (per design spec's strongest
correction over the Aider design)."""
import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import db
import manifest_diff
import odoo_module_graph
import odoo_model_graph
import odoo_view_graph
import qweb_templates
import owl_components
import symbol_graph
import co_change
import page_rank
import live_registry_plan
import live_registry_diff


def _marker_prefixes(repo_root: Path, marker: str) -> list[str]:
    """Relative 'dir/' prefixes of every directory strictly below repo_root
    that directly contains an entry (file or directory) named `marker`.
    Shared body for _nested_git_prefixes (marker '.git') and
    _vendored_core_prefixes (marker 'odoo-bin') -- both walk the tree once
    looking for their own marker, skip repo_root itself (a marker sitting
    directly in the analyzed repo's own root is not a vendored boundary),
    and return the same 'dir/' prefix shape."""
    prefixes = []
    for match in repo_root.rglob(marker):
        parent = match.parent
        if parent == repo_root:
            continue
        prefixes.append(str(parent.relative_to(repo_root)) + "/")
    return prefixes


def _nested_git_prefixes(repo_root: Path) -> list[str]:
    """Relative 'dir/' prefixes of every nested git repo strictly below
    repo_root (e.g. an odoo/ core checkout excluded via .git/info/exclude).
    The symbols layer skips these by default: they dominate build time and
    drown query results, while the Odoo layers still index them cheaply."""
    return _marker_prefixes(repo_root, ".git")


def _vendored_core_prefixes(repo_root: Path) -> list[str]:
    """Relative 'dir/' prefixes of every directory strictly below repo_root
    that directly contains a file named 'odoo-bin' -- the marker for an
    Odoo core checkout committed straight into the repo with no nested
    .git of its own (e.g. some real-world repos vendor their odoo/ core
    this way, so _nested_git_prefixes never engages for it). Mirrors
    _nested_git_prefixes' shape and is unioned with it for the symbols
    layer's default scoping: both dominate build time and drown query
    results, while the Odoo layers still index them cheaply."""
    return _marker_prefixes(repo_root, "odoo-bin")


def _prefix_set(repo_root: Path) -> set[str]:
    """Union of nested-git and vendored-core prefixes -- the vendored
    subtrees excluded from the symbols layer by default and walked
    directly into the full-build universe (_full_build_universe below).
    Both consumers need the exact same set within a single rebuild; call
    this once per rebuild and reuse the result rather than re-walking the
    tree twice (each of the two marker rglobs is an O(tree) walk)."""
    return set(_nested_git_prefixes(repo_root) + _vendored_core_prefixes(repo_root))


def _is_vendor_js(rel_path: str) -> bool:
    """F3: vendored/minified third-party JS the symbols layer should skip
    by default even outside a nested-git or vendored-core directory --
    e.g. a bundled bokeh/vis-timeline/mocha file living under an addon's
    own static/ tree, not under core at all. Matches any *.min.js file, or
    a path whose segments contain 'static' AND a 'lib'/'libs' segment
    (segment match, not substring -- 'mystatic/library.js' must not
    match; 'libs' plural is the same vendoring convention, seen live on
    a real repo's vendored static/libs/ third-party JS directory)."""
    if rel_path.endswith(".min.js"):
        return True
    segments = rel_path.split("/")
    return "static" in segments and ("lib" in segments or "libs" in segments)


def _exclude_claude_dir(paths: list[str]) -> list[str]:
    """Drop every path equal to '.claude' or nested under '.claude/' --
    Claude Code's own worktree/session directory, never a real repo file.
    Applied centrally to BOTH sources _rebuild() draws changed_files from
    (the full-build universe walk and the incremental git-status diff) so a
    .claude/worktrees/<name>/ duplicate checkout can never leak into any
    layer, not just symbols."""
    return [p for p in paths if p != ".claude" and not p.startswith(".claude/")]


def _full_build_universe(repo_root: Path, prefixes: set[str] | None = None) -> list[str]:
    """The full-build universe: every file a --full (or first-ever) rebuild
    walks, and what --check's `repo_files` preview must size itself
    against so the two finally agree (Item 1, final-fix brief).

    Deliberately NOT a bare `rglob("*")` -- that walks gitignored junk
    (venvs, filestore dumps, build artifacts) into every layer, which only
    a schema bump + clean rebuild can undo once it's in. Deliberately NOT
    a bare `git ls-files` + untracked union either -- some repos
    track only a thin skeleton in git (90 files) and put their entire
    Odoo core AND all their addons/* OCA checkouts in nested git repos
    excluded via `.git/info/exclude`; a pure ls-files+untracked universe
    would shrink such a repo's index from tens of thousands of files to
    ~90, a catastrophic regression for the Odoo layers (model-inherit
    resolving core, views-of, string_refs into core all depend on those
    subtrees being indexed).

    So the universe is the union of:
      - `git ls-files` (tracked)
      - `git status --porcelain=v1 --untracked-files=all` paths (untracked,
        non-ignored -- git status never reports gitignored paths unless
        `--ignored` is explicitly passed)
      - a direct rglob of every deliberately-indexed vendored subtree:
        every nested-git prefix and every vendored-core (`odoo-bin`
        marker) prefix, unioned (`_prefix_set`) -- exactly the subtrees
        git's own tracked/untracked view can never see, walked directly
        instead
    centrally stripped of `.claude/` (`_exclude_claude_dir`), deduped, and
    filtered down to actual regular files (drops deleted-but-staged paths
    and any directory the prefix rglob happens to touch).
    """
    if prefixes is None:
        prefixes = _prefix_set(repo_root)

    tracked = subprocess.run(
        ["git", "-c", "core.quotepath=false", "ls-files"], cwd=repo_root, capture_output=True, text=True, check=True
    ).stdout.splitlines()

    status_out = subprocess.run(
        ["git", "-c", "core.quotepath=false", "status", "--porcelain=v1", "--untracked-files=all"],
        cwd=repo_root, capture_output=True, text=True, check=True,
    ).stdout
    untracked = []
    for line in status_out.splitlines():
        if not line.strip():
            continue
        path = line[3:]
        if " -> " in path:
            # Rename/copy entries look like "old_name.py -> new_name.py";
            # the file that actually exists on disk is the new path.
            path = path.split(" -> ", 1)[1]
        untracked.append(path)

    vendored = [
        str(p.relative_to(repo_root))
        for prefix in prefixes
        for p in (repo_root / prefix).rglob("*")
        if p.is_file() and ".git" not in p.parts
    ]

    universe = _exclude_claude_dir(sorted(set(tracked) | set(untracked) | set(vendored)))
    return [p for p in universe if (repo_root / p).is_file()]


def _run_build(label: str, build_fn, *args) -> None:
    """Wrap a single Task 3-9 build() call so that an unexpected exception
    at the orchestration level (as opposed to the per-file errors each
    module already isolates internally) fails with which module broke and
    why, rather than an uninformative crash of the whole rebuild."""
    try:
        build_fn(*args)
    except Exception as exc:
        raise RuntimeError(
            f"query_map rebuild: '{label}' build() failed: {exc}"
        ) from exc


def _rebuild(repo_root: Path, force_full: bool = False, full_symbols: bool = False) -> None:
    repo_map_dir = db.get_repo_map_dir(repo_root)
    db_path = repo_map_dir / db.DB_FILENAME
    requested_scope = "full" if full_symbols else "default"

    if db_path.exists() and not db.check_integrity(repo_map_dir):
        # Corrupt sqlite file (truncated/garbage bytes): there is nothing
        # structural to read from it, so skip straight to a full rebuild
        # rather than letting get_db()'s own CREATE TABLE / _meta reads
        # crash on unreadable pages.
        db.delete_db_files(repo_map_dir)
        diff_result = {"changed": [], "rebuild_required": True, "reason": "corrupt_index"}
    else:
        conn = db.get_db(repo_map_dir)
        diff_result = manifest_diff.diff(repo_root, conn, requested_scope)
        if force_full and not diff_result["rebuild_required"]:
            diff_result = {"changed": [], "rebuild_required": True, "reason": "forced_full"}
        if diff_result["rebuild_required"]:
            conn.close()

    # Computed at most once per rebuild (Item 1 note + review Minor #6):
    # the full-rebuild branch needs it for _full_build_universe, and the
    # symbols-scoping step below needs the same set again -- reuse it
    # instead of walking the tree for markers twice. An incremental
    # no-op rebuild (changed_files == []) needs it not at all.
    prefixes: set[str] | None = None

    if diff_result["rebuild_required"]:
        # A full rebuild must start from a genuinely clean slate: delete any
        # existing sqlite file before recreating it (rather than reusing the
        # old one), so:
        #  (a) no stale rows survive for files that no longer exist on disk
        #      -- this function only re-walks the CURRENT full-build
        #      universe below, so a surviving old file's rows for a since-
        #      deleted source file (the common post-rebase case) would
        #      otherwise never get cleaned up; and
        #  (b) a SCHEMA_VERSION bump actually takes effect -- CREATE TABLE
        #      IF NOT EXISTS is a silent no-op against an existing
        #      old-shape table, so only a brand-new file picks up a newly
        #      added column or a freshly-seeded schema_version.
        db.delete_db_files(repo_map_dir)
        conn = db.get_db(repo_map_dir)
        prefixes = _prefix_set(repo_root)
        changed_files = _full_build_universe(repo_root, prefixes)
    else:
        changed_files = _exclude_claude_dir(diff_result["changed"])

    _run_build("odoo_module_graph", odoo_module_graph.build, repo_root, changed_files, conn)
    _run_build("odoo_model_graph", odoo_model_graph.build, repo_root, changed_files, conn)
    _run_build("odoo_view_graph", odoo_view_graph.build, repo_root, changed_files, conn)
    _run_build("qweb_templates", qweb_templates.build, repo_root, changed_files, conn)
    _run_build("owl_components", owl_components.build, repo_root, changed_files, conn)
    if full_symbols:
        symbol_files = changed_files
    elif not changed_files:
        symbol_files = []
    else:
        if prefixes is None:
            prefixes = _prefix_set(repo_root)
        symbol_files = [f for f in changed_files
                        if not any(f.startswith(p) for p in prefixes)
                        and not _is_vendor_js(f)]
    _run_build("symbol_graph", symbol_graph.build, repo_root, symbol_files, conn)
    # co_change has a DIFFERENT signature (repo_root, conn, since=...) — it
    # has no changed_files param because it fully recomputes from git log
    # on every call rather than tracking incremental changes.
    _run_build("co_change", co_change.build, repo_root, conn)
    _run_build("page_rank", page_rank.build, conn)

    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo_root, capture_output=True, text=True
    ).stdout.strip()
    conn.execute(
        "INSERT OR REPLACE INTO _meta (key, value) VALUES ('last_indexed_commit_sha', ?)",
        (head_sha,),
    )
    # Item 2 (final-fix brief): remember which mode built the CURRENT
    # symbols table so a later rebuild requesting the other mode is
    # detected as a mismatch (manifest_diff.diff) instead of silently
    # decaying -- an incremental rebuild only touches changed_files, so
    # without this a mode switch with no other file changes would be a
    # total no-op that never re-scopes anything.
    conn.execute(
        "INSERT OR REPLACE INTO _meta (key, value) VALUES ('symbols_scope', ?)",
        (requested_scope,),
    )
    conn.commit()
    print(json.dumps({"status": "ok", "files_processed": len(changed_files)}))


def _check(repo_root: Path, full_symbols: bool = False) -> None:
    """Read-only rebuild preview: never creates the repo-map dir, the db
    file, or mutates anything -- this is what makes SKILL.md's
    confirm-before-expensive-build contract actually implementable.
    `repo_files` costs a real tree walk (the same _full_build_universe a
    full rebuild itself pays for -- Item 1, final-fix brief), so "cheap"
    here means "never writes", not "instant" on a huge repo.

    On a non-git directory (or one that vanished/isn't a directory at
    all), this still emits exactly one JSON object -- an `{"error": ...}`
    shape -- and exits non-zero, rather than crashing on an uncaught
    CalledProcessError/NotADirectoryError/FileNotFoundError from the git
    subprocess calls underneath (Item 3, final-fix brief)."""
    import sqlite3
    try:
        repo_map_dir = db.get_repo_map_dir(repo_root)
        db_path = repo_map_dir / db.DB_FILENAME
        repo_files = len(_full_build_universe(repo_root))

        def _report(rebuild, reason, changed_count):
            print(json.dumps({"rebuild": rebuild, "reason": reason,
                              "changed_count": changed_count, "repo_files": repo_files}))

        if not db_path.exists():
            _report("full", "no_prior_index", None)
            return
        if not db.check_integrity(repo_map_dir):
            _report("full", "corrupt_index", None)
            return
        # immutable=1 prevents SQLite from creating -wal/-shm sidecars on read:
        # --check must create nothing; trade-off is that concurrent rebuilds may
        # read a stale snapshot (hard errors are caught and degrade to unreadable_index).
        conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
        requested_scope = "full" if full_symbols else "default"
        try:
            try:
                diff_result = manifest_diff.diff(repo_root, conn, requested_scope)
            except sqlite3.OperationalError:
                _report("full", "unreadable_index", None)
                return
        finally:
            conn.close()
        if diff_result["rebuild_required"]:
            _report("full", diff_result["reason"], None)
        else:
            changed = _exclude_claude_dir(diff_result["changed"])
            if changed:
                _report("incremental", None, len(changed))
            else:
                _report("none", None, 0)
    except (subprocess.CalledProcessError, NotADirectoryError, FileNotFoundError):
        print(json.dumps({"error": f"not a git repository: {repo_root}"}))
        sys.exit(1)


def _module_impact(repo_root: Path, module: str, transitive: bool = False) -> None:
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    rows = conn.execute("SELECT name, depends FROM modules").fetchall()
    reverse: dict[str, list[str]] = {}
    for name, depends_json in rows:
        for dep in json.loads(depends_json):
            reverse.setdefault(dep, []).append(name)
    direct = sorted(reverse.get(module, []))
    out = {"module": module, "depended_on_by": direct}
    if transitive:
        seen = set(direct)
        queue = list(direct)
        while queue:
            current = queue.pop(0)
            for nxt in reverse.get(current, []):
                if nxt not in seen and nxt != module:
                    seen.add(nxt)
                    queue.append(nxt)
        out["transitive"] = sorted(seen - set(direct))
    print(json.dumps(out))


def _co_changed_with(repo_root: Path, file_path: str) -> None:
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    rows = conn.execute(
        "SELECT file_a, file_b, degree_a, degree_b FROM co_change WHERE file_a=? OR file_b=?",
        (file_path, file_path),
    ).fetchall()
    results = []
    for a, b, degree_a, degree_b in rows:
        other = b if a == file_path else a
        degree = degree_a if a == file_path else degree_b
        results.append({"file": other, "co_change_rate": round(degree, 2)})
    results.sort(key=lambda r: -r["co_change_rate"])
    print(json.dumps({"file": file_path, "co_changed_with": results}))


def _model_inherit(repo_root: Path, model: str) -> None:
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    rows = conn.execute(
        "SELECT file, kind FROM models WHERE model_name=? ORDER BY file", (model,)
    ).fetchall()
    out = {"model": model, "defined_in": [], "extended_by": [], "delegated_by": []}
    kind_key = {"name": "defined_in", "inherit": "extended_by", "inherits": "delegated_by"}
    for file, kind in rows:
        key = kind_key.get(kind)
        if key:
            out[key].append(file)
    print(json.dumps(out))


def _views_of(repo_root: Path, model: str) -> None:
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    rows = conn.execute(
        "SELECT xml_id, file, inherit_id FROM views WHERE model=? ORDER BY xml_id", (model,)
    ).fetchall()
    print(json.dumps({"model": model, "views": [
        {"xml_id": x, "file": f, "inherit_id": i} for x, f, i in rows
    ]}))


def _view_inherit(repo_root: Path, xml_id: str) -> None:
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    defs = conn.execute(
        "SELECT file, model, inherit_id FROM views WHERE xml_id=? ORDER BY file", (xml_id,)
    ).fetchall()
    children = conn.execute(
        "SELECT xml_id, file FROM views WHERE inherit_id=? ORDER BY xml_id", (xml_id,)
    ).fetchall()
    print(json.dumps({
        "xml_id": xml_id,
        "definitions": [{"file": f, "model": m, "inherit_id": i} for f, m, i in defs],
        "inherited_by": [{"xml_id": x, "file": f} for x, f in children],
    }))


def _field_views(repo_root: Path, field_name: str, model: str | None = None) -> None:
    """The precise "adjusting field X affects which views?" impact question:
    every view whose arch references `field_name` (view_fields, populated by
    odoo_view_graph.build()'s own arch walk), joined with `views` on their
    shared (xml_id, file) key for that view's model/inherit_id, optionally
    filtered to one model.

    Read-only connection (mode=ro&immutable=1, same URI style as `--check`/
    `explorer` above) rather than the sibling query verbs' db.get_db() --
    this verb only ever SELECTs, and must never create the repo-map dir or
    sqlite file as a side effect of a query. If no index exists yet, this
    degrades to an empty result rather than erroring (there is nothing to
    rebuild-then-retry here, unlike `explorer`'s hard requirement on a
    pre-existing index)."""
    import sqlite3
    repo_map_dir = db.get_repo_map_dir(repo_root)
    db_path = repo_map_dir / db.DB_FILENAME
    rows = []
    if db_path.exists():
        conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
        try:
            sql = (
                "SELECT vf.xml_id, vf.file, v.model, v.inherit_id "
                "FROM view_fields vf JOIN views v ON v.xml_id = vf.xml_id AND v.file = vf.file "
                "WHERE vf.field_name = ?"
            )
            params: list = [field_name]
            if model:
                sql += " AND v.model = ?"
                params.append(model)
            sql += " ORDER BY vf.xml_id, vf.file"
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
    views = [{"xml_id": x, "file": f, "model": m, "inherit_id": i} for x, f, m, i in rows]
    print(json.dumps({"field_name": field_name, "views": views, "total": len(views)}))


def _model_relations(repo_root: Path, model: str) -> None:
    """Model-to-model DATA relations (Many2one/One2many/Many2many),
    invisible to a generic syntax tool the same way _name/_inherit is
    (the comodel is a string, not an import): `links_to` = this model's
    own relation fields (rows where model=X), `linked_from` = every
    OTHER model's field that points AT this one (rows where comodel=X).

    Read-only connection (mode=ro&immutable=1, same URI style as
    `field-views`/`--check`) rather than the sibling verbs' db.get_db()
    -- this only ever SELECTs, and must never create the repo-map dir or
    sqlite file as a side effect of a query. No prior index degrades to
    empty results, matching `field-views` (there is nothing to
    rebuild-then-retry here, unlike `explorer`'s hard requirement on a
    pre-existing index)."""
    import sqlite3
    repo_map_dir = db.get_repo_map_dir(repo_root)
    db_path = repo_map_dir / db.DB_FILENAME
    links_to_rows = []
    linked_from_rows = []
    if db_path.exists():
        conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
        try:
            links_to_rows = conn.execute(
                "SELECT field_name, kind, comodel, file FROM model_relations "
                "WHERE model = ? ORDER BY comodel, field_name, file",
                (model,),
            ).fetchall()
            linked_from_rows = conn.execute(
                "SELECT model, field_name, kind, file FROM model_relations "
                "WHERE comodel = ? ORDER BY model, field_name, file",
                (model,),
            ).fetchall()
        finally:
            conn.close()
    links_to = [{"field_name": f, "kind": k, "comodel": c, "file": file}
                for f, k, c, file in links_to_rows]
    linked_from = [{"model": m, "field_name": f, "kind": k, "file": file}
                   for m, f, k, file in linked_from_rows]
    print(json.dumps({
        "model": model,
        "links_to": links_to,
        "linked_from": linked_from,
        "totals": {"links_to": len(links_to), "linked_from": len(linked_from)},
    }))


def _template_graph(repo_root: Path, name: str) -> None:
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    defs = conn.execute(
        "SELECT file, is_base FROM qweb_template WHERE name=? ORDER BY file", (name,)
    ).fetchall()
    referenced_by = conn.execute(
        "SELECT from_file, ref_kind FROM qweb_edge WHERE target_name=? ORDER BY from_file", (name,)
    ).fetchall()
    def_files = [f for f, _ in defs]
    outgoing = []
    if def_files:
        placeholders = ",".join("?" * len(def_files))
        outgoing = conn.execute(
            f"SELECT from_file, ref_kind, target_name FROM qweb_edge "
            f"WHERE from_file IN ({placeholders}) ORDER BY target_name",
            def_files,
        ).fetchall()
    used_by = conn.execute(
        "SELECT name, file FROM owl_component WHERE template_name=? ORDER BY name", (name,)
    ).fetchall()
    print(json.dumps({
        "template": name,
        "defined_in": [{"file": f, "is_base": bool(b)} for f, b in defs],
        "referenced_by": [{"from_file": f, "ref_kind": k} for f, k in referenced_by],
        "outgoing_refs": [{"from_file": f, "ref_kind": k, "target_name": t} for f, k, t in outgoing],
        "used_by_components": [{"name": n, "file": f} for n, f in used_by],
    }))


def _registry(repo_root: Path, term: str) -> None:
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    entries = conn.execute(
        "SELECT category, key, file, symbol FROM registry_entry "
        "WHERE key=? OR symbol=? ORDER BY category, key",
        (term, term),
    ).fetchall()
    components = {}
    for _, _, _, symbol in entries:
        if symbol and symbol not in components:
            comp = conn.execute(
                "SELECT file, template_name FROM owl_component WHERE name=? ORDER BY file",
                (symbol,),
            ).fetchall()
            subs = conn.execute(
                "SELECT DISTINCT subcomponent FROM owl_subcomponent WHERE component=? ORDER BY subcomponent",
                (symbol,),
            ).fetchall()
            if comp or subs:
                components[symbol] = {
                    "defined_in": [{"file": f, "template_name": t} for f, t in comp],
                    "subcomponents": [s for (s,) in subs],
                }
    print(json.dumps({
        "term": term,
        "entries": [{"category": c, "key": k, "file": f, "symbol": s} for c, k, f, s in entries],
        "components": components,
    }))


def _like_prefix(prefix: str) -> str:
    """LIKE-escape a literal path prefix: % and _ (and \\ itself) are
    escaped -- % and _ are wildcards in SQL LIKE, and Odoo paths are full
    of underscores."""
    escaped = prefix.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
    return escaped + "%"


def _like_contains(term: str) -> str:
    """LIKE-escape a literal SUBSTRING search term for a "contains" match
    (`%<term>%`) -- same escaping as _like_prefix (Odoo model/field names
    are underscore-heavy), just wrapped on both sides instead of suffixed
    once. Shares _prefix_clause's own `LIKE ? ESCAPE '\\'` SQL fragment --
    that fragment doesn't care whether the escaped param is a prefix or a
    contains pattern."""
    escaped = term.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
    return f"%{escaped}%"


def _prefix_clause(column: str) -> str:
    """The `column LIKE ? ESCAPE '\\'` fragment for a case-sensitive
    path-prefix filter, shared by every site that filters by path_prefix
    (_symbol_rows, _callers, _top) so the ESCAPE clause -- required for
    _like_prefix's own escaping to actually take effect -- exists in
    exactly one place. Callers prepend their own ' AND '/' WHERE '. Also
    reused as-is by _search_models/_search_fields below with a
    _like_contains(...) param instead of a _like_prefix(...) one -- the
    fragment itself doesn't care which escaping helper produced its param."""
    return f"{column} LIKE ? ESCAPE '\\'"


def _search_models(repo_root: Path, query: str, limit: int = 20) -> None:
    """Case-insensitive SUBSTRING search over model names already known to
    the index (models.model_name) -- resolves a business-language guess
    ("ngay sinh") to the exact technical name (e.g. "hr.employee") that
    model-inherit/views-of/model-relations actually require (they all
    match model_name= by exact equality, with no fuzzy fallback of their
    own -- confirmed by reading each of them directly). Meant to be called
    FIRST, before any of those, whenever the caller isn't already certain
    of the exact name.

    Read-only connection (mode=ro&immutable=1, same URI style as
    field-views/model-relations) -- this only ever SELECTs, and must never
    create the repo-map dir or sqlite file as a side effect of a query. No
    prior index degrades to an empty result rather than erroring, same
    convention as field-views/model-relations."""
    import sqlite3
    repo_map_dir = db.get_repo_map_dir(repo_root)
    db_path = repo_map_dir / db.DB_FILENAME
    all_matches: list[str] = []
    if db_path.exists():
        conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
        try:
            sql = (
                f"SELECT DISTINCT model_name FROM models WHERE {_prefix_clause('model_name')} "
                "ORDER BY model_name"
            )
            rows = conn.execute(sql, (_like_contains(query),)).fetchall()
            all_matches = [m for (m,) in rows]
        finally:
            conn.close()
    shown = all_matches[:limit] if limit else all_matches
    print(json.dumps({
        "query": query, "total": len(all_matches), "shown": len(shown), "matches": shown,
    }))


def _search_fields(repo_root: Path, query: str, model: str | None = None, limit: int = 20) -> None:
    """Case-insensitive SUBSTRING search over field names already known to
    the index -- resolves a business-language guess ("truong ngay sinh")
    to the exact technical name (e.g. "date_of_birth") that field-views
    actually requires (exact equality, no fuzzy fallback of its own).
    Meant to be called FIRST, before field-views, whenever the caller
    isn't already certain of the exact name.

    Scans the UNION of every table that records a field name --
    view_fields.field_name (view arch references), field_wiring.field_name
    (compute=/inverse=/related=/@api.depends() wiring), and
    model_relations.field_name (relation fields) -- there is no single
    "every field on every model" table (only relation fields, view-
    referenced fields, and wired fields are ever captured; a plain
    Char/Boolean/Integer field with no view reference and no wiring is
    invisible here too, the same blind spot the exact-match verbs already
    have).

    --model narrows results to that one model where the table structure
    actually allows it: view_fields via a join to views.model, and
    model_relations directly. field_wiring has no model column at all
    (only file/field_name/kind/target), so its own rows are only ever
    included in the UNSCOPED (no --model) search -- narrowing by model
    would require guessing from file path alone, which this deliberately
    does not do.

    Read-only connection (mode=ro&immutable=1), degrades to empty on no
    index -- same convention as field-views/model-relations/search-models."""
    import sqlite3
    repo_map_dir = db.get_repo_map_dir(repo_root)
    db_path = repo_map_dir / db.DB_FILENAME
    all_matches: set[str] = set()
    if db_path.exists():
        conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
        try:
            like_term = _like_contains(query)
            if model:
                vf_sql = (
                    "SELECT DISTINCT vf.field_name FROM view_fields vf "
                    "JOIN views v ON v.xml_id = vf.xml_id AND v.file = vf.file "
                    f"WHERE {_prefix_clause('vf.field_name')} AND v.model = ?"
                )
                all_matches.update(f for (f,) in conn.execute(vf_sql, (like_term, model)).fetchall())
                mr_sql = (
                    "SELECT DISTINCT field_name FROM model_relations "
                    f"WHERE {_prefix_clause('field_name')} AND model = ?"
                )
                all_matches.update(f for (f,) in conn.execute(mr_sql, (like_term, model)).fetchall())
            else:
                for table in ("view_fields", "field_wiring", "model_relations"):
                    sql = f"SELECT DISTINCT field_name FROM {table} WHERE {_prefix_clause('field_name')}"
                    all_matches.update(f for (f,) in conn.execute(sql, (like_term,)).fetchall())
        finally:
            conn.close()
    sorted_matches = sorted(all_matches)
    shown = sorted_matches[:limit] if limit else sorted_matches
    print(json.dumps({
        "query": query, "model": model, "total": len(sorted_matches), "shown": len(shown),
        "matches": shown,
    }))


def _symbol_rows(repo_root: Path, symbol: str, kind: str, limit: int, path_prefix: str | None):
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    where = "name=? AND kind=?"
    params: list = [symbol, kind]
    if path_prefix:
        where += " AND " + _prefix_clause("file")
        params.append(_like_prefix(path_prefix))
    total = conn.execute(f"SELECT COUNT(*) FROM symbols WHERE {where}", params).fetchone()[0]
    sql = f"SELECT file, line FROM symbols WHERE {where} ORDER BY file, line"
    if limit:
        sql += f" LIMIT {int(limit)}"
    rows = conn.execute(sql, params).fetchall()
    return conn, total, rows


def _callers(repo_root: Path, symbol: str, limit: int = 50, path_prefix: str | None = None) -> None:
    conn, total, rows = _symbol_rows(repo_root, symbol, "ref", limit, path_prefix)
    where = "target=?"
    params: list = [symbol]
    if path_prefix:
        where += " AND " + _prefix_clause("file")
        params.append(_like_prefix(path_prefix))
    sr_total = conn.execute(f"SELECT COUNT(*) FROM field_wiring WHERE {where}", params).fetchone()[0]
    sr_sql = f"SELECT file, field_name, kind FROM field_wiring WHERE {where} ORDER BY file"
    if limit:
        sr_sql += f" LIMIT {int(limit)}"
    sr_rows = conn.execute(sr_sql, params).fetchall()
    print(json.dumps({
        "symbol": symbol, "total": total, "shown": len(rows),
        "callers": [{"file": f, "line": l} for f, l in rows],
        "string_refs": {"total": sr_total,
                        "entries": [{"file": f, "field_name": n, "kind": k} for f, n, k in sr_rows]},
    }))


def _defs(repo_root: Path, symbol: str, limit: int = 50, path_prefix: str | None = None) -> None:
    conn, total, rows = _symbol_rows(repo_root, symbol, "def", limit, path_prefix)
    print(json.dumps({"symbol": symbol, "total": total, "shown": len(rows),
                      "defs": [{"file": f, "line": l} for f, l in rows]}))


def _top(repo_root: Path, n: int = 20, path_prefix: str | None = None) -> None:
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    sql = "SELECT path, rank FROM file_rank"
    params: list = []
    if path_prefix:
        sql += " WHERE " + _prefix_clause("path")
        params.append(_like_prefix(path_prefix))
    sql += " ORDER BY rank DESC, path LIMIT ?"
    params.append(int(n))
    rows = conn.execute(sql, params).fetchall()
    print(json.dumps({"top": [{"path": p, "rank": round(r, 6)} for p, r in rows]}))


def _serialize_payload(payload: dict) -> str:
    """`json.dumps` the explorer's embedded-data payload, then escape every
    `</` so an indexed path/name that happens to contain a literal
    "</script>"-shaped substring can never break out of the template's own
    <script> tag (a repo file or symbol name is attacker-ish input as far
    as this HTML page is concerned -- see SKILL.md's own warnings about
    trusting index content without reading the file)."""
    return json.dumps(payload).replace("</", "<\\/")


def _explorer(repo_root: Path, out_path: Path | None = None) -> None:
    """Task 15: render the SQLite index into one self-contained HTML file
    (scripts/explorer_template.html with its `/*__DATA__*/null` placeholder
    swapped for the real payload) -- the visual demo of the skill. Strictly
    read-only against the index: same `mode=ro&immutable=1` URI `_check`
    uses, so no sidecar (-wal/-shm) is ever created and the sqlite file's
    own mtime never changes, even though this writes a brand-new file
    (explorer.html) elsewhere in the same repo-map dir."""
    import sqlite3

    repo_map_dir = db.get_repo_map_dir(repo_root)
    db_path = repo_map_dir / db.DB_FILENAME
    if not db_path.exists():
        print(json.dumps({"error": "no index — run rebuild first"}))
        sys.exit(1)

    # Computed straight from the repo, not the db -- a read-only tree walk,
    # same helpers the symbols-scoping filter itself uses (Task 14). Needed
    # below (inside the conn block) to filter `model_relations`, so it's
    # computed before the connection opens rather than after, unlike
    # `excluded_prefixes` itself which has no db dependency either way.
    excluded_prefixes = sorted(_prefix_set(repo_root))

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro&immutable=1", uri=True)
        try:
            meta_rows = dict(conn.execute("SELECT key, value FROM _meta").fetchall())

            modules = [
                {"name": n, "path": p, "deps": json.loads(d) if d else []}
                for n, p, d in conn.execute(
                    "SELECT name, path, depends FROM modules ORDER BY name"
                ).fetchall()
            ]
            models = [
                {"model": m, "file": f, "kind": k}
                for m, f, k in conn.execute(
                    "SELECT model_name, file, kind FROM models ORDER BY model_name, file, kind"
                ).fetchall()
            ]
            # 4-element arrays, not dicts -- compactness (this is embedded
            # in multi-MB HTML). Rows under an excluded core prefix
            # (`excluded_prefixes`, the same nested-git/vendored-core set
            # the symbols layer scopes by default) are dropped: core
            # models' own internal relations are noise for the UI, while a
            # custom file's relations -- including fields a custom
            # `_inherit` adds onto a CORE model -- are exactly what the UI
            # wants, and survive because it's the FILE that's excluded,
            # not the model name.
            model_relations = [
                [m, f, k, c]
                for m, f, k, c, file in conn.execute(
                    "SELECT model, field_name, kind, comodel, file FROM model_relations "
                    "ORDER BY model, field_name, comodel"
                ).fetchall()
                if not any(file.startswith(p) for p in excluded_prefixes)
            ]
            # Group each view under the module whose path is the LONGEST
            # prefix of the view's file (module directories can nest --
            # e.g. a sub-addon checked out inside a parent module's own
            # tree -- so the immediate containing module must win over an
            # ancestor). Walking a file's own directory prefixes from
            # deepest to shallowest finds that longest match in O(depth)
            # per view rather than a modules x views nested scan; a view
            # whose file matches no module path at all (rare) is dropped.
            # Rows are pulled pre-sorted (xml_id, then model as tie-break)
            # so each module's bucket is already in the required order by
            # construction, and the final dict walks `modules` (itself
            # name-sorted) so both dict levels are deterministic.
            module_by_path = {m["path"]: m["name"] for m in modules}
            views_by_module: dict[str, list] = {}
            for xml_id, file, model, inherit_id in conn.execute(
                "SELECT xml_id, file, model, inherit_id FROM views ORDER BY xml_id, model"
            ).fetchall():
                parts = file.split("/")
                owner = None
                for i in range(len(parts) - 1, 0, -1):
                    candidate = "/".join(parts[:i])
                    if candidate in module_by_path:
                        owner = module_by_path[candidate]
                        break
                if owner is None:
                    continue
                views_by_module.setdefault(owner, []).append(
                    [xml_id, model or "", inherit_id or ""]
                )
            views = {
                m["name"]: views_by_module[m["name"]]
                for m in modules if m["name"] in views_by_module
            }
            symbols = [
                {"name": n, "file": f, "line": l, "kind": k}
                for n, f, l, k in conn.execute(
                    "SELECT name, file, line, kind FROM symbols ORDER BY name, file, line"
                ).fetchall()
            ]
            field_wiring = [
                {"file": f, "field_name": n, "kind": k, "target": t}
                for f, n, k, t in conn.execute(
                    "SELECT file, field_name, kind, target FROM field_wiring ORDER BY file, field_name"
                ).fetchall()
            ]
            file_rank = [
                {"path": p, "rank": r}
                for p, r in conn.execute(
                    "SELECT path, rank FROM file_rank ORDER BY rank DESC, path"
                ).fetchall()
            ]
            co_change = [
                {"file_a": a, "file_b": b, "shared_commits": s, "degree_a": da, "degree_b": db_}
                for a, b, s, da, db_ in conn.execute(
                    "SELECT file_a, file_b, shared_commits, degree_a, degree_b FROM co_change ORDER BY file_a, file_b"
                ).fetchall()
            ]
            counts = {
                table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("modules", "models", "views", "symbols", "field_wiring", "file_rank", "co_change")
            }
        finally:
            conn.close()
    except sqlite3.Error as e:
        print(json.dumps({"error": f"unreadable index: {str(e)}"}))
        sys.exit(1)

    meta = {
        "repo": str(repo_root),
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "head_sha": meta_rows.get("last_indexed_commit_sha", ""),
        "schema_version": int(meta_rows.get("schema_version", 0)),
        "counts": counts,
    }
    payload = {
        "meta": meta,
        "modules": modules,
        "excluded_prefixes": excluded_prefixes,
        "models": models,
        "model_relations": model_relations,
        "views": views,
        "symbols": symbols,
        "field_wiring": field_wiring,
        "file_rank": file_rank,
        "co_change": co_change,
    }
    serialized = _serialize_payload(payload)

    template_path = Path(__file__).parent / "explorer_template.html"
    template_text = template_path.read_text()
    placeholder = "/*__DATA__*/null"
    if placeholder not in template_text:
        raise RuntimeError(
            f"explorer_template.html is missing the {placeholder!r} injection point"
        )
    html = template_text.replace(placeholder, serialized, 1)

    # Task 16: vendored Three.js + OrbitControls (r147 UMD builds, already
    # in the repo under scripts/vendor/ -- never fetched at build or view
    # time) get swapped in verbatim at their own placeholders, same
    # replace-once-by-construction discipline as the DATA payload above.
    # Nothing here needs the DATA payload's `</script`-escaping: these are
    # trusted static vendor files, not attacker-ish repo-derived content.
    vendor_dir = Path(__file__).parent / "vendor"
    for vendor_placeholder, vendor_filename in (
        ("/*__THREE__*/", "three.min.js"),
        ("/*__ORBIT__*/", "OrbitControls.js"),
    ):
        if vendor_placeholder not in html:
            raise RuntimeError(
                f"explorer_template.html is missing the {vendor_placeholder!r} injection point"
            )
        vendor_text = (vendor_dir / vendor_filename).read_text()
        html = html.replace(vendor_placeholder, vendor_text, 1)

    if out_path is None:
        out_path = repo_map_dir / "explorer.html"
    else:
        out_path = Path(out_path).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html)

    print(json.dumps({
        "explorer": str(out_path),
        "bytes": out_path.stat().st_size,
        "modules": len(modules),
        "models": len(models),
        "symbols": len(symbols),
    }))


def _live_plan(repo_root: Path, instance_map: Path) -> None:
    """Layer 4, step 1: emit the read-only search_read calls needed to
    cross-check the static graph against a live Odoo registry. This script
    cannot itself call the user's configured Odoo MCP tool (only Claude's
    own tool-calling loop can) -- Claude is expected to run each call in the
    printed plan via that MCP tool, save the results to a JSON file shaped
    like {"model_name": [...]}, then pass that file to `live-diff`."""
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    plan = live_registry_plan.build_query_plan(conn, instance_map, repo_root)
    if plan is None:
        print(json.dumps({
            "status": "no_instance_configured",
            "message": (
                f"No live Odoo instance is configured for this repo in {instance_map}. "
                "Add an entry mapping this repo's resolved path to a \"host:port\" string "
                "before running live-plan again."
            ),
        }))
        return
    print(json.dumps(plan))


def _live_diff(repo_root: Path, results_path: Path) -> None:
    """Layer 4, step 2: diff the static module-dependency graph against the
    live results Claude already fetched (via the MCP tool) for the calls
    `live-plan` printed, saved as JSON at results_path."""
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    results = json.loads(results_path.read_text())
    report = live_registry_diff.diff_report(conn, results)
    print(json.dumps(report))


def _architecture_skeleton(repo_root: Path) -> None:
    """Emit a MARKDOWN scaffold (not JSON; the one deliberate exception, it's
    a document template) computed from the index with: title, an index-stats
    table, top-10 dependency hubs (module + dependent count), top-10
    most-extended models (model + kind='inherit' file count), modules grouped
    by top-level path prefix, and <!-- prose: ... --> placeholders for Claude
    to fill."""
    conn = db.get_db(db.get_repo_map_dir(repo_root))
    counts = {}
    for table in ("modules", "models", "views", "qweb_template", "owl_component",
                  "registry_entry", "symbols", "co_change"):
        counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    rows = conn.execute("SELECT name, depends FROM modules").fetchall()
    reverse: dict[str, int] = {}
    for name, depends_json in rows:
        for dep in json.loads(depends_json):
            reverse[dep] = reverse.get(dep, 0) + 1
    known = {name for name, _ in rows}
    hubs = sorted(((n, c) for n, c in reverse.items() if n in known),
                  key=lambda x: (-x[1], x[0]))[:10]
    extended = conn.execute(
        "SELECT model_name, COUNT(*) c FROM models WHERE kind='inherit' "
        "GROUP BY model_name ORDER BY c DESC, model_name LIMIT 10").fetchall()
    groups: dict[str, int] = {}
    for _, path in conn.execute("SELECT name, path FROM modules").fetchall():
        parts = str(path).split("/") if path else []
        prefix = "/".join(parts[:-1]) or "(root)"
        groups[prefix] = groups.get(prefix, 0) + 1

    lines = ["# Architecture map", "",
             "<!-- prose: one-paragraph summary of what this system does -->", "",
             "## Index stats", "", "| table | rows |", "|---|---|"]
    lines += [f"| {t} | {c} |" for t, c in counts.items()]
    lines += ["", "## Module groups", ""]
    lines += [f"- {prefix}: {n} modules" for prefix, n in sorted(groups.items())]
    lines += ["", "## Dependency hubs (most depended-on)", "", "| module | dependents |", "|---|---|"]
    lines += [f"| {n} | {c} |" for n, c in hubs]
    lines += ["", "<!-- prose: what each hub is responsible for -->", "",
              "## Most-extended models", "", "| model | extension files |", "|---|---|"]
    lines += [f"| {m} | {c} |" for m, c in extended]
    lines += ["", "<!-- prose: which extensions matter and why -->", ""]
    print("\n".join(lines))


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    def _add_repo_arg(subparser: argparse.ArgumentParser) -> None:
        # NOTE: --repo is added to each subparser (not the top-level
        # parser) so that it can be passed *after* the subcommand name,
        # e.g. `query_map.py rebuild --repo /path`. argparse's subparsers
        # action consumes all remaining tokens once the subcommand is
        # matched and hands them to the subparser alone — an argument
        # defined only on the top-level parser is unreachable once a
        # subcommand token appears before it on the command line.
        subparser.add_argument("--repo", required=True, type=Path)

    rebuild_p = subparsers.add_parser("rebuild")
    _add_repo_arg(rebuild_p)
    rebuild_p.add_argument("--check", action="store_true")
    rebuild_p.add_argument("--full", action="store_true")
    rebuild_p.add_argument("--full-symbols", action="store_true")

    module_impact_p = subparsers.add_parser("module-impact")
    _add_repo_arg(module_impact_p)
    module_impact_p.add_argument("module")
    module_impact_p.add_argument("--transitive", action="store_true")

    co_changed_p = subparsers.add_parser("co-changed-with")
    _add_repo_arg(co_changed_p)
    co_changed_p.add_argument("file_path")

    model_inherit_p = subparsers.add_parser("model-inherit")
    _add_repo_arg(model_inherit_p)
    model_inherit_p.add_argument("model")

    views_of_p = subparsers.add_parser("views-of")
    _add_repo_arg(views_of_p)
    views_of_p.add_argument("model")

    view_inherit_p = subparsers.add_parser("view-inherit")
    _add_repo_arg(view_inherit_p)
    view_inherit_p.add_argument("xml_id")

    field_views_p = subparsers.add_parser("field-views")
    _add_repo_arg(field_views_p)
    field_views_p.add_argument("field_name")
    field_views_p.add_argument("--model", default=None)

    model_relations_p = subparsers.add_parser("model-relations")
    _add_repo_arg(model_relations_p)
    model_relations_p.add_argument("model")

    search_models_p = subparsers.add_parser("search-models")
    _add_repo_arg(search_models_p)
    search_models_p.add_argument("query")
    search_models_p.add_argument("--limit", type=int, default=20)

    search_fields_p = subparsers.add_parser("search-fields")
    _add_repo_arg(search_fields_p)
    search_fields_p.add_argument("query")
    search_fields_p.add_argument("--model", default=None)
    search_fields_p.add_argument("--limit", type=int, default=20)

    template_graph_p = subparsers.add_parser("template-graph")
    _add_repo_arg(template_graph_p)
    template_graph_p.add_argument("name")

    registry_p = subparsers.add_parser("registry")
    _add_repo_arg(registry_p)
    registry_p.add_argument("term")

    callers_p = subparsers.add_parser("callers")
    _add_repo_arg(callers_p)
    callers_p.add_argument("symbol")
    callers_p.add_argument("--limit", type=int, default=50)
    callers_p.add_argument("--path-prefix", default=None)

    defs_p = subparsers.add_parser("defs")
    _add_repo_arg(defs_p)
    defs_p.add_argument("symbol")
    defs_p.add_argument("--limit", type=int, default=50)
    defs_p.add_argument("--path-prefix", default=None)

    live_plan_p = subparsers.add_parser("live-plan")
    _add_repo_arg(live_plan_p)
    live_plan_p.add_argument("--instance-map", required=True, type=Path)

    live_diff_p = subparsers.add_parser("live-diff")
    _add_repo_arg(live_diff_p)
    live_diff_p.add_argument("--results", required=True, type=Path)

    architecture_skeleton_p = subparsers.add_parser("architecture-skeleton")
    _add_repo_arg(architecture_skeleton_p)

    top_p = subparsers.add_parser("top")
    _add_repo_arg(top_p)
    top_p.add_argument("-n", type=int, default=20)
    top_p.add_argument("--path-prefix", default=None)

    explorer_p = subparsers.add_parser("explorer")
    _add_repo_arg(explorer_p)
    explorer_p.add_argument("-o", "--out", type=Path, default=None)

    args = parser.parse_args()
    repo_root = args.repo.resolve()

    if args.command == "rebuild":
        if args.check and args.full:
            print(json.dumps({"error": "--check and --full are mutually exclusive"}))
            sys.exit(2)
        if args.check:
            _check(repo_root, full_symbols=args.full_symbols)
        else:
            _rebuild(repo_root, force_full=args.full, full_symbols=args.full_symbols)
    elif args.command == "module-impact":
        _module_impact(repo_root, args.module, transitive=args.transitive)
    elif args.command == "model-inherit":
        _model_inherit(repo_root, args.model)
    elif args.command == "views-of":
        _views_of(repo_root, args.model)
    elif args.command == "view-inherit":
        _view_inherit(repo_root, args.xml_id)
    elif args.command == "field-views":
        _field_views(repo_root, args.field_name, model=args.model)
    elif args.command == "model-relations":
        _model_relations(repo_root, args.model)
    elif args.command == "search-models":
        _search_models(repo_root, args.query, limit=args.limit)
    elif args.command == "search-fields":
        _search_fields(repo_root, args.query, model=args.model, limit=args.limit)
    elif args.command == "template-graph":
        _template_graph(repo_root, args.name)
    elif args.command == "registry":
        _registry(repo_root, args.term)
    elif args.command == "co-changed-with":
        _co_changed_with(repo_root, args.file_path)
    elif args.command == "callers":
        _callers(repo_root, args.symbol, limit=args.limit, path_prefix=args.path_prefix)
    elif args.command == "defs":
        _defs(repo_root, args.symbol, limit=args.limit, path_prefix=args.path_prefix)
    elif args.command == "live-plan":
        _live_plan(repo_root, args.instance_map)
    elif args.command == "live-diff":
        _live_diff(repo_root, args.results)
    elif args.command == "architecture-skeleton":
        _architecture_skeleton(repo_root)
    elif args.command == "top":
        _top(repo_root, n=args.n, path_prefix=args.path_prefix)
    elif args.command == "explorer":
        _explorer(repo_root, out_path=args.out)


if __name__ == "__main__":
    main()
