# Dashboard (M3)

SvelteKit shell for Workflow Audit. It presents M2 insight views and forensics
drilldowns alongside read-only thread and orchestration evidence graphs.

```sh
bun install            # standalone; links @workflow-audit/contracts from ../../packages/contracts/ts
bun run dev            # http://localhost:5173
bun run check          # svelte-kit sync + strict svelte-check
bun run build && bun run start -- --data-dir <dir> [--overlay <dir>]
```

`bun run start` binds `127.0.0.1` (port `3000`, or `PORT`). Set `HOST` explicitly to
listen on another interface.

## Routes

| Route           | Purpose                                                                                                                                                                                                                                                                                                                                                                     |
| --------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/`             | Insight-first overview (V1 Review Impact, V2 Context Pareto, V3 Worktree Lanes, V4 Explorer & Funnel) backed by M2 (`workflow-audit dashboard-view`) with an interactive Forensics drawer.                                                                                                                                                                                  |
| `/graph`        | Thread & evidence graph entry listing audited threads with search, harness filter, findings counts, and token bars.                                                                                                                                                                                                                                                         |
| `/threads/[id]` | Full-height, read-only Svelte Flow canvas laid out by ELK in a Web Worker. Collapsible `loop_cluster` nodes, Cache / Fresh / Output token bars, edge width from `contextDeltaTokens`, parallel edges and self-loops kept distinct, `requestedModel` vs `executedModel` (unknown when missing), a regime-versioned review inspector, a keyboard node list, and Mermaid copy. |

The server accepts HTTP Host headers for `localhost`, `127.0.0.1`, and `[::1]`.
Set `WORKFLOW_AUDIT_ALLOWED_HOSTS` to a comma-separated list of additional
hostnames or IP literals if needed.

## Data

Insight and forensics API endpoints (`/api/insights`, `/api/forensics/[threadId]`)
delegate computation to M2 (`workflow-audit dashboard-view`, resolved via
`WORKFLOW_AUDIT_BIN`, the repository `.venv/bin/workflow-audit`, or `PATH`).
Graph and thread detail routes open `ingest.sqlite` and `audit.sqlite` strictly
read-only per request and close both afterwards, following
[`docs/STORE_SCHEMA.md`](../../docs/STORE_SCHEMA.md). The data directory comes from
`--data-dir`, then `WORKFLOW_AUDIT_DATA_DIR`, then `data_dir` in the overlay's
`config.toml` (relative paths start in the overlay directory), then
`${XDG_DATA_HOME:-$HOME/.local/share}/workflow-audit/`. Stored JSON is validated
against the M0 v1 schemas on entry.

Review-regime definitions come from the default profile in
`services/audit-engine/profiles/default.toml` plus `profiles/*.toml` in the overlay:
`--overlay`, then `WORKFLOW_AUDIT_OVERLAY_DIR`, then
`${XDG_CONFIG_HOME:-$HOME/.config}/workflow-audit/`.

Without a readable store, the dashboard falls back to anonymized public fixtures
in `packages/contracts/fixtures` and `src/lib/server/insights-fixture.ts`.

Set `WORKFLOW_AUDIT_DEEP_LINK_TEMPLATE` (for example
`example-harness://thread/{threadId}`) to show an "Open in harness" link.

## Token bars

`Cache` is `cacheReadTokens`. `Fresh` uses the span's explicit
`inputIncludesCache` flag first (falling back to harness semantics only when
unknown): `max(0, inputTokens - cacheReadTokens - cacheCreationTokens)` when
inclusive, or `inputTokens` when exclusive. `Output` is `outputTokens`.
