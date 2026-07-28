# Sharing the index artifacts: what they expose, what they don't

Audience: anyone about to hand `explorer.html` or `repo-map.sqlite` to someone
who does not have (and should not get) the source code — e.g. a BA team doing
impact analysis. Verified against the actual schema and real generated
artifacts, not the docs' intent.

## What the artifacts contain

**No table stores source code bodies. None.** Every layer stores identifiers,
paths, line numbers, and short wiring strings only:

| Table | Contents | Code exposure |
|---|---|---|
| `modules` | module name, dir path, manifest deps | structure only |
| `models` / `views` / `view_fields` | model names, view xml_ids, inherit links, field NAMES | identifiers only |
| `symbols` | symbol name, file, kind (`def`/`ref`), line number | identifiers + locations — never the line's text |
| `field_wiring` | field name + `compute`/`related`/`depends` target strings | identifiers only |
| `qweb_*` / `owl_*` / `registry_entry` | template/component/registry names + files | identifiers only |
| `co_change` | file-pair commit co-occurrence counts | git STATISTICS, not diffs or messages |
| `file_rank` | file path + PageRank score | paths only |
| `_meta` | last indexed commit SHA, schema version, symbols scope | one SHA |

`explorer.html` embeds a JSON payload drawn from the same tables (minus
`view_fields`/`qweb`/`owl`/`registry`), plus vendored three.js. It makes zero
external requests by design — self-contained, no fetch/XHR, so opening it
cannot phone home or exfiltrate anything.

## What actually leaks, honestly stated

1. **The complete naming universe.** Every module, model, view, field, symbol
   and file name in the repo. That is real intellectual property: a reader
   learns the product's domain vocabulary, feature surface, and architecture
   without one line of code. Fine for internal colleagues; treat as
   confidential toward external parties.
2. **The absolute repo path** in the payload meta (`"repo": "/home/<user>/..."`)
   — reveals a username/machine layout. Cosmetic, but real.
3. **The last indexed commit SHA** — meaningless without repo access.

## The genuinely sensitive file people share by accident

The sqlite and the HTML live in `<repo-map-dir>` NEXT TO two prose files that
are NOT safe to share:

- `project-memory.md` — accumulated written understanding of the codebase:
  business-logic explanations, branch names, gotchas, analysis notes. This is
  distilled knowledge, far more revealing than any table.
- `architecture-map.md` — same class: prose architecture description.

**Rule: share the two artifact FILES (`explorer.html`, `repo-map.sqlite`),
never the folder.**

## Recommendations by audience

- **Internal BA / PM team**: share both artifact files freely. `explorer.html`
  for eyes, `repo-map.sqlite` for their Claude to query. Nothing in either
  lets them reconstruct code.
- **External party / vendor without NDA**: do not share as-is — the naming
  universe and dependency topology are an architecture blueprint. If it must
  happen, strip first (see below).
- **Public (bug report, demo)**: never the real artifacts; regenerate against
  a fixture repo instead.

## If a stripped-down share export is ever needed

Not implemented today; the sensible shape if demand appears: an
`explorer --share` variant that drops `symbols` and `co_change` from the
payload (the bulk of the naming universe and the only git-derived layer, and
the least useful tables for BA questions) and blanks the `repo` path in meta.
The sqlite equivalent is a copy with those tables dropped. Until then, the
sharing rule above is the control.
