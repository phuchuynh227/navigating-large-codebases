# navigating-large-codebases

A Claude Code skill that indexes a large, multi-module Odoo repo into one queryable
SQLite file — no MCP server, no vector DB, no persistent process — so that
"where is this defined / who uses it / what breaks if I change it" gets answered
in under a second, with a `file:line` citation, instead of a blind grep and a
misread file.

**Odoo wires code together with string keys**, not function calls — `_inherit`,
`compute="..."`, `inherit_id`, xmlids. That linking is invisible to any generic
syntax tool (grep, ctags, tree-sitter alone). This skill builds a small Odoo-aware
graph layer on top of a generic symbol graph, so both kinds of reference — real
call sites and Odoo's own string-keyed wiring — show up, clearly labeled as which
is which.

Schema v9 · 150/150 tests passing · validated against three real Odoo repos
(versions 12, 18, 19).

## The big picture

The tool only **reads** the analyzed repo — it never writes into it. Everything it
produces lives in a separate per-repo data directory outside the repo.

```
Odoo repo (tens of thousands of files, read-only)
        │
        ▼
repo-map.sqlite  (1 file, 17 tables, a few MB — built once in ~1-1.5 min,
        │          incremental after that)
        ▼
18 query verbs   (< 1 second each, compact JSON)
        │
        ▼
An answer, with file:line evidence
```

Two more things come off the same index:

- **`explorer.html`** — a single-file, offline UI (graph of modules, model
  lookup, top files, symbol search). Regenerated in about a second after each
  rebuild.
- **The memory layer** — `architecture-map.md` + `project-memory.md`: a running
  written record of what's been learned about the repo, so the next session
  starts from that instead of rediscovering everything from scratch.
- **Live cross-check (optional)** — `live-plan`/`live-diff` compares the static
  index against a running Odoo registry. The script never calls the network
  itself; Claude executes the read-only calls through your own Odoo MCP tool.

## Why not just grep?

Because Odoo links code with **string keys**, not function calls — a plain
grep either misses those references or drowns in unrelated ones.

**Without this tool:**
- Grepping a compute function's name floods you with hits from Odoo **core**
  itself, with no way to tell a definition from a call from a string reference.
- `compute="..."` references never show up as "real callers" of a function —
  measured on a real Odoo 19 repo: **10 call-sites vs. 49 string references**
  for one function.
- Every question means reading dozens of files by hand — slow, and easy to
  mix up a vendored copy with the real core.
- Nothing carries over between sessions; every session re-discovers the repo
  from zero.

**With this tool:**
- `callers X` cleanly separates **call-sites** from **string_refs**
  (`compute`/`inverse`/`related`/`depends`).
- `module-impact --transitive` shows exactly how many modules break if this
  one changes.
- Compact JSON results with `total`/`shown` counts — never a flood.
- The memory layer keeps what was learned across sessions.

## What's in the index

Three tables build the index proper (SKILL.md calls these the first three of
"four layers," the fourth being the optional live cross-check described
below); a fourth row here is synthesis/UI tooling that reads those tables
rather than adding a data layer of its own:

| Group | Tables | What it captures |
|---|---|---|
| **Odoo graph** | `modules`, `models`, `views`, `view_fields`, `qweb_template`, `owl_component`, `registry_entry`, `field_wiring`, `model_relations` | Odoo's own conventions: module dependencies, `_inherit` chains, view inheritance, field `compute=` wiring by string, and model-to-model data links (`Many2one`/`One2many`/`Many2many`). Indexes the **whole** repo, core included. Verbs: `module-impact`, `model-inherit`, `views-of`, `view-inherit`, `field-views`, `model-relations`, `template-graph`, `registry` |
| **Symbols + ranking** | `symbols`, `file_rank` | Where a function/class is defined and called. Scoped to **your own code by default** — nested-git and vendored-core checkouts (detected via an `odoo-bin` marker file) and vendored JS (`static/lib(s)/`, `*.min.js`) are skipped unless `--full-symbols` is passed. `file_rank` is a PageRank score over the reference graph, surfacing the files that matter most. Verbs: `callers`, `defs`, `top` |
| **Git history** | `co_change` | Which files are usually edited together — changing A and forgetting B is a familiar class of bug. Verb: `co-changed-with` |
| **Synthesis, UI, and live cross-check** | derived from the tables above | Renders an architecture skeleton, generates the Explorer UI, and cross-checks the static index against a live running Odoo instance (`live-plan`/`live-diff` — this pair is SKILL.md's "Layer 4"). Verbs: `architecture-skeleton`, `explorer`, `live-plan`, `live-diff`, `rebuild --check` |

All of the exact-name verbs above (`model-inherit`, `views-of`, `model-relations`,
`field-views`, `registry`) match by **exact string equality**, with no fuzzy
fallback. Two more verbs exist specifically to resolve a guessed or paraphrased
name to the real one first: **`search-models <query>`** and
**`search-fields <query> [--model M]`**, case-insensitive substring search over
every known model/field name. Run one of these before an exact-match verb
whenever you aren't already certain of the precise name — see SKILL.md's
"Search before exact-match" warning for why this matters.

## Four real scenarios

**"Where's this field computed, and what touches it?"**
```
callers _compute_total
→ call-sites: 0   string_refs: compute= in my_module/models/sale_order.py
```
A grep would say "nothing calls this" — wrong. The index knows Odoo wires
`compute="..."` by string. Result: open exactly one file, fix exactly the right
spot, without wandering into core.

**"Adding a field to crm.lead — what already extends it?"**
```
model-inherit crm.lead   → where it's defined + every file that _inherits it
views-of crm.lead        → every view currently displaying this model
```
Every extension point is known before you touch anything, instead of finding
out at runtime.

**"If I upgrade this module, what breaks?"**
```
module-impact my_module --transitive
→ direct: … · transitive: (the full dependency chain)
```
Real measured example: a module that looked like a small dependency actually
pulled in nearly every other addon transitively. Decisions based on numbers,
not gut feeling.

**"New repo, where do I even start reading?"**
```
top --path-prefix custom/       → the most important files by PageRank
architecture-skeleton           → module groups, hubs, heavily-extended models
explorer                        → a 4-tab UI, opens in a browser
```
Verified against real repos: `top` correctly surfaces the central model files
of the custom code. First day on a new repo goes from a few hours of poking
around to a few minutes.

## Install

Clone this repo, then either symlink or copy it into your Claude Code skills
directory:

```bash
git clone <this-repo-url> ~/code/navigating-large-codebases
ln -s ~/code/navigating-large-codebases ~/.claude/skills/navigating-large-codebases
# or clone it directly into the skills directory instead of symlinking
```

Install the Python dependencies (tree-sitter, used by the symbol-graph layer).
Every command below invokes the script directly as `python3 <full path>`
(this is how Claude runs it too, from whatever directory it happens to be
in) — so install for your regular `python3`, not into an isolated venv that
plain `python3` won't see:

```bash
pip install --user -r ~/.claude/skills/navigating-large-codebases/requirements.txt
```

On distros that enforce PEP 668 (e.g. stock Debian/Ubuntu), that command
fails with an "externally-managed-environment" error — add
`--break-system-packages`:

```bash
pip install --user --break-system-packages -r ~/.claude/skills/navigating-large-codebases/requirements.txt
```

## Quickstart

```bash
# cheap, read-only check of whether an index needs (re)building
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py rebuild --check --repo ~/code/my-odoo-repo

# build it (first time: full build; afterwards: incremental)
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py rebuild --repo ~/code/my-odoo-repo

# ask it something
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py callers _compute_amount --repo ~/code/my-odoo-repo
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py model-inherit crm.lead --repo ~/code/my-odoo-repo
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py top --path-prefix custom/ --repo ~/code/my-odoo-repo
# ^ --path-prefix is a plain string-prefix match against your repo's actual
#   directory layout: substitute the real folder your custom addons live
#   under (e.g. "addons/", "my_modules/") — a prefix that matches nothing
#   returns {"top": []} silently, not an error

# generate the offline explorer UI
python3 ~/.claude/skills/navigating-large-codebases/scripts/query_map.py explorer --repo ~/code/my-odoo-repo
```

The index and `explorer.html` live in a per-repo data directory outside the
analyzed repo (never written into the repo itself) — under
`~/.claude/projects/<slug-of-the-analyzed-repo-path>/repo-map/`, the same
per-project convention Claude Code's own auto-memory uses (`<slug>` is the
repo's absolute path with every `/` replaced by `-`). Every verb's JSON output
also reports the resolved data-directory path directly, so you never have to
compute it by hand. See `SKILL.md` for the full verb reference,
`reference/query-examples.md` for real query/response pairs, and
`reference/odoo-graph-schema.md` for the schema and its version history.

### Running the test suite

```bash
pip install pytest  # not in requirements.txt — only needed for development
cd navigating-large-codebases && python3 -m pytest -q
```

## What a work session looks like

1. **Start the session** — read `architecture-map.md` + `project-memory.md` if
   present; the repo's context is already there, no re-discovery needed.
2. **Check whether the index is fresh** — `rebuild --check` (read-only, safe):
   reports whether a rebuild is needed and why; its `repo_files` count matches
   the size of a real full build. Nothing changed → about 0.5 s.
3. **Build if needed** — first run or after a pull: a full build (~1-1.5 min on
   a 35-56k file repo). A few files changed: an incremental build only scans
   the diff. A schema or scope-mode change forces a clean rebuild automatically.
4. **Ask questions all session** — every "where / who uses / what breaks"
   question goes through the index, each under 1 second, opening only the file
   that actually needs reading. Anyone who wants to look around by hand can
   open `explorer.html`.
5. **End of session: write to the memory layer** — newly learned gotchas go
   into `project-memory.md`, a written asset that accumulates over time.

## Measured performance

| Repo | Schema version | Result |
|---|---|---|
| Repo A (Odoo 19, 56,627 files under git, full vendored `odoo/` core) | v3 → v6 | Full build 1m23s-1m42s wall-clock, 6.5 MB `repo-map.sqlite`, `symbols` 1,545 rows, `field_wiring` 12,445 rows |
| Repo B (Odoo 18/19, vendored core, no nested `.git`) | v5 → v6 | Full build 1m28s-1m30s wall-clock (was 19m05s before default symbol scoping, ~13× faster), 54,911 files walked (was 162,386), 8.2 MB `repo-map.sqlite` (was 95 MB), `symbols` 29,611 rows (was 904,345) |
| Repo C (Odoo 12, vendored core, 35,815 files) | v6 → v7 | Full build 1m05s-1m13s wall-clock, `symbols` ~95-96k rows, `owl_component`/`registry_entry` correctly empty (pre-OWL Odoo) |
| Any repo | any | Incremental no-op rebuild (nothing changed) ≈ 0.5 s |

Full schema-version-by-version history, including what each fix addressed, is
in `reference/odoo-graph-schema.md`.

## Sharing the generated artifacts

`explorer.html` and `repo-map.sqlite` are safe to hand to someone who doesn't
have (and shouldn't get) the source code — e.g. a business analyst doing impact
analysis. Neither one contains any source code body, only identifiers, paths,
line numbers, and short wiring strings. See `reference/sharing-data-exposure.md`
for exactly what each artifact does and doesn't expose, and what NOT to share
alongside them.

## Credits / third-party notices

This project vendors a few third-party files under `scripts/vendor/` and
`scripts/queries/`:

- `scripts/vendor/three.min.js` — [three.js](https://github.com/mrdoob/three.js)
  (r147), MIT License, Copyright © Three.js Authors. License notice included in
  the file header.
- `scripts/vendor/OrbitControls.js` — from three.js's
  `examples/jsm/controls/OrbitControls.js`, MIT License, Copyright © Three.js
  Authors. (This specific file carries no in-file notice; it is covered by
  three.js's top-level license.)
- `scripts/queries/python-tags.scm`, `scripts/queries/javascript-tags.scm` —
  tree-sitter tag query files from the [Aider](https://github.com/Aider-AI/aider)
  project, Apache License 2.0.

## License

MIT — see `LICENSE`.
