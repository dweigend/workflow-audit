# Store Schema & Overlay Layering Contract (v1)

This document defines the shared local SQLite storage contract and configuration layering used across `M1` (`services/ingest`), `M2` (`services/audit-engine`), `M3` (`apps/dashboard`), and `M4` (`services/skill-analyzer`).

## 1. Three-Layer Configuration Precedence

All CLIs (`workflow-ingest`, `workflow-audit`, `skill-cli`) and the dashboard BFF resolve configuration in the following order (later wins):

1. **Core defaults** shipped in the public repository.
2. **Private overlay** from `--overlay <dir>`, else `WORKFLOW_AUDIT_OVERLAY_DIR`, else `${XDG_CONFIG_HOME:-$HOME/.config}/workflow-audit/`.
   - `config.toml`: source paths, enabled adapters, harness startup budgets, model routing, dashboard options.
   - `profiles/*.toml`: custom policy and review-regime profiles conforming to M0 `PolicyProfile`.
3. **CLI flags / process environment overrides** (`WORKFLOW_AUDIT_DATA_DIR`, `--data-dir`, `--window`, etc.).

Runtime data lives strictly outside Git under `--data-dir`, else `WORKFLOW_AUDIT_DATA_DIR`, else `${XDG_DATA_HOME:-$HOME/.local/share}/workflow-audit/`:

- `ingest.sqlite` — written exclusively by `M1`; opened `mode=ro` by `M2`, `M3`, `M4`.
- `audit.sqlite` — written exclusively by `M2`; opened `mode=ro` by `M3`, `M4`.
- `archives/` — compaction-safe incremental snapshots written exclusively by `M1`.

## 2. `ingest.sqlite` (Owned by `M1`, SQLite WAL)

`threads.summary_json`, `spans.span_json`, and `artifact_manifests.manifest_json`
store canonical M0 v1 wire JSON. The context and guard payloads and the
provenance collections are M1-owned, allowlisted JSON. Provenance collections
hold skill and instruction identifiers or metadata. Prompt bodies and raw
transcript content stay in the source. M2 reads thread lineage from both
`threads.parent_thread_id` and `delegations`.

M1 creates missing tables and indexes and adds missing columns in a single
transaction when it opens a v1 ingest store. Legacy rows keep their values
and have NULL in the new columns.

- `spans` can record result size in characters, estimated result tokens, the
  hash and representation of the recorded result, and the process exit code
  when available. `input_includes_cache` mirrors the optional
  `tokenUsage.inputIncludesCache` wire flag as 1, 0, or NULL. T3 Claude
  provider turns report inclusive input. Native Claude input is fresh input,
  with cache reads and writes recorded separately.
- `threads` can record native session identity, worktree strategy and trigger,
  and a workspace root hash.
- `span_file_ops` stores file activity per span and repository-relative path,
  with optional line counts and hunk fingerprints. `thread_provenance` records
  prompt hashes, skill availability and loading, and expected and observed
  instruction delivery. A NULL collection indicates unknown evidence.
- `git_commits` can record file counts, total and production/test line
  changes, and a repository root hash. `git_commit_files` stores per-file
  changes and file classes by repository and commit.

```sql
CREATE TABLE IF NOT EXISTS schema_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
); -- key='schema_version', value='1'

CREATE TABLE IF NOT EXISTS watermarks (
  source_id TEXT PRIMARY KEY,
  cursor_kind TEXT NOT NULL,
  cursor_value TEXT NOT NULL,
  updated_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS threads (
  thread_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  harness TEXT NOT NULL,
  title TEXT,
  started_at_ms INTEGER NOT NULL,
  ended_at_ms INTEGER,
  updated_at_ms INTEGER NOT NULL,
  parent_thread_id TEXT,
  project_key TEXT,
  worktree_flag INTEGER NOT NULL DEFAULT 0,
  summary_json TEXT NOT NULL, -- M0 ThreadSummary wire JSON
  native_session_id TEXT,
  worktree_strategy TEXT,
  worktree_trigger TEXT,
  workspace_root_hash TEXT
);

CREATE TABLE IF NOT EXISTS spans (
  span_id TEXT PRIMARY KEY,
  thread_id TEXT NOT NULL,
  parent_span_id TEXT,
  source_id TEXT NOT NULL,
  harness TEXT NOT NULL,
  kind TEXT NOT NULL,
  started_at_ms INTEGER NOT NULL,
  duration_ms INTEGER,
  requested_model TEXT,
  executed_model TEXT,
  input_tokens INTEGER,
  output_tokens INTEGER,
  cache_read_tokens INTEGER,
  cache_write_tokens INTEGER,
  context_total_tokens INTEGER,
  tool_name TEXT,
  tool_args_hash TEXT,
  error_hash TEXT,
  span_json TEXT NOT NULL, -- M0 NormalizedSpan wire JSON
  result_chars INTEGER,
  result_tokens_est INTEGER,
  result_hash TEXT,
  result_repr TEXT,
  exit_code INTEGER,
  input_includes_cache INTEGER
);
CREATE INDEX IF NOT EXISTS idx_spans_thread_time ON spans(thread_id, started_at_ms);
CREATE INDEX IF NOT EXISTS idx_spans_time ON spans(started_at_ms, span_id);

CREATE TABLE IF NOT EXISTS span_file_ops (
  op_id TEXT PRIMARY KEY,
  span_id TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  rel_path TEXT NOT NULL,
  op TEXT NOT NULL,
  file_class TEXT NOT NULL,
  lines_added INTEGER,
  lines_deleted INTEGER,
  hunk_hash TEXT
);
CREATE INDEX IF NOT EXISTS idx_span_file_ops_thread_path ON span_file_ops(thread_id, rel_path);
CREATE INDEX IF NOT EXISTS idx_span_file_ops_path ON span_file_ops(rel_path);

CREATE TABLE IF NOT EXISTS thread_provenance (
  thread_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL,
  system_prompt_hash TEXT,
  meta_prompt_hash TEXT,
  skills_available_json TEXT,
  skills_loaded_json TEXT,
  expected_instructions_json TEXT,
  delivered_instructions_json TEXT,
  delivery_gap_flag INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS delegations (
  delegation_id TEXT PRIMARY KEY,
  parent_thread_id TEXT NOT NULL,
  child_thread_id TEXT NOT NULL,
  origin TEXT,
  role TEXT,
  status TEXT,
  started_at_ms INTEGER,
  completed_at_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_delegations_parent ON delegations(parent_thread_id);

CREATE TABLE IF NOT EXISTS context_events (
  event_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL, -- 'context_transfer' | 'context_handoff'
  source_thread_id TEXT NOT NULL,
  target_thread_id TEXT,
  strategy TEXT,
  status TEXT,
  occurred_at_ms INTEGER NOT NULL,
  context_before_tokens INTEGER,
  context_after_tokens INTEGER,
  payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS guard_events (
  event_id TEXT PRIMARY KEY,
  occurred_at_ms INTEGER NOT NULL,
  mode TEXT NOT NULL, -- 'ACT' | 'DRY'
  level TEXT NOT NULL, -- 'warn' | 'stop'
  scope TEXT NOT NULL,
  thread_id TEXT,
  kind TEXT,
  payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS git_commits (
  repo_key TEXT NOT NULL,
  commit_sha TEXT NOT NULL,
  branch TEXT,
  committed_at_ms INTEGER NOT NULL,
  is_mainline INTEGER NOT NULL DEFAULT 0,
  is_revert INTEGER NOT NULL DEFAULT 0,
  files_changed INTEGER,
  insertions INTEGER,
  deletions INTEGER,
  prod_insertions INTEGER,
  prod_deletions INTEGER,
  test_insertions INTEGER,
  test_deletions INTEGER,
  repo_root_hash TEXT,
  PRIMARY KEY (repo_key, commit_sha)
);

CREATE TABLE IF NOT EXISTS git_commit_files (
  repo_key TEXT NOT NULL,
  commit_sha TEXT NOT NULL,
  rel_path TEXT NOT NULL,
  file_class TEXT NOT NULL,
  insertions INTEGER,
  deletions INTEGER,
  PRIMARY KEY (repo_key, commit_sha, rel_path)
);

CREATE TABLE IF NOT EXISTS artifact_manifests (
  manifest_id TEXT PRIMARY KEY,
  captured_at_ms INTEGER NOT NULL,
  manifest_json TEXT NOT NULL -- M0 SkillArtifactManifest wire JSON
);
```

## 3. `audit.sqlite` (Owned by `M2`, SQLite WAL)

```sql
CREATE TABLE IF NOT EXISTS schema_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
); -- key='schema_version', value='1'

CREATE TABLE IF NOT EXISTS audit_runs (
  run_id TEXT PRIMARY KEY,
  started_at_ms INTEGER NOT NULL,
  completed_at_ms INTEGER,
  window_start_ms INTEGER,
  window_end_ms INTEGER,
  profile_id TEXT NOT NULL,
  tier_max INTEGER NOT NULL,
  summary_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS findings (
  finding_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  rule_id TEXT NOT NULL,
  tier INTEGER NOT NULL,
  severity TEXT NOT NULL,
  category TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  harness TEXT,
  review_regime_id TEXT,
  finding_json TEXT NOT NULL -- M0 AuditFinding wire JSON
);
CREATE INDEX IF NOT EXISTS idx_findings_run_sev ON findings(run_id, severity);
CREATE INDEX IF NOT EXISTS idx_findings_thread ON findings(thread_id);

CREATE TABLE IF NOT EXISTS graphs (
  graph_id TEXT PRIMARY KEY,
  run_id TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  kind TEXT NOT NULL, -- 'single_thread' | 'orchestration_tree'
  mermaid_compact TEXT NOT NULL,
  graph_json TEXT NOT NULL -- M0 GraphIR (single_thread) or OrchestrationTree wire JSON
);
CREATE INDEX IF NOT EXISTS idx_graphs_run_thread ON graphs(run_id, thread_id);

CREATE TABLE IF NOT EXISTS thread_scores (
  run_id TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  harness TEXT NOT NULL,
  total_tokens INTEGER NOT NULL,
  cache_read_tokens INTEGER NOT NULL,
  waste_tokens_est INTEGER NOT NULL,
  waste_ratio REAL NOT NULL,
  outlier_score REAL NOT NULL,
  loop_count INTEGER NOT NULL,
  finding_count INTEGER NOT NULL,
  PRIMARY KEY (run_id, thread_id)
);

CREATE TABLE IF NOT EXISTS startup_audits (
  run_id TEXT NOT NULL,
  harness TEXT NOT NULL,
  captured_at_ms INTEGER NOT NULL,
  instruction_chars INTEGER NOT NULL,
  skill_frontmatter_chars INTEGER NOT NULL,
  mcp_tool_count INTEGER NOT NULL,
  mcp_schema_tokens_est INTEGER NOT NULL,
  budget_chars INTEGER,
  over_budget INTEGER NOT NULL,
  detail_json TEXT NOT NULL,
  PRIMARY KEY (run_id, harness)
);
```
