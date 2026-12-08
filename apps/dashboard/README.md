# Dashboard (M3)

SvelteKit shell for Workflow Audit. It moves from macro token and startup-budget
trends to read-only single-thread and orchestration graphs with their evidence.

```sh
bun install            # standalone; links @workflow-audit/contracts from ../../packages/contracts/ts
bun run dev            # http://localhost:5173
bun run check          # svelte-check (strict) + focused tests
bun run build && bun run start -- --data-dir <dir>
```

## Routes

| Route | Purpose |
| --- | --- |
| `/` | Token burn, waste share, cache hit rate by harness, startup context and MCP overhead against budget, tokens per integrated commit, and a filterable outlier table. |
| `/threads/[id]` | Read-only Svelte Flow canvas laid out by ELK in a Web Worker. Collapsible `loop_cluster` nodes, labeled Cache / Fresh / Output token bars, edge width from `contextDeltaTokens`, `requestedModel` vs `executedModel` badges, a regime-versioned review and `review_interview` inspector, a keyboard evidence list, and compact Mermaid copy. |
| `/skills/analyze`, `/skills/create` | Reserved for M4 and M5. |

## Data

The server reads `ingest.sqlite` and `audit.sqlite` strictly read-only, following
[`docs/STORE_SCHEMA.md`](../../docs/STORE_SCHEMA.md). The data directory comes from
`--data-dir`, then `WORKFLOW_AUDIT_DATA_DIR`, then
`${XDG_DATA_HOME:-$HOME/.local/share}/workflow-audit/`. Stored JSON is validated
against the M0 v1 schemas on entry. The store needs the Bun runtime (`bun:sqlite`).

Without a readable store, the dashboard falls back to the anonymized fixtures in
`packages/contracts/fixtures`. Fixtures carry no daily metrics, so fixture mode adds
deterministic synthetic daily series and startup audits and labels them as synthetic.

Set `WORKFLOW_AUDIT_DEEP_LINK_TEMPLATE` (for example
`example-harness://thread/{threadId}`) to show an "Open in harness" link.

## Token bars

`Cache` is `cacheReadTokens`. `Fresh` is `inputTokens - cacheReadTokens` when input
includes cache reads, otherwise all of `inputTokens`. `Output` is `outputTokens`.
