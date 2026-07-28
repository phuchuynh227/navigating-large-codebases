# query_map.py — full verb cookbook

Invoke via the full path to this skill's own copy of the script (Claude runs
these from the analyzed repo's cwd, not this skill's directory):
`~/.claude/skills/navigating-large-codebases/scripts/query_map.py`. Every
verb below also takes `--repo <path>` (shown once per example, omitted from
the prose for brevity).

Each entry shows one realistic invocation and the exact JSON key set the
handler prints (per `scripts/query_map.py`) — values are short, realistic
examples, not literal output from any specific repo unless noted.

## Contents

**Query verbs**: [rebuild](#rebuild) · [module-impact](#module-impact) ·
[callers](#callers) · [defs](#defs) · [co-changed-with](#co-changed-with) ·
[model-inherit](#model-inherit) · [views-of](#views-of) ·
[model-relations](#model-relations) · [search-models](#search-models) ·
[field-views](#field-views) · [search-fields](#search-fields) ·
[view-inherit](#view-inherit) · [template-graph](#template-graph) ·
[registry](#registry) · [top](#top) · [explorer](#explorer) ·
[live-plan](#live-plan) · [live-diff](#live-diff) ·
[Layer 4 workflow](#layer-4-workflow) ·
[architecture-skeleton](#architecture-skeleton)

**Architecture map** (real output from `architecture-skeleton`, annotated):
[Index stats](#index-stats) · [Module groups](#module-groups) ·
[Dependency hubs](#dependency-hubs-most-depended-on) ·
[Most-extended models](#most-extended-models) ·
[Raw SQL recipes](#raw-sql-recipes)

## rebuild

Plain rebuild — full the first time, incremental every time after:
```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py rebuild --repo /path/to/repo
```
```json
{"status": "ok", "files_processed": 3}
```
`files_processed` is `0` on a no-op incremental rebuild (nothing changed since the last indexed commit and no dirty files) and the full walked-file count on a full rebuild.

Read-only preview (never writes anything — see SKILL.md's Cheap/Expensive path):
```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py rebuild --check --repo /path/to/repo
```
```json
{"rebuild": "incremental", "reason": null, "changed_count": 2, "repo_files": 148}
```
`"rebuild"` is `"none"` (`changed_count: 0`), `"incremental"` (`changed_count` = number of changed files), or `"full"` (`changed_count: null`, `"reason"` set to `no_prior_index` / `corrupt_index` / `unreadable_index` / `schema_version_mismatch` / `symbols_scope_mismatch` / `history_discontinuity`). `repo_files` is the size of the full-build universe: `git ls-files` (tracked) ∪ untracked-but-not-gitignored paths (`git status --porcelain=v1 --untracked-files=all`) ∪ every file under a nested-git or vendored-core prefix (walked directly, since those subtrees are invisible to git's own tracked/untracked view but the Odoo layers still index them) — the exact same computation (`_full_build_universe()`) a `rebuild --full` walks, so this number and a subsequent full rebuild's `files_processed` always agree. It is NOT a bare `git ls-files | wc -l` count (that historically understated a real full-walk by 3× on one real repo: 51,851 vs 162,386).

Force a full rebuild even when incremental would otherwise apply:
```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py rebuild --full --repo /path/to/repo
```
Same `{"status": "ok", "files_processed": N}` shape as plain `rebuild`, but `N` is the full file count. `--check` and `--full` are mutually exclusive (`rebuild --check --full` errors with `{"error": "--check and --full are mutually exclusive"}`, exit code 2).

Opt the symbols layer back into everything the default build scopes out — nested git repos, vendored-core checkouts with no nested `.git` of their own (detected via the `odoo-bin` marker), and vendor JS bundles (`*.min.js` / `static`+`lib` path segments):
```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py rebuild --full --full-symbols --repo /path/to/repo
```
Same `{"status": "ok", "files_processed": N}` shape. You don't need to pair `--full-symbols` with `--full` just to switch modes: the index remembers which mode (`default`/`full`) built its current `symbols` table (`_meta.symbols_scope`), and requesting the OTHER mode — with or without `--full` — is detected as a `symbols_scope_mismatch` and forced into a full rebuild on its own, so a plain `rebuild --full-symbols` right after a default-scoped build (or vice versa) is already a clean full re-walk. `--full` still matters as the separate manual escape hatch for staleness a mode switch alone wouldn't catch (e.g. a vendored nested checkout that changed outside git's own view). See `reference/odoo-graph-schema.md`'s "Symbol scoping" section for why this is opt-in and what it costs.

Untracked files are detected one at a time, not one directory at a time — `manifest_diff.py` runs `git status --porcelain=v1 --untracked-files=all`, so a brand-new, never-committed directory (a freshly scaffolded module, say) contributes one line per file inside it to `changed`/`changed_count`, not a single directory-level line: every file in it gets reindexed on the very next incremental rebuild, not just the directory noticed.

## module-impact

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py module-impact base --transitive --repo /path/to/repo
```
```json
{
  "module": "base",
  "depended_on_by": ["sale"],
  "transitive": ["custom_top", "sale_stock"]
}
```
`depended_on_by` is always present (direct reverse dependents, sorted). `transitive` is present **only** when `--transitive` is passed, and excludes anything already in `depended_on_by` (it's the BFS closure minus the direct set) — without the flag, the key is absent entirely, not an empty list.

## callers

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py callers write --repo /path/to/repo
```
```json
{
  "symbol": "write",
  "total": 60,
  "shown": 50,
  "callers": [
    {"file": "f0.py", "line": 0},
    {"file": "f1.py", "line": 1}
  ],
  "string_refs": {"total": 0, "entries": []}
}
```
(48 more `callers` rows omitted here — the real output lists all 50 up to the default `--limit`.) `total`/`shown` behave as before: `total` counts every matching row, `shown` is `len(callers)` after the limit — when `total > shown` the result is truncated and you should narrow the query rather than trust it's complete. `string_refs` is new: it queries the `field_wiring` table (`WHERE target=?`) for `compute=`/`inverse=`/`related=`/`@api.depends(...)` string references naming this exact symbol — plain method names like `write` typically have none, hence the empty result here.

Scope to one module, remove the cap, and see a symbol that *is* string-wired:
```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py callers compute_total --path-prefix custom_a/ --limit 0 --repo /path/to/repo
```
```json
{
  "symbol": "compute_total",
  "total": 1,
  "shown": 1,
  "callers": [{"file": "custom_a/models/a.py", "line": 10}],
  "string_refs": {"total": 1, "entries": [{"file": "custom_a/models/a.py", "field_name": "amount_total", "kind": "compute"}]}
}
```
`--path-prefix` filters *before* counting, for both `callers` and `string_refs` — `total` in each reflects the filtered set, not the whole repo. `--limit 0` means unlimited (falsy check in the handler, not a literal zero-row limit). The `string_refs` entry here reads as: field `amount_total` in `custom_a/models/a.py` was declared `fields.Monetary(compute="compute_total")` — a field-wiring reference `callers` alone would have missed entirely, since `compute="compute_total"` is a string, not a call site. Note `string_refs` entries never repeat the `target` string — it's always the `symbol` you queried.

Real measured example — the symbol-scoping asymmetry (see `reference/odoo-graph-schema.md`'s "Symbol scoping" section and SKILL.md's Warnings), a symbol that only exists in vendored Odoo core, queried on a default-scoped index:
```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py callers _compute_amount --repo ~/code/my-odoo-repo
```
```json
{
  "symbol": "_compute_amount",
  "total": 0,
  "shown": 0,
  "callers": [],
  "string_refs": {"total": 23, "entries": [{"file": "...", "field_name": "...", "kind": "..."}]}
}
```
(measured on a real 56k-file Odoo 19 repo, real `total`/`string_refs.total` — the 23 individual `entries` rows themselves are elided here, not reproduced.) `"total": 0` is correct here, not a bug: the default build skips `symbols` extraction for files under the vendored core's own nested git repo, so no custom-code caller of this exact name exists in what got indexed. `field_wiring` is never scoped, so its 23 `compute="_compute_amount"` string-wiring hits (mostly inside core itself) still show up. Don't read `"total": 0` as "unused" without checking `string_refs` first, and don't read a non-zero `string_refs.total` as "there must be a caller somewhere" either — they're two different, deliberately differently-scoped layers.

## defs

Same filters as `callers`, `kind='def'` instead of `kind='ref'`:
```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py defs compute_total --repo /path/to/repo
```
```json
{"symbol": "compute_total", "total": 1, "shown": 1, "defs": [{"file": "custom_a/models/a.py", "line": 5}]}
```

## co-changed-with

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py co-changed-with module_b/models/util.py --repo /path/to/repo
```
```json
{
  "file": "module_b/models/util.py",
  "co_changed_with": [
    {"file": "module_b/models/caller.py", "co_change_rate": 1.0}
  ]
}
```
`co_changed_with` is sorted by `co_change_rate` descending. The rate shown is *this file's own* degree toward the partner (`degree_a` if this file is `file_a` in the row, `degree_b` if it's `file_b` — see `reference/odoo-graph-schema.md`'s Column semantics for why the two directions differ) — a `1.0` here means every commit that touched `util.py` also touched `caller.py`, which is not necessarily true in reverse.

## model-inherit

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py model-inherit sale.order --repo /path/to/repo
```
```json
{
  "model": "sale.order",
  "defined_in": ["odoo/addons/sale/models/sale_order.py"],
  "extended_by": ["custom_a/models/sale.py", "custom_b/models/sale.py"],
  "delegated_by": ["custom_c/models/wrapper.py"]
}
```
`defined_in` = `kind='name'` rows (the `_name = "sale.order"` declaration), `extended_by` = `kind='inherit'` rows, `delegated_by` = `kind='inherits'` rows. All three keys are always present, even if empty.

## views-of

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py views-of sale.order --repo /path/to/repo
```
```json
{
  "model": "sale.order",
  "views": [
    {"xml_id": "view_order_form", "file": "sale/views/order.xml", "inherit_id": null},
    {"xml_id": "view_order_form_custom", "file": "custom_a/views/order.xml", "inherit_id": "view_order_form"}
  ]
}
```

## model-relations

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py model-relations sale.order --repo /path/to/repo
```
```json
{
  "model": "sale.order",
  "links_to": [
    {"field_name": "partner_id", "kind": "Many2one", "comodel": "res.partner", "file": "sale/models/sale_order.py"}
  ],
  "linked_from": [
    {"model": "sale.order.line", "field_name": "order_id", "kind": "Many2one", "file": "sale/models/sale_order_line.py"}
  ]
}
```
Model-to-model DATA relations (`Many2one`/`One2many`/`Many2many`), invisible to a generic syntax tool the same way `_name`/`_inherit` is (the comodel is a string, not an import). `links_to` = this model's own relation fields (rows where `model=X`); `linked_from` = every OTHER model's field pointing AT this one (rows where `comodel=X`). Both keys are always present, even if empty. String-literal comodels only — a dynamic/computed comodel is invisible to this, same limitation as `model-inherit`.

## search-models

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py search-models employee --repo /path/to/repo
```
```json
{
  "query": "employee",
  "total": 2,
  "shown": 2,
  "matches": ["hr.employee", "hr.employee.public"]
}
```
Case-insensitive SUBSTRING match over every known model name — run this FIRST whenever the exact model name isn't already certain (`model-inherit`/`views-of`/`model-relations` all require an exact match, with no fuzzy fallback). `total` is the full match count; `shown` reflects `--limit` (default 20) truncation.

## field-views

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py field-views date_of_birth --model hr.employee --repo /path/to/repo
```
```json
{
  "field_name": "date_of_birth",
  "views": [
    {"xml_id": "view_employee_form", "file": "hr/views/hr_views.xml", "model": "hr.employee", "inherit_id": null}
  ],
  "total": 1
}
```
The precise "adjusting field X affects which views?" impact question: every view whose arch references `field_name`, optionally filtered to one `--model`. `total` is always present. Matches by EXACT field name — if the field doesn't exist yet (you're planning to ADD it, not asking about one that's already there), this correctly returns an empty `views` list, which is easy to misread as "safe, no impact" rather than "wrong question" — see SKILL.md's Warnings section.

## search-fields

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py search-fields birth --model hr.employee --repo /path/to/repo
```
```json
{
  "query": "birth",
  "model": "hr.employee",
  "total": 1,
  "shown": 1,
  "matches": ["date_of_birth"]
}
```
Case-insensitive SUBSTRING match over the union of every table that records a field name (`view_fields`, `field_wiring`, `model_relations`) — run this FIRST whenever the exact field name isn't already certain (`field-views` requires an exact match). `--model` narrows to that model where the table structure allows it (`view_fields` via `views.model`, `model_relations` directly) — `field_wiring` has no model column, so a scoped search never includes its rows; omit `--model` to search across all three unscoped.

## view-inherit

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py view-inherit view_order_form --repo /path/to/repo
```
```json
{
  "xml_id": "view_order_form",
  "definitions": [{"file": "sale/views/order.xml", "model": "sale.order", "inherit_id": null}],
  "inherited_by": [
    {"xml_id": "view_order_form_custom", "file": "custom_a/views/order.xml"},
    {"xml_id": "view_order_form_extra", "file": "custom_b/views/order.xml"}
  ]
}
```
`definitions` can have more than one row for the same `xml_id` if two modules coincidentally reuse the same id (rare, but the table's primary key is `(xml_id, file)`, not `xml_id` alone). `inherited_by` is direct children only (`WHERE inherit_id = ?`) — walk it again per child for grandchildren.

## template-graph

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py template-graph m.Card --repo /path/to/repo
```
```json
{
  "template": "m.Card",
  "defined_in": [{"file": "m/static/src/card.xml", "is_base": true}],
  "referenced_by": [{"from_file": "other/static/src/list.xml", "ref_kind": "t-call"}],
  "outgoing_refs": [{"from_file": "m/static/src/card.xml", "ref_kind": "t-call", "target_name": "web.Chip"}],
  "used_by_components": [{"name": "Card", "file": "m/static/src/card.js"}]
}
```
`referenced_by` is who calls/extends *this* template; `outgoing_refs` is what *this* template's own defining file(s) call/extend, in the other direction. `is_base: true` means the template has no `t-inherit` of its own (a root template); `false` means it's itself an extension.

## registry

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py registry my_badge --repo /path/to/repo
```
```json
{
  "term": "my_badge",
  "entries": [{"category": "fields", "key": "my_badge", "file": "m/static/src/w.js", "symbol": "MyWidget"}],
  "components": {
    "MyWidget": {
      "defined_in": [{"file": "m/static/src/w.js", "template_name": "m.MyWidget"}],
      "subcomponents": ["Sidebar"]
    }
  }
}
```
`term` matches `registry_entry.key` OR `registry_entry.symbol` (so `registry MyWidget` finds the same entry via the class name instead of the registration key). `components` only includes entries whose `symbol` resolves to a real `owl_component` row or has subcomponents — a registry entry for a plain function/object with no matching OWL component is listed in `entries` but omitted from `components`.

## top

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py top --repo /path/to/repo -n 5
```
```json
{"top": [
  {"path": "custom_a/models/sale.py", "rank": 0.041235},
  {"path": "custom_a/models/partner.py", "rank": 0.028821}
]}
```
Ranks files by a damped PageRank score (`file_rank`, schema v4) over the file→file graph implied by `symbols`: a `ref` to name N in file A draws an edge to every file holding a `def` of N (self-edges excluded). `-n` caps the row count (default 20); `--path-prefix` filters the rows read out of `file_rank`, same LIKE-escaped prefix match as `callers`/`defs`. `rank` is rounded to 6 decimal places. Because `file_rank` is derived straight from `symbols`, it inherits that table's own default scoping — with the default build, `top` surfaces your custom code's own hubs; a `--full-symbols` build would let vendored core files compete for the top spots too (see `reference/odoo-graph-schema.md`'s "Symbol scoping" section).

## explorer

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py explorer --repo /path/to/repo
```
```json
{"explorer": "/home/you/.claude/projects/-path-to-repo/repo-map/explorer.html",
 "bytes": 812345, "modules": 749, "models": 4727, "symbols": 1545}
```
Renders the whole index into one self-contained HTML file — no server, zero external requests (fonts/CDN/images all inline), regenerated on demand after a rebuild. `-o PATH` writes somewhere else instead of the default `<repo-map-dir>/explorer.html` (parent directories created as needed); either way the printed `"explorer"` value is the absolute path actually written, and `"bytes"` is that file's real size on disk. `"modules"`/`"models"`/`"symbols"` are row counts embedded in the page, not directory-scoped subsets — the same numbers as the corresponding `meta.counts` keys inside the page's own embedded data.

Requires an existing index — same as every other verb except `rebuild --check` itself:
```json
{"error": "no index — run rebuild first"}
```
(non-zero exit, nothing created). A corrupt or unreadable `repo-map.sqlite` yields:
```json
{"error": "unreadable index: <detail>"}
```
(non-zero exit; fix for both errors is the same: `rebuild`). Opens the index strictly read-only (`mode=ro&immutable=1`, same as `--check`): generating the explorer never touches `repo-map.sqlite`'s mtime and never creates a `-wal`/`-shm` sidecar.

The page has four tabs, all driven by data embedded directly in the HTML (open it in any browser, no network needed):
- **Modules** — a force-directed dependency graph on `<canvas>` (drag to pan, wheel to zoom, click a node for its direct/transitive dependents). Only modules whose path is outside `excluded_prefixes` (the same nested-git/vendored-core prefixes the "Symbol scoping" section above describes) are drawn as nodes; a dependency pointing at an excluded module shows as a `+N core` badge instead of an edge.
- **Models** — substring search over model names, then a card of `defined_in`/`extended_by`/`delegated` files (the same three buckets `model-inherit` groups by), each tagged `core` when under an excluded prefix.
- **Top files** — the same `file_rank` table `top` reads, with a path-prefix filter and a "custom only" toggle, capped at 100 shown rows with a `shown X of Y` line.
- **Symbols** — search a name for its `def`s, `ref` call-sites, and `field_wiring` string refs in one place — the same three sources `callers`/`defs` read separately, plus a reminder of the scoping asymmetry (call-sites are custom-code-only; string refs are global) whenever call-sites come up empty.

## live-plan

Step 1 of Layer 4 (see below) — emits the read-only `search_read` calls Claude should run via your configured Odoo MCP tool:
```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py live-plan --repo /path/to/repo --instance-map ~/.claude/projects/<slug>/repo-map/instance-map.json
```
```json
{
  "instance": "localhost:8071",
  "calls": [
    {"model": "ir.module.module", "domain": [], "fields": ["name", "state", "latest_version"]},
    {"model": "ir.module.module.dependency", "domain": [], "fields": ["module_id", "name", "depend_id", "state"]},
    {"model": "ir.model", "domain": [["model", "in", ["sale.order"]]], "fields": ["id", "model", "name", "state", "modules"]},
    {"model": "ir.model.data", "domain": [["model", "=", "ir.model"]], "fields": ["name", "module", "model", "res_id"]},
    {"model": "ir.model.fields", "domain": [["model", "in", ["sale.order"]]], "fields": ["model", "name", "ttype", "relation", "relation_field", "store", "compute", "modules"]},
    {"model": "ir.ui.view", "domain": [["model", "in", ["sale.order"]]], "fields": ["id", "name", "model", "type", "inherit_id", "mode", "priority", "active", "key"]}
  ]
}
```
The `ir.model`/`ir.model.fields`/`ir.ui.view` calls' domains are always scoped to every distinct `model_name` currently in the `models` table (one shared list, shown above truncated to a single model for brevity). If `instance-map.json` has no entry for this repo's resolved path:
```json
{"status": "no_instance_configured", "message": "No live Odoo instance is configured for this repo in <instance-map.json path>. Add an entry mapping this repo's resolved path to a \"host:port\" string before running live-plan again."}
```

## live-diff

Step 3 of Layer 4 — diffs the static `modules` table against the `ir.module.module`/`ir.module.module.dependency` rows Claude fetched and saved to a results file after step 1:
```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py live-diff --repo /path/to/repo --results /path/to/live-results.json
```
```json
{
  "module_edges_missing_static": [{"module": "m", "depends_on": "extra_dep"}],
  "module_edges_missing_live": []
}
```
`module_edges_missing_static` = dependency edges the *live* instance has that the static `modules` table doesn't (e.g. a manifest was hand-patched on the server, or the repo is stale). `module_edges_missing_live` = the reverse (a manifest dependency the live instance's `ir.module.module.dependency` doesn't show — usually means that module isn't installed there). v1 scope is module-edges only.

## Layer 4 workflow

`live-plan` and `live-diff` are two ends of a three-step flow with a Claude-driven MCP tool call in between (this script cannot call the MCP tool itself) — see SKILL.md's "Layer 4: live-registry cross-check" section for the full step-by-step, including the exact shape the intermediate results file must have.

## architecture-skeleton

```
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py architecture-skeleton --repo /path/to/repo
```
Prints MARKDOWN, not JSON — the one deliberate exception in this cookbook, because the output IS a document: the seed for `<repo-map>/architecture-map.md` in the Memory layer workflow (see SKILL.md's "Memory layer" section):
```markdown
# Architecture map

<!-- prose: one-paragraph summary of what this system does -->

## Index stats

| table | rows |
|---|---|
| modules | 3 |
| models | 3 |
| views | 0 |
| qweb_template | 0 |
| owl_component | 0 |
| registry_entry | 0 |
| symbols | 0 |
| co_change | 0 |

## Module groups

- custom: 1 modules
- odoo/addons: 2 modules

## Dependency hubs (most depended-on)

| module | dependents |
|---|---|
| base | 2 |
| sale | 1 |

<!-- prose: what each hub is responsible for -->

## Most-extended models

| model | extension files |
|---|---|
| res.partner | 2 |

<!-- prose: which extensions matter and why -->
```
Index stats always cover the same 8 tables (`modules`, `models`, `views`, `qweb_template`, `owl_component`, `registry_entry`, `symbols`, `co_change`), whether or not each is populated; dependency hubs and most-extended models are each capped at the top 10, sorted by count descending then name. Every `<!-- prose: ... -->` placeholder is left for Claude to fill by hand from actual reading — this verb only computes what the index can answer directly, it never invents the summary sentences itself.

## Raw SQL recipes

For tables with no dedicated verb above, query `repo-map.sqlite` directly and read-only (see SKILL.md's "Where the data lives"). All three recipes below were run against a real fixture and returned exactly the rows shown.

**1. Every model a given file defines, extends, or delegates:**
```
sqlite3 "file:$DB?mode=ro" "SELECT model_name, kind FROM models WHERE file='custom_a/models/sale.py';"
```
```
sale.order|inherit
```

**2. Every view in a module that inherits from something (module-scoped, cross-module targets included):**
```
sqlite3 "file:$DB?mode=ro" "SELECT xml_id, file FROM views WHERE inherit_id IS NOT NULL AND file LIKE 'sale\_extra/%' ESCAPE '\';"
```
```
view_order_form_custom|sale_extra/views/order.xml
```
`inherit_id` is the raw `ref="..."` string from the XML — it is not resolved to the file that actually defines it (that's what `view-inherit <xml_id>` is for once you have the id). Note the escaped underscore (`\_` + `ESCAPE '\'`) in the `LIKE` pattern — the same discipline `_like_prefix`/`_prefix_clause` apply for every `--path-prefix` filter above: a bare `_` is a SQL `LIKE` wildcard (matches any one character), and Odoo module names are full of them, so an unescaped `'sale_extra/%'` would also match a real but unrelated `saleXextra/` path.

**3. Co-change semantics made concrete — both directions' degree next to the raw commit counts they're computed from:**
```
sqlite3 "file:$DB?mode=ro" "
SELECT c.file_a, c.file_b, c.shared_commits, c.degree_a, c.degree_b,
       fa.total_commits AS total_commits_a, fb.total_commits AS total_commits_b
FROM co_change c
JOIN file_commit_count fa ON fa.path = c.file_a
JOIN file_commit_count fb ON fb.path = c.file_b
WHERE c.file_a = 'a.py' OR c.file_b = 'a.py';
"
```
```
a.py|b.py|3|0.5|1.0|6|3
```
Reading the row: `a.py` and `b.py` share 3 commits; `a.py` has 6 total commits in the 18-month window (3 solo + 3 shared) so `degree_a = 3/6 = 0.5`; `b.py` has only the 3 shared commits so `degree_b = 3/3 = 1.0`. The two files are far from equally coupled even though the shared-commit count is the same number for both — always read `degree_a`/`degree_b` relative to the file you actually care about, per `co-changed-with`'s own behavior above.
