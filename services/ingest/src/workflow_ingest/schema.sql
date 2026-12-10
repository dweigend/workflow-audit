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
  native_session_id TEXT, -- v1 addition
  worktree_strategy TEXT, -- v1 addition
  worktree_trigger TEXT, -- v1 addition
  workspace_root_hash TEXT, -- v1 addition
  branch TEXT, -- v1 addition
  project_name TEXT, -- v1 addition
  repo_key TEXT -- v1 addition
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
  result_chars INTEGER, -- v1 addition
  result_tokens_est INTEGER, -- v1 addition
  result_hash TEXT, -- v1 addition
  result_repr TEXT, -- v1 addition
  exit_code INTEGER, -- v1 addition
  input_includes_cache INTEGER, -- v1 addition
  verify_kind TEXT -- v1 addition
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
CREATE INDEX IF NOT EXISTS idx_span_file_ops_span ON span_file_ops(span_id, op);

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
CREATE INDEX IF NOT EXISTS idx_delegations_child ON delegations(child_thread_id);

CREATE TABLE IF NOT EXISTS review_outcomes (
  thread_id TEXT PRIMARY KEY,
  parent_thread_id TEXT,
  reviewer_model TEXT,
  implementer_model TEXT,
  round_index INTEGER,
  verdict TEXT NOT NULL,
  score_10 REAL,
  blocker_count INTEGER,
  started_at_ms INTEGER,
  completed_at_ms INTEGER,
  review_chain_id TEXT, -- v1 addition
  round_source TEXT, -- v1 addition
  reviewer_key TEXT, -- v1 addition
  new_blockers_r2_plus INTEGER, -- v1 addition
  chain_outcome TEXT -- v1 addition
);
CREATE INDEX IF NOT EXISTS idx_review_outcomes_parent
  ON review_outcomes(parent_thread_id, started_at_ms);

CREATE TABLE IF NOT EXISTS git_branch_lanes (
  repo_key TEXT NOT NULL,
  lane_id TEXT NOT NULL,
  branch TEXT,
  base_sha TEXT,
  head_sha TEXT,
  worktree_path_hash TEXT,
  created_at_ms INTEGER,
  merged_at_ms INTEGER,
  branch_deleted_at_ms INTEGER,
  worktree_removed_at_ms INTEGER,
  status TEXT NOT NULL,
  commit_count INTEGER NOT NULL DEFAULT 0,
  net_loc INTEGER,
  is_read_only INTEGER,
  thread_id TEXT,
  PRIMARY KEY (repo_key, lane_id)
);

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
  files_changed INTEGER, -- v1 addition
  insertions INTEGER, -- v1 addition
  deletions INTEGER, -- v1 addition
  prod_insertions INTEGER, -- v1 addition
  prod_deletions INTEGER, -- v1 addition
  test_insertions INTEGER, -- v1 addition
  test_deletions INTEGER, -- v1 addition
  repo_root_hash TEXT, -- v1 addition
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
