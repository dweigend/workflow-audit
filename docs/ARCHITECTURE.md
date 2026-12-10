# Architecture

Workflow Audit reads local coding-agent logs and Git history, imports structured
events into SQLite, and serves six dashboard views. Startup inventory runs
independently of the session store.

## Ingest v2

[`workflow-ingest run`](../services/ingest/README.md) reads the configured
sources, resolves canonical thread IDs, and derives signals such as verification
calls, context measurements, file operations, and review outcomes. Each source
commits its observations and cursor together. The
[SQL schema](../services/ingest/src/workflow_ingest/schema.sql) defines the store.

The optional local FTS5 sidecar holds transcript excerpts and diffs. The core
store holds structured telemetry. Both databases live outside Git worktrees.

## Audit Engine v3

[`workflow-audit dashboard-view`](../services/audit-engine/README.md) opens the v2
store read-only. Each tab has one projection. Reviews reads outcomes, Context
measures friction by context size, Worktrees relates write activity across
lanes, Files summarizes edits, Compare shows associations, and Graph follows
delegation. The per-thread flythrough combines stored telemetry with excerpts
from the sidecar when present. The engine computes the statistics and emits JSON.

`workflow-audit startup` measures configured instructions, skills, and locally
available MCP tool schemas against a character budget.

## Dashboard

The v3 dashboard uses [server-ui v0.7.0](DESIGN.md). SvelteKit server loads
read the engine JSON. Pages own UI copy, route-local modules own their page
logic, and `src/lib` holds reusable code. The checked-in
[fixture](../apps/dashboard/fixtures/dashboard.json) supplies anonymized example
data and empty states for the v3 dashboard.
