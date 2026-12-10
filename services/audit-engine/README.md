# Workflow Audit engine

The engine reads the local v2 store and calculates the statistics for the six
[dashboard views](../../README.md#what-it-measures). Run
[ingest](../ingest/README.md) first to populate the store and see how both CLIs
resolve the overlay and data directory.

## Dashboard JSON

```sh
uv run workflow-audit dashboard-view --tab all --window 30d
uv run workflow-audit dashboard-view --tab reviews --window 7d
uv run workflow-audit dashboard-view --thread <thread-id>
```

`--tab` accepts `filters`, `reviews`, `context`, `worktrees`, `files`, `compare`,
`graph`, or `all` (the default). Filter by `--project`, `--harness`, or
`--model`. Windows are `24h`, `7d`, `30d` (the default), and `all`.
`--end-ms` fixes the cutoff to a Unix timestamp in milliseconds. Use `--focus`
to select a thread for the Context breakdown and `--root` to select a Graph
root. `--thread` returns the flythrough, with excerpts when the local sidecar
is present.

Each call prints one JSON object. A missing store returns
`{"unavailable":{"noStore":true}}`. A v1 store returns
`{"unavailable":{"backfillRequired":true}}`.

## Startup inventory

```sh
uv run workflow-audit startup
uv run workflow-audit startup --format json
```

Startup runs independently of ingest. Add a `[startup.NAME]` table per harness
in your overlay with `instruction_paths`, `skill_paths`, `mcp_paths`, and an
optional `budget_chars`. Paths resolve from the overlay. Skill directories are
searched for `SKILL.md`. MCP estimates use locally available tool descriptions
and schemas. Missing or partial enabled-server listings leave the inventory
incomplete.
