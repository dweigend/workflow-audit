# Dashboard (M3)

SvelteKit shell for Workflow Audit. It moves from macro token and startup-budget
trends to read-only single-thread and orchestration graphs with their evidence.

```sh
bun install            # standalone; links @workflow-audit/contracts from ../../packages/contracts/ts
bun run dev            # http://localhost:5173
bun run check          # svelte-check (strict) + focused tests
bun run build && bun run start -- --data-dir <dir> [--overlay <dir>]
```

`bun run start` binds `127.0.0.1` (port `3000`, or `PORT`). Set `HOST` explicitly to
listen on another interface.

## Routes

| Route | Purpose |
| --- | --- |
| `/` | Headline totals, a sortable outlier table, token burn, waste share, cache hit rate, startup context against budget, and tokens per integrated commit. Windows are 7, 14, or 28 UTC calendar days. |
| `/threads/[id]` | Full-height, read-only Svelte Flow canvas laid out by ELK in a Web Worker. Collapsible `loop_cluster` nodes, Cache / Fresh / Output token bars, edge width from `contextDeltaTokens`, parallel edges and self-loops kept distinct, `requestedModel` vs `executedModel` (unknown when missing), a regime-versioned review inspector, a keyboard node list, and Mermaid copy. |

The server accepts HTTP Host headers for `localhost`, `127.0.0.1`, and `[::1]`.
Set `WORKFLOW_AUDIT_ALLOWED_HOSTS` to a comma-separated list of additional
hostnames or IP literals if needed.

## Data

The server opens `ingest.sqlite` and `audit.sqlite` strictly read-only for each
request and closes both afterwards, so new ingest and audit runs show up on reload. It follows
[`docs/STORE_SCHEMA.md`](../../docs/STORE_SCHEMA.md). The data directory comes from
`--data-dir`, then `WORKFLOW_AUDIT_DATA_DIR`, then `data_dir` in the overlay's
`config.toml` (relative paths start in the overlay directory), then
`${XDG_DATA_HOME:-$HOME/.local/share}/workflow-audit/`. Stored JSON is validated
against the M0 v1 schemas on entry. The store needs the Bun runtime (`bun:sqlite`).

Daily series sum spans by their own UTC start day, over the 28 days ending at the
latest audit run's window end. The waste share divides estimated waste by tokens of
threads that run scored within its audit window. Startup budget verdicts come from `startup_audits.over_budget`,
and thread Mermaid from `graphs.mermaid_compact`.

Review-regime definitions come from the default profile in
`services/audit-engine/profiles/default.toml` plus `profiles/*.toml` in the overlay:
`--overlay`, then `WORKFLOW_AUDIT_OVERLAY_DIR`, then
`${XDG_CONFIG_HOME:-$HOME/.config}/workflow-audit/`.

Without a readable store, the dashboard falls back to the anonymized fixtures in
`packages/contracts/fixtures`. Fixtures carry no daily metrics, so fixture mode adds
deterministic synthetic daily series and startup audits and labels them as synthetic.

Set `WORKFLOW_AUDIT_DEEP_LINK_TEMPLATE` (for example
`example-harness://thread/{threadId}`) to show an "Open in harness" link.

## Token bars

`Cache` is `cacheReadTokens`. `Fresh` is `inputTokens - cacheReadTokens` when input
includes cache reads, otherwise all of `inputTokens`. `Output` is `outputTokens`.
