import { afterAll, expect, test } from "bun:test";
import { Database } from "bun:sqlite";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { PolicyProfile } from "@workflow-audit/contracts";
import fixture from "../../../../../packages/contracts/fixtures/orchestration.json";
import single from "../../../../../packages/contracts/fixtures/single-thread.json";
import { withSqliteDataset } from "./sqlite-source.ts";

const dir = mkdtempSync(join(tmpdir(), "workflow-audit-dashboard-"));
afterAll(() => rmSync(dir, { recursive: true, force: true }));
const profiles = fixture.PolicyProfile as unknown as PolicyProfile[];
const midnight = Date.UTC(2026, 0, 2);

function seed() {
  const thread = single.ThreadSummary[0]!;
  const tree = fixture.OrchestrationTree[0]!;
  const [parent, child] = tree.threads;
  const ingest = new Database(join(dir, "ingest.sqlite"));
  ingest.run("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)");
  ingest.run("INSERT INTO schema_meta VALUES ('schema_version', '1')");
  ingest.run("CREATE TABLE threads (thread_id TEXT PRIMARY KEY, harness TEXT, title TEXT, started_at_ms INTEGER, parent_thread_id TEXT, summary_json TEXT)");
  ingest.run("INSERT INTO threads VALUES (?, ?, ?, ?, NULL, ?)", [thread.threadId, thread.harness, thread.title, thread.startedAtMs, JSON.stringify(thread)]);
  for (const member of [parent!, child!]) {
    ingest.run("INSERT INTO threads VALUES (?, ?, ?, ?, NULL, ?)", [member.threadId, member.harness, member.title ?? null, member.startedAtMs, JSON.stringify(member)]);
  }
  ingest.run("CREATE TABLE delegations (delegation_id TEXT, parent_thread_id TEXT, child_thread_id TEXT, started_at_ms INTEGER)");
  ingest.run("INSERT INTO delegations VALUES ('delegate', ?, ?, ?)", [parent!.threadId, child!.threadId, midnight]);
  ingest.run("CREATE TABLE guard_events (event_id TEXT, thread_id TEXT, mode TEXT, level TEXT, scope TEXT, kind TEXT)");
  ingest.run("CREATE TABLE context_events (event_id TEXT, source_thread_id TEXT, target_thread_id TEXT, kind TEXT, strategy TEXT, status TEXT, context_before_tokens INTEGER, context_after_tokens INTEGER)");
  ingest.run("CREATE TABLE spans (thread_id TEXT, harness TEXT, started_at_ms INTEGER, input_tokens INTEGER, cache_read_tokens INTEGER, output_tokens INTEGER, span_json TEXT)");
  const insert = ingest.prepare("INSERT INTO spans VALUES (?, ?, ?, ?, ?, ?, ?)");
  for (const span of single.NormalizedSpan) insert.run(span.threadId, thread.harness, span.startedAtMs, null, null, null, JSON.stringify(span));
  // The same thread keeps working across UTC midnight.
  for (const [offset, input, cache, output] of [[-60_000, 100, 40, 10], [60_000, 200, 0, 20], [60_001, 50, 0, 0]] as const) {
    const span = { ...single.NormalizedSpan[0]!, id: `late${offset}`, startedAtMs: midnight + offset };
    insert.run(thread.threadId, thread.harness, span.startedAtMs, input, cache, output, JSON.stringify(span));
  }
  ingest.run("CREATE TABLE git_commits (committed_at_ms INTEGER, is_mainline INTEGER, is_revert INTEGER)");
  ingest.close();

  const audit = new Database(join(dir, "audit.sqlite"));
  audit.run("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)");
  audit.run("INSERT INTO schema_meta VALUES ('schema_version', '1')");
  audit.run("CREATE TABLE audit_runs (run_id TEXT PRIMARY KEY, completed_at_ms INTEGER, window_start_ms INTEGER, window_end_ms INTEGER)");
  audit.run("INSERT INTO audit_runs VALUES ('run-1', 1, ?, ?)", [midnight, midnight + 60_000]);
  audit.run("CREATE TABLE graphs (run_id TEXT, thread_id TEXT, kind TEXT, mermaid_compact TEXT, graph_json TEXT)");
  audit.run("INSERT INTO graphs VALUES ('run-1', ?, 'single_thread', 'flowchart TD\n  stored', ?)", [thread.threadId, JSON.stringify(single.GraphIR[0])]);
  for (const member of [parent!, child!]) {
    audit.run("INSERT INTO graphs VALUES ('run-1', ?, 'single_thread', 'flowchart TD', ?)", [member.threadId, JSON.stringify(single.GraphIR[0])]);
  }
  audit.run("INSERT INTO graphs VALUES ('run-1', ?, 'orchestration_tree', 'flowchart TD', ?)", [parent!.threadId, JSON.stringify(tree)]);
  audit.run("CREATE TABLE findings (run_id TEXT, thread_id TEXT, finding_json TEXT)");
  audit.run(
    "CREATE TABLE thread_scores (run_id TEXT, thread_id TEXT, harness TEXT, total_tokens INTEGER, cache_read_tokens INTEGER, waste_tokens_est INTEGER, waste_ratio REAL, outlier_score REAL, loop_count INTEGER, finding_count INTEGER)",
  );
  audit.run("INSERT INTO thread_scores VALUES ('run-1', ?, ?, 330, 40, 33, 0.1, 0.4, 1, 0)", [thread.threadId, thread.harness]);
  audit.run("INSERT INTO thread_scores VALUES ('run-1', ?, ?, 0, 0, 0, 0, 0, 0, 0)", [parent!.threadId, parent!.harness]);
  audit.run(
    "CREATE TABLE startup_audits (run_id TEXT, harness TEXT, instruction_chars INTEGER, skill_frontmatter_chars INTEGER, mcp_tool_count INTEGER, mcp_schema_tokens_est INTEGER, budget_chars INTEGER, over_budget INTEGER, detail_json TEXT)",
  );
  // The engine's verdict wins even when the dashboard's token estimate stays under budget.
  audit.run("INSERT INTO startup_audits VALUES ('run-1', ?, 40, 0, 0, 0, NULL, 1, ?)", [thread.harness, JSON.stringify({ limits: { startupTokens: 1000 } })]);
  audit.close();
}

test("a missing store reports a reason so the BFF falls back to fixtures", async () => {
  expect(await withSqliteDataset(join(dir, "absent"), [], () => null)).toEqual({ reason: "no local store found" });
});

test("a present store is read through validated contracts without being modified", async () => {
  seed();
  const result = await withSqliteDataset(dir, profiles, (dataset) => ({ source: dataset.source, detail: dataset.thread("example-single"), unknown: dataset.thread("unknown-thread"), parent: dataset.thread("example-parent"), child: dataset.thread("example-builder") }));
  if (!("value" in result)) throw new Error(result.reason);
  const { source, detail, unknown, parent, child } = result.value;
  expect(detail?.graph.nodes).toHaveLength(6);
  expect(detail?.spans.find((s) => s.id === "example-llm")?.executedModel).toBe("example-model-b");
  expect(detail?.mermaid).toBe("flowchart TD\n  stored");
  expect(detail?.profiles).toBe(profiles);
  expect(source).toEqual({ kind: "sqlite", runId: "run-1" });
  expect(unknown).toBeNull();
  expect(parent?.graphKind).toBe("orchestration_tree");
  expect(child?.graphKind).toBe("orchestration_tree");
  expect(child?.focusNodeIds).toEqual(["02-builder"]);
});

test("each read sees the latest store, buckets spans by UTC day, and passes over_budget through", async () => {
  const read = () => withSqliteDataset(dir, [], (dataset) => dataset.overview());
  const first = await read();
  if (!("value" in first)) throw new Error(first.reason);
  expect(first.value.endDay).toBe("2026-01-02");
  expect(first.value.threads.find((row) => row.threadId === "example-parent")?.graphKind).toBe("orchestration_tree");
  expect(first.value.daily.map((d) => [d.day, d.totalTokens, d.scoredTokens, d.wasteTokens])).toEqual([
    ["2026-01-01", 110, 0, 0],
    ["2026-01-02", 270, 220, 22],
  ]);
  expect(first.value.startup[0]).toMatchObject({ overBudget: true, budgetTokens: 1000 });

  const audit = new Database(join(dir, "audit.sqlite"));
  audit.run("INSERT INTO audit_runs VALUES ('run-2', 2, NULL, ?)", [midnight + 3_600_000]);
  audit.close();
  const second = await read();
  expect("value" in second && second.value.source).toEqual({ kind: "sqlite", runId: "run-2" });
});
