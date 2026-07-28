# Memory-layer templates

## modules/<module>.md

```markdown
# <module> — summary
- written_at_commit: <sha7>
- purpose: <one sentence: what this module does for the business>
- key_models: <model — one clause each on responsibility>
- key_views/UI: <main screens/reports it owns or extends>
- inbound deps: <who depends on it (from module-impact)>
- outbound deps: <its own depends list>
- gotchas: <non-obvious behavior, ordering constraints, known bugs — file:line pointers>
```

## project-memory.md entry

```markdown
## [YYYY-MM-DD] <short title>
- fact: <the durable, non-obvious fact>
- evidence: <file:line or command output that proves it>
- why it matters: <the mistake this prevents>
```
