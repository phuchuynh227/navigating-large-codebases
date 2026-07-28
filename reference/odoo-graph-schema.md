# repo-map.sqlite schema

| Table | Columns | Owner script |
|---|---|---|
| _meta | key, value | query_map.py / manifest_diff.py (`schema_version`, `last_indexed_commit_sha`, `symbols_scope`) |
| files | path, mtime, size, content_hash, indexed_at | (reserved for future per-file cache use — no writer yet) |
| modules | name, path, depends (JSON list) | odoo_module_graph.py |
| models | model_name, file, kind (name/inherit/inherits) | odoo_model_graph.py |
| field_wiring | file, field_name, kind (compute/inverse/related/depends), target | odoo_model_graph.py |
| views | xml_id, file, model, inherit_id | odoo_view_graph.py |
| qweb_template | name, file, is_base | qweb_templates.py |
| qweb_edge | from_file, ref_kind (t-inherit/t-call), target_name | qweb_templates.py |
| owl_component | name, file, template_name | owl_components.py |
| owl_subcomponent | component, subcomponent, file | owl_components.py |
| registry_entry | category, key, file, symbol | owl_components.py |
| symbols | name, file, kind (def/ref), line | symbol_graph.py |
| co_change | file_a, file_b, shared_commits, degree_a, degree_b | co_change.py |
| file_commit_count | path, total_commits | co_change.py |
| file_rank | path, rank | page_rank.py |
| view_fields | xml_id, file, field_name | odoo_view_graph.py |
| model_relations | model, field_name, kind (Many2one/One2many/Many2many), comodel, file | odoo_model_graph.py |

## Contents

[Column semantics](#column-semantics) · [Other notable columns](#other-notable-columns) ·
[Symbol scoping](#symbol-scoping-nested-git-repos-vendored-core-vendor-js) ·
[Full-build universe](#full-build-universe) · [Build cost (measured)](#build-cost-measured) ·
[Schema version history](#schema-version-history)

## Column semantics

- **`models.kind`** — how the row's `file` relates to `model_name`, taken directly from which Odoo class attribute produced it:
  - `name` — this file **defines** the model (`_name = "model_name"`).
  - `inherit` — this file **extends the model in place** (`_inherit = "model_name"`, Odoo's classic monkey-patch-by-registry-merge inheritance — same model, more fields/methods, no new table).
  - `inherits` — this file **delegates to** the model via `_inherits = {"model_name": "field_id"}` (Odoo's multi-table delegation inheritance — a genuinely different model that forwards field access).
  `model-inherit` groups rows by exactly this column into `defined_in` / `extended_by` / `delegated_by`.

- **`views.inherit_id`** — the **raw string** copied verbatim from the XML record's `<field name="inherit_id" ref="..."/>` attribute. It is **not resolved** across modules: it may be a bare xml_id (`view_order_form`) or a module-qualified one (`sale.view_order_form`), and this column stores whichever form the source XML actually used, unresolved. To find what it actually points to, look up that literal string as an `xml_id` yourself (`view-inherit <that-string>`, or the "views inheriting anything in a module" recipe below if you only have a module prefix) — there is no join done for you here, matching how `odoo_view_graph.py` extracts it (`field.get("ref")`, nothing more).

- **`symbols.kind`** — `def` or `ref`, both derived from tree-sitter Query captures against the vendored Aider `tags.scm` grammar files (`scripts/queries/python-tags.scm`, `javascript-tags.scm`): any capture named `name.definition.*` becomes `def` (functions, classes, methods — plus, in the Python grammar specifically, bare top-level module constant assignments), any `name.reference.*` becomes `ref` (call expressions — `foo()`, `self.foo()`, `new Foo()`). Everything else the grammar captures (`@definition.class`, `@doc`, ...) wraps a larger span for context and is deliberately skipped — it is not a symbol name. Concretely **not captured**: plain attribute/property assignment (`self.x = 1`), any string literal, and imports. (Some — not all — of that string-literal gap is now covered separately by the `field_wiring` table; see `callers`'s `string_refs` section and SKILL.md's Warnings.)

- **`co_change.degree_a` / `degree_b`** — `degree_a = shared_commits / total_commits(file_a)`, and symmetrically `degree_b = shared_commits / total_commits(file_b)`, where `total_commits(x)` is that file's own row in `file_commit_count` (its total commit count in the mining window, independent of the other file). The two degrees are **not symmetric**: a file that changes rarely but always alongside a second, much-more-frequently-changed file will show a high `degree_a` (most of file_a's own commits touch file_b) but a low `degree_b` (only a small fraction of file_b's commits touch file_a). Mining parameters (`scripts/co_change.py`, modeled on code-maat's own guardrails rather than invented thresholds):
  - window: `since="18 months ago"` (git log cutoff, recomputed fully on every `rebuild` — co-change has no incremental mode)
  - `MIN_SHARED_REVS = 3` — a file pair below 3 shared commits in the window is dropped entirely (not stored as a low-degree row)
  - `MAX_CHANGESET_SIZE = 50` — any single commit touching more than 50 files (mass reformat, vendor bump) is excluded from the mining entirely, so it can't manufacture spurious coupling between unrelated files

## Other notable columns

- **`qweb_template.is_base`** — `1`/`true` when the template's own `<t t-name="...">` node has no `t-inherit` attribute (a root template); `0`/`false` when it does (it's itself an extension of another template).
- **`qweb_edge.ref_kind`** — `t-inherit` rows are only emitted for a `<t>` node that has **both** `t-name` and `t-inherit` (the extending template's own edge to what it inherits); `t-call` rows are emitted for **any** `<t t-call="...">` node found anywhere in the file, whether or not that same node also defines a template. A single file can and often does produce both kinds.
- **`registry_entry.category`** — whatever string literal was passed to `registry.category("...")` in the source (`"fields"`, `"services"`, `"actions"`, ...); this project does not constrain it to a fixed enum, it stores exactly what Odoo's own JS called it with.
- **`field_wiring.kind`** — `compute`/`inverse`/`related` for a matching kwarg on a field declaration (`field_name` = the field being declared, `target` = the string value of that kwarg — e.g. the method name), or `depends` for an `@api.depends("...")` decorator argument (`field_name` = the decorated method's own name, `target` = the dependency string passed to `depends(...)`). `callers <symbol>`'s `string_refs` section matches `field_wiring.target = <symbol>` exactly — it does not split dotted dependency paths.
- **`file_rank.rank`** — a damped PageRank score (`scripts/page_rank.py`; `DAMPING=0.85`, 20 iterations, dangling mass redistributed uniformly across all files each iteration) over a file→file graph derived straight from `symbols`: a `ref` to name N in file A draws an edge to every file holding a `def` of N (A itself excluded). Recomputed in full on every `rebuild` (cheap once the symbols layer is scoped — see "Symbol scoping" below), never incremental. Because it's derived from `symbols`, `file_rank` — and the `top` verb that reads it — inherits that table's own default scoping: with the default build, `top`'s ranks reflect custom code's own hubs only; a `--full-symbols` build lets vendored core files compete for the top spots too.

## Symbol scoping (nested git repos, vendored core, vendor JS)

By default, the `symbol_graph` layer (table `symbols`, and by extension `file_rank`/the `top` verb, which is derived from it) skips every file matched by any of three rules:

1. **Nested git repos.** A directory strictly below the analyzed repo's root that has its own `.git` marker — the shape a vendored `odoo/` core checkout typically has when it's excluded via `.git/info/exclude` rather than added as a submodule. `query_map.py`'s own `_nested_git_prefixes()` (a thin wrapper over the shared `_marker_prefixes(repo_root, ".git")`) walks the tree once per rebuild to find these prefixes.
2. **Vendored core with no nested `.git`.** Some repos commit their Odoo core directly (e.g. Repo B: 40,157 `odoo/` files tracked in the same repo, no nested `.git` at all, so rule 1 never engages). `_vendored_core_prefixes()` detects this shape instead via the `odoo-bin` marker file every known Odoo core checkout root carries (`<repo>/odoo/odoo-bin` — verified on two independent real repos): any directory strictly below repo root that directly contains a file named `odoo-bin` is treated the same as a nested-git prefix. It's a thin wrapper over the same shared `_marker_prefixes(repo_root, "odoo-bin")` helper `_nested_git_prefixes()` uses (`rglob` for the marker, skip `repo_root` itself, return `dir/` prefixes) — `_prefix_set()` unions both results into one `set[str]` for the default scoping filter, computed at most once per rebuild.
3. **Vendor JS bundles.** Third-party addon static assets aren't under core at all (e.g. `addons/oca-web/.../static/src/lib/bokeh/bokeh-3.6.3.min.js`, `web_timeline/static/lib/vis-timeline-graph2d.js`), so rules 1-2 don't catch them. A file is skipped if its path ends with `.min.js`, or if splitting the relative path on `/` gives segments containing BOTH `"static"` and `"lib"` (a segment match — `web_timeline/static/lib/x.js` matches, `mystatic/library.js` does not).

`_rebuild()`'s orchestrator filters the symbols layer's file list against `_prefix_set(repo_root)` (`set(_nested_git_prefixes(...) + _vendored_core_prefixes(...))`) plus the vendor-JS predicate before calling `symbol_graph.build()` — skipped entirely (no rglob walk at all) when there's nothing to filter, i.e. a no-op incremental rebuild. The very same `_prefix_set()` result also feeds `_full_build_universe()` (see "Full-build universe" below) on a full rebuild, computed once and reused for both, not walked twice.

Every other layer is **not** scoped by any of the three rules above: `odoo_module_graph`, `odoo_model_graph` (both `models` and `field_wiring`), `odoo_view_graph`, `qweb_templates`, and `owl_components` all walk every file, core and vendor JS included. This is deliberate — those layers are what makes Odoo's own otherwise-invisible `_inherit`/`inherit_id`/string-wiring linkage visible at all, and they stay cheap even on a full core checkout; the generic tree-sitter symbol layer is the expensive, low-precision one (it drowns query results in unrelated core/vendor hits and dominates build time — see "Build cost (measured)" below).

`rebuild --full-symbols` opts every one of the three rules back into the symbols layer — nested-git files, vendored-core files, and vendor JS all included. Switching modes is self-correcting as of v6: the build stores which mode (`default`/`full`) produced the CURRENT `symbols` table (`_meta.symbols_scope`), and `manifest_diff.diff()` compares that against the mode a `rebuild` (or `--check`) call actually requests, forcing a full rebuild (`rebuild_required: True, reason: "symbols_scope_mismatch"`) on any mismatch — riding the same machinery as `schema_version_mismatch`. So a plain `rebuild --full-symbols` right after a default-scoped build (or a plain `rebuild` right after a `--full-symbols` one) is already a full re-walk on its own; you don't need to separately pass `--full` just to switch modes. `--full` remains the manual escape hatch for staleness a mode switch alone can't catch (e.g. a vendored nested checkout that changed outside git's own view).

## Full-build universe

A full rebuild (`rebuild --full`, or the first-ever `rebuild`) — and `--check`'s `repo_files` preview, which sizes itself against the identical computation — walk `_full_build_universe(repo_root)`, not a bare `rglob("*")` and not a bare `git ls-files` + untracked union:

- **Not a bare `rglob("*")`.** That walks gitignored junk (venvs, filestore dumps, build artifacts) straight into every layer — the pre-v6 defect this section exists to fix.
- **Not a bare `git ls-files` + untracked union either.** Some repos track only a thin skeleton in git and vendor everything else as nested-git/vendored-core subtrees excluded from git's own tracked/untracked view (one real repo: 90 tracked files, its entire `odoo/` core and every `addons/*` OCA checkout are nested git repos excluded via `.git/info/exclude`). A pure ls-files+untracked universe would shrink such a repo's index catastrophically — the Odoo layers (model-inherit resolving core, `views-of`, `string_refs` into core) depend on those subtrees actually being walked.

So the universe is `git ls-files` (tracked) ∪ `git status --porcelain=v1 --untracked-files=all` paths (untracked, non-ignored) ∪ a direct rglob of every prefix in `_prefix_set(repo_root)` (the same nested-git/vendored-core prefixes rule 1-2 above use for symbol scoping, walked directly since git's own view can never see them) — then centrally stripped of `.claude/`, deduped, and filtered to actual regular files.

**`.claude/` is excluded from every layer, globally — not just symbols.** `_rebuild()` filters any path equal to `.claude` or starting with `.claude/` out of `changed_files` immediately after it's computed, for BOTH `_full_build_universe()`'s full-rebuild walk and the incremental git-status diff, before any layer runs. This isn't part of the symbol-scoping rules above — it applies everywhere, including `modules`/`models`/`views`/etc. `.claude/` is Claude Code's own worktree/session directory (e.g. `.claude/worktrees/<name>/`, a full duplicate checkout used for parallel work); with no exclusion, the Odoo layers' own "index everything" design meant a worktree's duplicate files were indexed as if they were real repo content — real regression found during validation: `model-inherit crm.lead` returned 3x `defined_in` copies, and `architecture-skeleton`'s module groups were dominated by `.claude/worktrees` paths.

**The consequence a user will actually hit:** `callers <symbol>` / `defs <symbol>` / `top` can legitimately return few or zero rows for a name that only exists in vendored core, while that exact same `callers` call's own `string_refs` section (backed by the unscoped `field_wiring` table) shows real hits — compute/inverse/related/depends wiring inside core IS indexed even though core's own call-sites aren't. Real measured example, a real 56k-file Odoo 19 repo (`~/code/my-odoo-repo`): `callers _compute_amount` → `"total": 0` call-sites, `string_refs: {"total": 23, ...}`. That is the index working exactly as designed, not a broken build or an incomplete index — see SKILL.md's Warnings section for the same point made where a confused user is more likely to look first.

## Build cost (measured)

Real measurements, each labeled with the schema version, repo, and date taken — not a single evergreen number this doc will silently drift out of sync with as scoping rules change.

| Repo | Schema version | Date | Result |
|---|---|---|---|
| Repo A (`~/code/repo-a`, Odoo 19, 56,627 files under git, full vendored `odoo/` core included) | v3 (default symbol scoping just landed, before `file_rank` existed) | 2026-07-21 | Full build 1m23s wall-clock, 6.5 MB `repo-map.sqlite`, `symbols` table = 1,545 rows, `field_wiring` table = 12,445 rows |
| Repo A (same repo, 56,627 files) | v4 (`file_rank` added — the schema bump alone forces one full rebuild) | 2026-07-22 | Full build 1m42s wall-clock; `top`/`architecture-skeleton` spot-checked against the fresh index (skeleton renders 749 modules) |
| Repo B (`~/code/repo-b`) | v5 (`.claude/` exclusion + vendored-core + vendor-JS scoping) | 2026-07-22 | Full build 1m28s wall-clock (was 19m05s pre-v5, ~13×), files walked 54,911 (was 162,386), 8.2 MB `repo-map.sqlite` (was 95 MB), `symbols` = 29,611 rows (was 904,345), `field_wiring` = 11,048 rows, `models` = 4,680 rows (worktree duplicates gone), `file_rank` = 907 rows |
| Repo A (same repo, 56,627 files) | v6 (full-build universe fix: `rglob(*)` → `git ls-files` ∪ untracked ∪ prefix walks; symbols-scope mode remembered) | 2026-07-22 | Full build 1m28s wall-clock, 56,557 files walked, `--check repo_files` == `files_processed` (56,557) — first version where preview and build agree; row counts unchanged vs v4 (`models` 4,727 / `symbols` 1,545 / `field_wiring` 12,445) |
| Repo B (same repo) | v6 | 2026-07-22 | Full build 1m30s, 53,873 files walked; row counts identical to v5 row |
| Repo C (`~/code/repo-c`, Odoo 12, vendored core via `odoo-bin` marker, 35,815 files) | v6 | 2026-07-22 | Full build 1m13s; `owl_component` = 0, `registry_entry` = 0 (correctly empty on Odoo 12), `qweb_template` = 566, `models` = 3,787, `field_wiring` = 5,490, `symbols` = 96,664 |
| Repo C (same repo, same 35,815 files) | v7 (vendor-JS rule now matches `static/libs` plural alongside singular `lib`) | 2026-07-22 | Full build 1m05s; `symbols` 96,664 → 95,556 after the `static/libs` vendor-JS rule removed 1,108 vendor-JS rows; `top` #1 shifted from a vendored `simplebar.js` (v6) to `addons/queue/queue_job/jobrunner/channels.py` (v7) |
| Any repo | any | — | Incremental no-op rebuild (`rebuild` again with nothing changed) ≈ 0.5 s |

Before default symbol scoping existed at all (Repo A, pre-v3): full build 15m50s wall-clock, an 89 MB `repo-map.sqlite`, `symbols` = 1,033,700 rows — scoping the symbols layer to non-nested-git files cut that first full build ~11.5× and the index size ~13.7×. The `field_wiring`/`models`/`views`/`qweb_template`/`qweb_edge`/`owl_component`/`owl_subcomponent`/`registry_entry` tables are unaffected by scoping in any of the rows above — they always walk every file, core included.

Running `rebuild --full-symbols` (forced into a full re-walk automatically on a mode switch as of v6 — see "Symbol scoping" above) re-includes vendored core/vendor JS in the symbols layer and reproduces build time and row counts close to the pre-scoping numbers above — treat that combination as the same real, user-visible cost the Expensive path's confirm-before-building step exists for, not a free upgrade.

## Schema version history

- **v1**: initial schema (Task 1). `owl_subcomponent` had only `(component, subcomponent)` — name-scoped only, no `file` column.
- **v2**: added `owl_subcomponent.file`. Without it, two different files each defining a same-named OWL component class (e.g. two addons both with a `Widget` component) would wipe out each other's subcomponent rows on rebuild, since the delete could only scope by component name via a subquery into `owl_component`.
- **v3**: added `field_wiring` (file, field_name, kind, target) — Odoo's `compute=`/`inverse=`/`related=`/`@api.depends("...")` string-keyed field wiring, the references a call-site symbol graph can never see. `callers <symbol>` joins against it to produce the `string_refs` section.
- **v4**: added `file_rank` (`path` PRIMARY KEY, `rank` REAL) — a damped PageRank score over the symbol-reference graph (`scripts/page_rank.py`), recomputed in full on every rebuild and exposed by the `top` verb. Like `symbols` itself, it reflects default symbol scoping unless the index was built with `--full-symbols` (see "Symbol scoping" above).
- **v5**: semantics-only bump — no table shape changed. Fixes three real-repo validation defects (measured on a real vendored-core repo, 2026-07-22): `.claude/worktrees/` duplicate checkouts polluting every layer, a vendored-core repo (no nested `.git`) never triggering symbol scoping, and vendor JS bundles dominating unscoped symbol results (see "Symbol scoping" above for all three). An existing v4 index was built before these fixes existed, so its rows may contain worktree duplicates, vendored-core symbols, and vendor-JS symbols that only a clean full rebuild removes — the version bump exists purely to force that one rebuild via `schema_version_mismatch`, not because `db.SCHEMA_SQL` itself changed.
- **v6**: semantics-only bump — no table shape changed. Two fixes from the final whole-round review: (1) redefines the full-build universe (see "Full-build universe" above) from a bare `rglob("*")` walk (which indexed gitignored junk — venvs, filestore dumps — into every layer) to `git ls-files` ∪ untracked-non-ignored paths ∪ a direct walk of every nested-git/vendored-core prefix (`_full_build_universe()`, shared by `_rebuild()`'s full branch and `--check`'s `repo_files` preview, so the two finally agree instead of `--check` understating the real walk by 3× as it did on one real repo); (2) fixes `--full-symbols`/default mode decay by storing which mode built the current `symbols` table (`_meta.symbols_scope`) and forcing a full rebuild (`symbols_scope_mismatch`) on any mode switch, instead of a later default incremental rebuild silently leaving stale core symbols indexed forever. An existing v5 index may contain rglob-walked gitignored junk that only a clean rebuild removes — the version bump exists purely to force that one rebuild.
- **v7**: semantics-only bump — no table shape changed. The vendor-JS scoping rule now also matches a `libs` (plural) path segment alongside `lib`: found live during validation on a real Odoo 12 repo, where a vendored `static/libs/simplebar/simplebar.js` ranked #1 in `top` because the singular-only rule let it through. An existing v6 index may still hold `static/libs/` vendor-JS rows in `symbols`/`file_rank`; the bump forces the one clean rebuild that removes them.
- **v8**: added `view_fields` (xml_id, file, field_name) — every field name referenced in a view's arch, populated by `odoo_view_graph.py`'s arch walk. Backs the `field-views` verb (the "adjusting field X affects which views?" impact question).
- **v9**: added `model_relations` (model, field_name, kind, comodel, file) — every `Many2one`/`One2many`/`Many2many` field's string-literal comodel, populated by `odoo_model_graph.py`. Backs the `model-relations` verb (`links_to`/`linked_from` data-relation lookups) and the unscoped half of `search-fields`'s union query.

A `SCHEMA_VERSION` bump (in `scripts/db.py`, currently `9`) is a `rebuild_required` trigger (`manifest_diff.diff()` reason `schema_version_mismatch`): `query_map.py`'s `_rebuild()` deletes the existing `repo-map.sqlite` file outright before recreating it, so the new columns/tables in `db.SCHEMA_SQL` actually take effect — `CREATE TABLE IF NOT EXISTS` is a silent no-op against an existing old-shape table. Any version bump forces exactly one clean full rebuild this way, v3→v4, v4→v5, and v5→v6 all included — there is no partial-migration path, and a bump doesn't require a schema shape change (v5 and v6 are both proof: same tables, different indexed-content semantics).
