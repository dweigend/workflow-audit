import { afterAll, expect, test } from "bun:test";
import { Database } from "bun:sqlite";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import fixture from "../../../../../packages/contracts/fixtures/single-thread.json";
import { sqliteDataset } from "./sqlite-source.ts";

const dir = mkdtempSync(join(tmpdir(), "workflow-audit-dashboard-"));
afterAll(() => rmSync(dir, { recursive: true, force: true }));

function seed() {
  const thread = fixture.ThreadSummary[0]!;
  const ingest = new Database(join(dir, "ingest.sqlite"));
  ingest.run("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)");
  ingest.run("INSERT INTO schema_meta VALUES ('schema_version', '1')");
  ingest.run("CREATE TABLE threads (thread_id TEXT PRIMARY KEY, harness TEXT, title TEXT, started_at_ms INTEGER, parent_thread_id TEXT, summary_json TEXT)");
  ingest.run("INSERT INTO threads VALUES (?, ?, ?, ?, NULL, ?)", [thread.threadId, thread.harness, thread.title, thread.startedAtMs, JSON.stringify(thread)]);
  ingest.run("CREATE TABLE spans (thread_id TEXT, started_at_ms INTEGER, span_json TEXT)");
  for (const span of fixture.NormalizedSpan) ingest.run("INSERT INTO spans VALUES (?, ?, ?)", [span.threadId, span.startedAtMs, JSON.stringify(span)]);
  ingest.close();

  const audit = new Database(join(dir, "audit.sqlite"));
  audit.run("CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)");
  audit.run("INSERT INTO schema_meta VALUES ('schema_version', '1')");
  audit.run("CREATE TABLE audit_runs (run_id TEXT PRIMARY KEY, completed_at_ms INTEGER)");
  audit.run("INSERT INTO audit_runs VALUES ('run-1', 1)");
  audit.run("CREATE TABLE graphs (run_id TEXT, thread_id TEXT, kind TEXT, graph_json TEXT)");
  audit.run("INSERT INTO graphs VALUES ('run-1', ?, 'single_thread', ?)", [thread.threadId, JSON.stringify(fixture.GraphIR[0])]);
  audit.run("CREATE TABLE findings (run_id TEXT, thread_id TEXT, finding_json TEXT)");
  audit.close();
}

test("a missing store reports a reason so the BFF falls back to fixtures", async () => {
  expect(await sqliteDataset(join(dir, "absent"))).toBe("no local store found");
});

test("a present store is read through validated contracts without being modified", async () => {
  seed();
  const dataset = await sqliteDataset(dir);
  if (typeof dataset === "string") throw new Error(dataset);
  const detail = dataset.thread("example-single");
  expect(detail?.graph.nodes).toHaveLength(6);
  expect(detail?.spans.find((s) => s.id === "example-llm")?.executedModel).toBe("example-model-b");
  expect(dataset.source).toEqual({ kind: "sqlite", runId: "run-1" });
  expect(dataset.thread("unknown-thread")).toBeNull();
});
