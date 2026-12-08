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

CREATE TABLE IF NOT EXISTS diagnoses (
  run_id TEXT NOT NULL,
  thread_id TEXT NOT NULL,
  task TEXT NOT NULL,
  PRIMARY KEY (run_id, thread_id, task)
);
