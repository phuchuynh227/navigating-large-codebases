---
name: navigating-large-codebases
description: Indexes a large multi-module Odoo repo into one queryable SQLite database (module/model/view/OWL/symbol graph) so questions like "who calls X" or "what depends on module Y" get an evidenced answer instead of a blind grep. Use before proposing or making any non-trivial change in an unfamiliar or multi-module Odoo codebase — first session in a repo, a task touching 3+ files, questions like "who calls X", "what depends on module Y", "where is this model/view/field actually defined". Also use when systematic-debugging needs a working reference implementation located fast. Skip for a one-sentence single-file diff in a repo already mapped this session.
---

# Navigating Large Codebases

Maps a large multi-module Odoo repo into one queryable SQLite index — no MCP server, no vector DB, no persistent process. Four layers: Odoo module/model/view/OWL graph (primary — Odoo's own `_inherit`/`inherit_id` linking is invisible to any generic syntax tool), a generic tree-sitter symbol graph (secondary, scoped inside files the Odoo layer resolves), git co-change history, and an optional live-registry cross-check.

All examples below assume this skill is installed at `~/.claude/skills/navigating-large-codebases/` (either cloned there directly, or symlinked from wherever you cloned this repo — see README.md's Install section). Claude invokes these scripts from the ANALYZED repo's cwd, not this skill's own directory, so always use the full path to `query_map.py`, e.g. `python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py rebuild --repo <path>` — a bare relative `scripts/query_map.py` will not resolve.

## Cheap path (no confirmation needed)

1. **Check before building.** Run:
   ```
   python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py rebuild --check --repo <path>
   ```
   This is strictly read-only — it never creates the index directory, never writes the sqlite file, never mutates anything (though `repo_files` costs a real walk of the same universe a full rebuild would process, so "read-only" doesn't mean "instant" on a huge repo). It prints one of these shapes, depending on state:
   ```json
   {"rebuild": "none", "reason": null, "changed_count": 0, "repo_files": 148}
   {"rebuild": "incremental", "reason": null, "changed_count": 3, "repo_files": 148}
   {"rebuild": "full", "reason": "no_prior_index", "changed_count": null, "repo_files": 56627}
   ```
   If `"rebuild"` is `"none"`, or `"incremental"` with a small `changed_count`, just run the real rebuild yourself and move on — no need to ask first:
   ```
   python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py rebuild --repo <path>
   ```
   An incremental rebuild only re-walks the files git already told you changed (committed diff since the last indexed commit, plus current working-tree dirty files), so it stays cheap regardless of overall repo size. Untracked files are detected one at a time, not one directory at a time (`git status --untracked-files=all` under the hood) — drop a brand-new, never-committed module directory into the repo and every file inside it shows up as its own entry in `changed_count`/`files_processed`, not one directory-level placeholder, so it's fully reindexed on the very next incremental rebuild. If `"rebuild"` is `"full"` instead, stop here and go to Expensive path below.

2. **Query on demand**, once the index is fresh. Every verb below also takes `--repo <path>`, same as `rebuild`:
   - `model-inherit <model>` — where a model is defined (`_name`), extended in place (`_inherit`), or delegated to (`_inherits`)
   - `model-relations <model>` — data links between models: `links_to` (this model's own Many2one/One2many/Many2many fields) and `linked_from` (every other model's field pointing at this one), each with field_name/kind/comodel/file. String-literal comodels only — `fields.Many2one("co.model", ...)` or a `comodel_name="co.model"` kwarg — a dynamic/computed comodel is invisible to this, same as `_inherit` above.
   - `search-models <query> [--limit N]` — case-insensitive SUBSTRING match over every known model name (default limit 20); resolves a business-language guess to the exact technical name `model-inherit`/`views-of`/`model-relations` require (they match `model_name=` by EXACT equality only, with no fuzzy fallback of their own). Call this FIRST whenever you aren't already certain of the exact model name — see "Search before exact-match" warning below.
   - `search-fields <query> [--model M] [--limit N]` — case-insensitive SUBSTRING match over every field name the index has ever recorded (union of `view_fields`/`field_wiring`/`model_relations` — there is no single "every field on every model" table, so a field with no view reference and no compute/relation wiring is invisible here too); resolves a business-language guess to the exact technical name `field-views` requires (same exact-equality-only limitation). `--model` narrows to that one model where the table structure allows it (`view_fields` via `views.model`, `model_relations` directly) — `field_wiring` has no model column, so its rows only ever appear in an unscoped search. Call this FIRST whenever you aren't already certain of the exact field name.
   - `views-of <model>` — every `ir.ui.view` row for a model
   - `view-inherit <xml_id>` — a view's own definition(s), plus the views that directly inherit from it
   - `field-views <field_name> [--model M]` — which views' arch reference this field, the precise "field X shows up where" impact question; joins `view_fields` with `views` for each hit's model/inherit_id, optionally filtered to one model. Arch-level references only (`<field name>`, xpath `expr` predicates, `<label for>`) — `attrs`/domain expressions and computed/dynamic references are not parsed.
   - `template-graph <name>` — a QWeb/OWL template's definition, inbound/outbound `t-call`/`t-inherit` edges, and which OWL components use it
   - `registry <term>` — `registry.category(...).add(...)` entries matching a key or a symbol, joined with the OWL component/subcomponent that registered them
   - `module-impact <module> [--transitive]` — modules that directly (or, with `--transitive`, transitively) depend on `<module>`
   - `callers <symbol> [--limit N] [--path-prefix P]` — call-site references to a name (tree-sitter `ref`); default limit 50, `--limit 0` for unlimited
   - `defs <symbol> [--limit N] [--path-prefix P]` — definitions of a name (tree-sitter `def`); same filters as `callers`
   - `co-changed-with <file_path>` — files historically committed together with this one (a git-log-mined signal, not a structural fact)
   - `top [-n N] [--path-prefix P]` — files ranked by a damped PageRank score over the symbol-reference graph (`file_rank`, schema v4); a fast way to find a repo's real entry points before reading anything. Derived straight from `symbols`, so it inherits that table's own symbol-scoping default below — unless the index was built with `--full-symbols`, `top` surfaces your custom code's hubs, not vendored core's.
   - `architecture-skeleton` — prints a MARKDOWN scaffold (not JSON — the one deliberate exception), computed from the index, for the Memory layer's first-mapping step (see "Memory layer" below): index-stats table, dependency hubs, most-extended models, module groups, and `<!-- prose: ... -->` placeholders for Claude to fill from actual reading.
   - `explorer [-o PATH]` — renders the whole index into one self-contained HTML file (`<repo-map-dir>/explorer.html` by default, no server, zero external requests) — the project's visual showcase: a force-directed module-dependency graph, model search, a `top`-style file-rank table, and symbol search, all in one page a human opens directly in a browser. Read-only against the index (same `mode=ro&immutable=1` URI as `--check`); errors with `{"error": "no index — run rebuild first"}` (non-zero exit) if `rebuild` hasn't run yet, or `{"error": "unreadable index: <detail>"}` if `repo-map.sqlite` is corrupt or unreadable (the fix is the same: `rebuild`).

   See `reference/query-examples.md` for one real invocation plus its real output shape for every verb above.

3. Before proposing any change: query, then Read the actual full file/function — never propose from the index alone.

## Expensive path (must confirm with the user first)

Trigger: `rebuild --check` reports `"rebuild": "full"`. `"reason"` will be one of `no_prior_index`, `corrupt_index`, `unreadable_index`, `schema_version_mismatch`, `symbols_scope_mismatch`, or `history_discontinuity` (the latter three are rebuild-needed signals from metadata changes; `corrupt_index` and `unreadable_index` both signal a sqlite file that cannot be read — the fix is the same: `rebuild`). Tell the user that reason and the `"repo_files"` count from that same `--check` output, and wait for their go-ahead before running:
```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py rebuild --repo <path>
```
(or `rebuild --full --repo <path>` to force a full rebuild even in cases where an incremental one would otherwise apply — the escape hatch for a stale index, e.g. a vendored nested checkout that changed outside git's own view). A full build on a large repo is a real wall-clock cost, not a formality — see the "Build cost (measured)" section of `reference/odoo-graph-schema.md` for actual numbers before asking.

Add `--full-symbols` to either form of `rebuild` if you specifically need the symbols layer (and `top`, which is derived from it) to reach into a vendored core checkout too — see the symbol-scoping warning below for why that's off by default and what it costs. Switching modes is self-correcting: the index remembers which mode (`default`/`full`) built its CURRENT `symbols` table (`_meta.symbols_scope`), so running `rebuild --full-symbols` right after a default-scoped build (or a plain `rebuild` right after a `--full-symbols` one) is detected as a `symbols_scope_mismatch` and automatically forced into a full rebuild — you do not need to manually pair it with `--full` just to change modes. `--full` remains the separate escape hatch for staleness a mode switch alone wouldn't catch (e.g. a vendored nested checkout that changed outside git's own view).

## Where the data lives

The index is one SQLite file per analyzed repo, always outside the analyzed repo itself:
```
~/.claude/projects/<slug>/repo-map/repo-map.sqlite
```
`<slug>` is the analyzed repo's resolved absolute path with every `/` replaced by `-` — e.g. `/home/you/code/my-odoo-repo` → `-home-you-code-my-odoo-repo` (the same convention Claude Code's own auto-memory directory uses). `explorer`'s default output, `.../repo-map/explorer.html`, lives in that same directory, next to the sqlite file — regenerate it on demand after a rebuild (it is a rendered snapshot, not kept in sync automatically).

Not every table has a dedicated query verb above. Any table can still be read directly, read-only, with:
```
sqlite3 "file:~/.claude/projects/<slug>/repo-map/repo-map.sqlite?mode=ro" "SELECT ..."
```
See `reference/query-examples.md`'s "Raw SQL recipes" for ready-to-paste examples (models defined in a given file, views inheriting anything in a module, the co-change degree math).

## Warnings

- **Symbol names are matched globally, not per-model (`string_refs` included).** `callers`/`defs` match on the bare tree-sitter name across the *whole* repo — a common Odoo method name (`create`, `write`, `_compute_amount`, ...) will pull in hits from completely unrelated models in unrelated modules. The same overcapture applies to `callers`' `string_refs` section: it matches `field_wiring.target` by exact string equality alone, with no awareness of which model the field actually belongs to, so a same-named `compute=`/`depends()` target on a completely unrelated model shows up too. Always scope with `--path-prefix <dir>` to the module/directory actually in question, and confirm relevance by Reading the file before treating a hit as ground truth — never cite a `callers`/`defs` row (or a `string_refs` entry) as fact without having opened it.
- **Symbols cover your custom code by default; the Odoo layers cover everything, core included — this asymmetry is expected, not a bug.** The `symbols` table (and `top`, which is derived from it) skips every file matched by any of three rules by default: (1) a nested git repo — e.g. a vendored `odoo/` core checked out as its own `.git` inside the analyzed repo (added via `.git/info/exclude` rather than a submodule); (2) a **vendored core with no nested `.git` at all** — some real repos commit their `odoo/` core straight into the repo's own history, detected instead via the `odoo-bin` marker file every core checkout root carries; (3) vendor JS bundles — `*.min.js` files, or any path with both `static` and `lib` as path segments (third-party addon static assets, not core, e.g. a vendored bokeh/vis-timeline/mocha bundle). `field_wiring`, `models`, `views`, `qweb_template`/`qweb_edge`, `owl_component`/`owl_subcomponent`, and `registry_entry` are **not** scoped by any of the three — they always index every file, core and vendor JS included. The practical consequence: `callers <symbol>` can legitimately report `"total": 0` call-sites (nothing in your own custom code calls it) while that *same* call's `string_refs` section shows real hits (Odoo core's own string-wiring layer isn't scoped) — real measured example (a 56k-file Odoo 19 repo): `callers _compute_amount` → `0` call-sites, `string_refs.total: 23`. That is the index working correctly, not a broken build. Run `rebuild --full --full-symbols` if you need `callers`/`defs`/`top` to reach into core or vendor JS too (this reproduces close to the pre-scoping build cost — see the schema doc's "Symbol scoping" section).
- **`.claude/` is never indexed, in any layer, on any repo.** `.claude/worktrees/<name>/` (a full duplicate checkout Claude Code creates for parallel work) and the rest of `.claude/` are excluded from `changed_files` before any layer runs — this is unconditional and separate from the symbol-scoping rules above, so it applies to `modules`/`models`/`views`/etc. too, not just `symbols`. Without it, a worktree's duplicate files would get indexed as if they were real repo content (real regression found during validation on a vendored-core repo: `model-inherit` returned 3x `defined_in` copies for one model).
- **Search before exact-match, when you aren't already certain of the name.** `model-inherit`/`views-of`/`model-relations`/`field-views`/`registry` all match `model_name=`/`field_name=`/`key=` by EXACT equality — no substring/fuzzy fallback of their own. A guessed or paraphrased name (translated from a user's business-language description, or a typo) that doesn't match exactly just comes back empty — and an empty result LOOKS like a valid answer ("no matches"), not an error, so it's easy to mistake "wrong name" for "genuinely nothing there." Run `search-models`/`search-fields` first whenever the exact name isn't already confirmed from the user's own words or a prior query result; if it returns more than one plausible match (common in Odoo — e.g. `acme.student.campus` and `acme.student.campus.vacancy` both existing at once), ask the user to confirm which one rather than guessing. **The query itself is a dumb substring match, not a translation** — it compares literal characters against whatever's stored in the index, and Odoo model/field names are near-universally English regardless of what language the user asked in (a Vietnamese-speaking user's "ngày sinh" will not substring-match `date_of_birth`). If the user's own words aren't already in the identifier's language, translate the CONCEPT into a plausible English guess yourself first (Odoo naming conventions help here — "ngày sinh" → try "birth"/"dob"/"date"), then search on that guess; don't pass the user's own phrasing through unchanged and conclude "no matches" from a search that was never going to match in the first place.
- **Distinguish "this already exists" from "I'm planning to add this."** If the user is asking about adding a NEW field/view (it doesn't exist in the code yet), calling `field-views <new-field-name>` will ALWAYS come back empty — correctly, since nothing references a field that doesn't exist — but that empty result is easy to misread as "safe, no impact anywhere," which is the wrong conclusion for a not-yet-written field. For that kind of question, use `views-of <model>` and `model-inherit <model>` instead, to show the model's current views and where it's defined/extended today, so the user can place the new field consistently with what's already there — don't treat an exact-match verb's empty result on a name that doesn't exist yet as evidence of "no impact."
- **`callers`'s `string_refs` section covers *some* of Odoo's string-based wiring, not all of it.** `callers <symbol>` also returns a `string_refs` section (backed by the `field_wiring` table) surfacing `compute=`/`inverse=`/`related=` kwargs and `@api.depends("...")` decorator arguments that name `<symbol>` exactly — the kind of reference a tree-sitter call site can never see. It does **not** cover every Odoo string-wiring pattern, though: `@api.constrains(...)`, `@api.onchange(...)`, dynamic/computed strings, other string-keyed kwargs outside field declarations entirely (e.g. `search=` on a relational field), an `ir.model.data` xmlid referenced only as a Python string literal, and anything else referenced only by string outside those four forms are still invisible to both `callers` and `string_refs`. Don't conclude "unused" from either one alone — grep for the remaining patterns yourself.

## Layer 4: live-registry cross-check (requires Claude's own MCP tool call)

Layer 4 is the one place in this skill where a CLI invocation alone is not enough — it needs Claude's own tool-calling loop in the middle, because a Bash-invoked Python script cannot call your configured Odoo MCP tool itself. The flow is three steps, split across two CLI calls with an MCP step in between:

1. **Get the query plan.** Run:
   ```
   python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py live-plan --repo <path> --instance-map <path-to-instance-map.json>
   ```
   This prints a JSON plan: `{"instance": "host:port", "calls": [{"model": ..., "domain": ..., "fields": ...}, ...]}`. If no instance is configured for this repo in `instance-map.json`, it prints `{"status": "no_instance_configured", "message": ...}` instead — stop here and tell the user Layer 4 is being skipped (Layers 1-3 are unaffected).
2. **Claude executes each call in the plan itself**, via your configured Odoo MCP tool (e.g. an XML-RPC/JSON-RPC integration exposing `instance_call_read` / `search_read`) — one call per entry in `plan["calls"]`, against `plan["instance"]`. Save the combined results to a JSON file shaped exactly like `{"<model_name>": [<row>, <row>, ...], ...}` — one key per model queried, matching the calls in the plan.
3. **Get the diff report.** Run:
   ```
   python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py live-diff --repo <path> --results <path-to-that-results.json>
   ```
   This prints `{"module_edges_missing_static": [...], "module_edges_missing_live": [...]}` — module-dependency edges the live instance has that the static graph doesn't, and vice versa. v1 scope is module-edges only; model/field/view diffing is documented future work.

## Memory layer (persist understanding across sessions)

The index (Layers 1-4 above) is a queryable fact base — regenerated cheaply, disposable, and rebuilt by `rebuild` alone. The memory layer sits next to it in the same `<repo-map>` directory (`~/.claude/projects/<slug>/repo-map/` — see "Where the data lives" above) and holds Claude's own accumulated *understanding* of the repo instead: prose no query can produce on its own. Nothing in this section is written by `rebuild` — Claude writes and curates it deliberately, at three points:

- **Session start**, in a repo that's already been mapped: if `<repo-map>/architecture-map.md` exists, Read it in full — it's sized to be safe to read whole, not skimmed. If `<repo-map>/project-memory.md` exists too, Read that as well, before querying anything else — it's the fastest way to load prior understanding back in.
- **First mapping of a repo — expensive path, confirm with the user first:**
  1. Run `architecture-skeleton --repo <path>`, save its output to `<repo-map>/architecture-map.md`, then fill every `<!-- prose: ... -->` placeholder in it from actual reading, not from the skeleton's own tables alone.
  2. Pick at most 20 modules: the union of the top dependency hubs and every custom module (in the same sense as the symbol-scoping boundary above — not under a nested git repo). Dispatch one summarizer subagent per module, each writing `<repo-map>/modules/<module>.md` following the template in `reference/memory-templates.md`. Subagents Read the module's own files directly — they do not invoke this skill's CLI themselves.
- **Session end, or whenever the user gives an explicit save/session-end cue** (in whatever language they're using — e.g. "lưu lại" in Vietnamese, "save this"/"remember this" in English): append to or update `<repo-map>/project-memory.md` under ADD / UPDATE / DELETE / NOOP discipline:
  - **ADD** a new dated entry only for something non-obvious and durable — a gotcha, a decision, a constraint.
  - **UPDATE** an existing entry it supersedes, in place, instead of appending a near-duplicate.
  - **DELETE** an entry once proven wrong.
  - **NOOP** — write nothing — for anything trivially re-derivable from the code or from `git log` on demand.
  Never store code snippets in either file — store pointers (`file:line`) and the *why*, not the *what*: the index and the file itself are always the source of truth for the *what*.

**Staleness rule:** every `modules/<module>.md` names the commit SHA it was written at. Before trusting one, run `git log --oneline <sha>..HEAD -- <module-path>`; if that's non-empty, the module has changed since the summary was written — treat the summary as stale and trust the index/code over the prose rather than silently believing it.

See `reference/memory-templates.md` for both templates in full.

## Known gap

OWL/QWeb tables are legitimately empty on pre-OWL (Odoo <13) codebases (e.g. a legacy Odoo 12 install) — this is correct, not a bug.

See `reference/query-examples.md` for a full query cookbook (every verb, real output shapes, raw SQL recipes), `reference/odoo-graph-schema.md` for the SQLite schema, column semantics, and measured build costs, and `reference/memory-templates.md` for the Memory layer's file templates.
