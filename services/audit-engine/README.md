# Audit engine

The Tier 0 engine reads the local v1 ingest store through a read-only SQLite
connection. Each run publishes findings, execution graphs, orchestration trees,
thread scores and startup measurements in a single transaction in `audit.sqlite`.
Collectors and startup inventory files supply the evidence. The engine runs
locally and makes no model or network requests.

From the repository root, after populating the ingest store:

```sh
uv run --project services/audit-engine workflow-audit run --window 7d --format json
uv run --project services/audit-engine workflow-audit thread example-thread --mermaid
uv run --project services/audit-engine workflow-audit startup --overlay ./local-config
```

`run` defaults to Markdown and a rolling seven-day window. Hours, days and weeks
use the suffixes `h`, `d` and `w`. `thread` exports the latest stored graph and
prefers the orchestration tree for its root. If no graph has been stored for the
thread, it reads that thread and its delegation family from ingest. Mermaid
shows a connected excerpt of at most 299 UTF-8 bytes. The database holds the full
graph in M0 wire format. `startup` measures startup inputs independently of ingest
and accepts `--format json`. Budget findings are report data and do not change the
command's exit status.

## Configuration

The built-in [policy profile](profiles/default.toml) and detector defaults are
overridden by the local overlay. Overlay directory precedence is `--overlay`,
`WORKFLOW_AUDIT_OVERLAY_DIR`, then `${XDG_CONFIG_HOME:-$HOME/.config}/workflow-audit`.
Data directory precedence is `--data-dir`, `WORKFLOW_AUDIT_DATA_DIR`, overlay
`data_dir`, then
`${XDG_DATA_HOME:-$HOME/.local/share}/workflow-audit`.

The overlay's `profiles/*.toml` files use the M0 PolicyProfile shape and are
indexed by ID and version. `config.toml` may select a `profile` and
`profile_version`. Omitting the version selects the latest for the requested ID.
`--profile` overrides the selection. A recorded historical review references its
own profile ID and version.

An example `config.toml` for one configured harness:

```toml
window = "7d"

[rules]
cache_ratio_drop = 0.30
context_spike_tokens = 8000
tool_cycle_max_width = 4
oversized_tool_output_tokens = 8000
delegation_fan_out = 4
child_context_tokens = 100000
orchestrator_context_tokens = 150000
orchestrator_turns = 40
worktrees_per_project = 3
handoff_min_reduction = 0.10
outlier_fraction = 0.20

[startup.example-harness]
instruction_paths = ["example/AGENTS.md"]
skill_paths = ["example/skills"]
mcp_paths = ["example/mcp.toml", "example/tools-list.json"]
budget_chars = 3000
```

Relative startup paths resolve from the overlay. Skill paths accept files or
directories searched for `SKILL.md`, including symlinked packages counted once.
Measurements count decoded characters and
the entire frontmatter body between delimiters. Local MCP files can supply
`mcpServers` or `mcp_servers` registries (with optional inline `tools`), or
`tools/list` responses named by a top-level `server` field or filename
stem. Disabled servers are excluded. Enabled servers without a listing have
unknown tool counts. Listings merge by server and tool name. Any response with a
nonempty `nextCursor` marks the inventory incomplete. Totals cover the observed
schemas. MCP
estimates round compact JSON schema and description length up at four characters
per token. Startup totals add estimated instruction and skill tokens to the MCP
estimate and check both token budgets from the selected profile.

## Detector inputs

The engine uses the indexed M1 columns and validates canonical span and summary
JSON. Producers can supply additional structured metrics in a JSON object in
M0 `trace.detail`. The detail fields below preserve the v1 span schema.

| Signal | Producer fields |
| --- | --- |
| Context bloat and cache | `contextDeltaTokens` overrides the difference between observed turn context totals. `inputIncludesCache` overrides token accounting. Each span uses its own harness. Codex and Antigravity default to inclusive input. Other harnesses add cache reads and writes to fresh input. |
| Duplicate fetches and tool cycles | `tool_args_hash`, `tool_name`, optional `toolAccess` of `read`, `write` or `unknown`. Unclassified calls that might mutate state reset duplicate-fetch tracking. Tool cycles compare consecutive tool-name and argument signatures. |
| Interrupts and other friction | Span kinds `interrupt`, `user_interrupt`, `approval_rejected` and `correction_turn`, active guard events and Git revert records. Reverts use a repository scope because Git commits carry no thread ID. |
| Review regimes | Span kinds `review`, `council_seat`, `review_verdict` and `revision`. Use `profile` (an M0 ProfileRef), `reviewId` to correlate a review across threads or revisions, `seat`, `verdict`, `expectedHeadSha`, and `score` and `round` for score-based regimes. Without `reviewId`, evidence groups by candidate SHA. An explicit `revision` event updates the active revision for that group. Strict profiles require an expected head observed in `trace.detail` or CI evidence bound to the current revision. CI, verification, targeted probes and code inference retain their M0 evidence kinds. |
| Corrections | Span kinds `correction_attempt`, `correction_batch` and `full_verification`. Use `reviewId`, `check`, `batchId`, `changedFileCount`, `unrequestedTestEdits`, and `fullVerification` on verification spans. Delegation roles `verify`, `verification`, `screenshot` and `pre_review` identify separate preparation before panel review when the preparation and seats share a review ID or candidate SHA. |
| Decision and technical stops | A `review_interview` carries `question`, `userDecision`, `followUpTask` and optional cross-thread `evidenceRefs`. A `technical_stop` can carry `reason`. |

Limits and findings use evidence observed in the requested audit window.
Worktree counts measure overlapping thread lifetimes with the same project key.
Waste estimates use observed cache drops, context spikes and redundant tool
output, capped at the measured token total. Thread rankings combine waste ratio,
warning and error counts, and loop count. Only positive-scoring threads qualify
for the configured top fraction.

Standard M1 delegation rows provide fan-out and review timing. Delegation and
subagent spans can supply a larger fan-out count when some rows are missing. A
review role or a review-kind span in the child identifies a review delegation.
Overlapping review delegations under one parent count as a single observed round.
A missing completion keeps a round open through the audit window. These signals
describe delegation activity. The structured governance fields above are the
producer contract for the post-merge M1 and M2 integration, where evidence can
identify individual reviews, revisions, and seat verdicts.
