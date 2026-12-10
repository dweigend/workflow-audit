CREATE TABLE IF NOT EXISTS schema_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
INSERT OR IGNORE INTO schema_meta VALUES ('schema_version', '2');

CREATE TABLE IF NOT EXISTS watermarks (
  source_id TEXT PRIMARY KEY,
  cursor_kind TEXT NOT NULL,
  cursor_value TEXT NOT NULL,
  updated_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS threads (
  thread_id TEXT PRIMARY KEY,
  canonical_thread_id TEXT NOT NULL,
  source_id TEXT NOT NULL,
  harness TEXT NOT NULL,
  title TEXT,
  started_at_ms INTEGER NOT NULL,
  ended_at_ms INTEGER,
  updated_at_ms INTEGER NOT NULL,
  parent_thread_id TEXT,
  project_key TEXT,
  worktree_flag INTEGER NOT NULL DEFAULT 0,
  native_session_id TEXT,
  worktree_strategy TEXT,
  worktree_trigger TEXT,
  workspace_root_hash TEXT,
  branch TEXT,
  project_name TEXT,
  repo_key TEXT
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
  context_tokens INTEGER,
  context_direct INTEGER,
  is_verify INTEGER NOT NULL DEFAULT 0,
  tool_name TEXT,
  tool_args_hash TEXT,
  error_hash TEXT,
  result_chars INTEGER,
  result_tokens_est INTEGER,
  result_hash TEXT,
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
CREATE INDEX IF NOT EXISTS idx_span_file_ops_span ON span_file_ops(span_id, op);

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
  review_chain_id TEXT,
  round_source TEXT,
  reviewer_key TEXT,
  new_blockers_r2_plus INTEGER,
  chain_outcome TEXT
);
CREATE INDEX IF NOT EXISTS idx_review_outcomes_parent
  ON review_outcomes(parent_thread_id, started_at_ms);

CREATE TABLE IF NOT EXISTS git_worktrees (
  repo_key TEXT NOT NULL,
  worktree_key TEXT NOT NULL,
  branch TEXT,
  first_seen_ms INTEGER NOT NULL,
  last_seen_ms INTEGER NOT NULL,
  removed_at_ms INTEGER,
  last_commit_ms INTEGER,
  PRIMARY KEY (repo_key, worktree_key)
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
