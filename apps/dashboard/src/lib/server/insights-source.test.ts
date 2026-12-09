import { expect, test } from "bun:test";
import { Database } from "bun:sqlite";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { boxplotBootstrapCI, funnelCurves, signedSymlog, spearmanRho, wilsonCI } from "#lib/stats.ts";
import { loadForensics, loadInsights, parseInsightFilters, sequenceReviewRounds } from "./insights.ts";

const end = Date.UTC(2026, 0, 15);
const now = end - 20_000;

test("native linking, temporal review impact and drilldown use measured evidence from the same store", async () => {
  const dir = mkdtempSync(join(tmpdir(), "workflow-insights-"));
  try {
    const db = new Database(join(dir, "ingest.sqlite"));
    db.exec(await Bun.file(new URL("../../../../../services/ingest/src/workflow_ingest/schema.sql", import.meta.url)).text());
    db.run("INSERT INTO schema_meta VALUES ('schema_version', '1')");
    const thread = db.prepare(`
      INSERT INTO threads (thread_id, source_id, harness, title, started_at_ms, updated_at_ms, summary_json,
        native_session_id, project_name, project_key, parent_thread_id, worktree_flag, branch)
      VALUES (?, ?, 'antigravity', ?, ?, ?, '{}', ?, ?, 'example-queue', ?, ?, 'topic/example')`);
    thread.run("antigravity:example-native", "antigravity", "Native builder", now, now + 800, null, null, null, 0);
    thread.run("example-builder", "t3", "Normalize queue rows", now, now + 900, "example-native", "Example Queue", null, 1);
    thread.run("example-review", "t3", "Review queue rows", now + 50, now + 120, null, "Example Queue", "example-builder", 0);
    thread.run("example-next-review", "t3", "Review revised queue rows", now + 350, now + 450, null, "Example Queue", "example-builder", 0);
    db.run(`INSERT INTO review_outcomes VALUES
      ('example-review','example-builder','example-reviewer',NULL,1,'clean',9,0,?,?),
      ('example-next-review','example-builder','example-reviewer',NULL,1,'other',NULL,NULL,?,?)`, [now + 60, now + 120, now + 350, now + 450]);

    const span = db.prepare(`
      INSERT INTO spans(span_id,thread_id,source_id,harness,kind,started_at_ms,requested_model,executed_model,
        context_total_tokens,tool_name,tool_args_hash,result_hash,result_tokens_est,span_json)
      VALUES (?,?,'example-source','antigravity',?,?,?,'',?,?,?,?,?,'{}')`);
    const focus = "antigravity:example-native";
    span.run("open", focus, "user", now, null, null, null, null, null, null);
    span.run("fetch", focus, "tool", now + 8, null, null, "read_file", "same-args", "same-result", 1750);
    span.run("fetch-again", focus, "tool", now + 9, null, null, "read_file", "same-args", "same-result", 1750);
    span.run("model-call", focus, "llm", now + 10, "example-builder-model", 160_000, null, null, null, null);
    span.run("edit", focus, "file_change", now + 200, null, null, null, null, null, null);
    span.run("checkpoint", focus, "checkpoint", now + 250, null, null, null, null, null, null);
    span.run("after-next-start", focus, "tool", now + 400, null, null, "apply_patch", null, null, null);
    span.run("model-call-2", focus, "llm", now + 500, "example-builder-model", 70_000, null, null, null, null);
    span.run("t3-aggregate", "example-builder", "llm", now + 11, "example-mirror-model", 220_000, null, null, null, null);
    db.run(`INSERT INTO span_file_ops VALUES
      ('one','edit',?,'src/example.ts','edit','prod',1,21,NULL),
      ('two','checkpoint',?,'src/example.ts','edit','prod',99,0,NULL),
      ('three','after-next-start',?,'src/example.ts','edit','prod',10,0,NULL)`, [focus, focus, focus]);
    for (let i = 0; i < 5; i++) db.run(
      "INSERT INTO span_file_ops VALUES (?, 'fetch-again', ?, ?, 'read', 'prod', NULL, NULL, NULL)", [`read-${i}`, focus, `src/part-${i}.ts`]);
    db.run(`INSERT INTO git_branch_lanes (repo_key,lane_id,head_sha,status,commit_count,thread_id)
      VALUES ('example-repo','merge-lane','example-merge','still_open',1,'example-builder')`);
    db.run(`INSERT INTO git_commits (repo_key,commit_sha,committed_at_ms,insertions,deletions)
      VALUES ('example-repo','example-merge',?,NULL,NULL)`, [now]);
    db.run(`INSERT INTO threads (thread_id, source_id, harness, title, started_at_ms, updated_at_ms, summary_json, project_name, project_key)
      VALUES ('codex:t', 'codex', 'codex', 'Codex check', ?, ?, '{}', 'Example Queue', 'example-queue'),
             ('claude:t', 'claude', 'claude_code', 'Claude check', ?, ?, '{}', 'Example Queue', 'example-queue')`,
      [now, now + 100, now, now + 100]);
    db.run(`INSERT INTO spans (span_id,thread_id,source_id,harness,kind,started_at_ms,input_tokens,output_tokens,cache_read_tokens,input_includes_cache,span_json)
      VALUES ('codex-llm','codex:t','codex','codex','llm',?,100,10,90,NULL,'{}'),
             ('claude-llm','claude:t','claude','claude_code','llm',?,100,10,90,NULL,'{}')`,
      [now + 10, now + 10]);
    db.close();

    const filters = parseInsightFilters(new URLSearchParams("project=Example+Queue"))!;
    const data = await loadInsights(filters, end, dir);
    expect(data.source.kind).toBe("sqlite");
    expect(data.v2ContextPareto.pareto.find((p) => p.threadId === "codex:t")?.totalTokens).toBe(110);
    expect(data.v2ContextPareto.pareto.find((p) => p.threadId === "claude:t")?.totalTokens).toBe(200);
    const sequenced = sequenceReviewRounds(
      [
        { threadId: "a", parentId: "p", model: "m", round: 1, verdict: "blocker", score: null, start: 0, end: 1000, title: "R3 queue" },
        { threadId: "b", parentId: "p", model: "m", round: 2, verdict: "blocker", score: null, start: 900_000, end: 901_000, title: "queue" },
        { threadId: "c", parentId: "p", model: "m", round: 3, verdict: "clean", score: null, start: 1_800_000, end: 1_801_000, title: "queue" },
      ],
      (r) => r.parentId ?? "",
    );
    expect(sequenced.map((r) => r.round)).toEqual([3, 4, 5]);
    expect(data.v1ReviewImpact.reviewers[0]).toMatchObject({ netLoc: { n: 1, median: -20 }, pctShrank: { k: 1, n: 1 } });
    expect(data.v1ReviewImpact.rounds[0]).toMatchObject({ score: { median: 9 }, cleanRate: { k: 1, n: 1 }, otherReviews: 1 });
    expect(data.v2ContextPareto.sawtooth[0]).toMatchObject({
      threadId: focus, model: "example-builder-model", projectName: "Example Queue", thresholdCrossingsMs: [now + 10],
    });
    expect(data.v3WorktreeLanes.gitLanes[0]).toMatchObject({ threadId: focus, netLoc: null });
    expect(data.v3WorktreeLanes.worktreeLanes[0]).toMatchObject({ writes: 2, classification: "single_writer_overhead", endedAtMs: null, worktreeWrites: 2 });
    expect(data.v3WorktreeLanes.readOnlyWorktreeRate).toMatchObject({ k: 0, n: 1 });
    expect(data.v4Explorer.records).toContainEqual(expect.objectContaining({ threadId: focus, netLoc: -10, reworkLoc: 10, duplicateFetches: 1 }));
    const filtered = await loadInsights({ ...filters, model: "example-mirror-model" }, end, dir);
    expect(filtered.v4Explorer.records).toHaveLength(0);

    const detail = await loadForensics("example-builder", end, dir);
    expect(detail).toMatchObject({ threadId: focus, title: "Normalize queue rows" });
    expect(detail?.linkedThreads).toContainEqual(expect.objectContaining({ threadId: "example-builder", relation: "session" }));
    expect(detail?.topCarryCostSpans[0]).toMatchObject({ carryCostTokens: 5250, remainingLlmTurns: 2 });
    const retry = detail?.episodes.find(({ mode }) => mode === "duplicate_fetch");
    expect(retry?.evidenceRefs.map(({ spanId }) => spanId)).toEqual(["fetch-again", "fetch"]);
    expect(retry?.backwardSlice.find(({ spanId }) => spanId === "fetch-again")).toMatchObject({
      files: ["src/part-0.ts", "src/part-1.ts", "src/part-2.ts"], moreCount: 2, inDependencySlice: true,
    });
    expect(await loadForensics("unknown", end, dir)).toBeNull();
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("statistical summaries preserve signed measurements, tie ranks and empty denominators", () => {
  const box = boxplotBootstrapCI([-8, -4, 0, 4, 8]);
  expect(box).toEqual({ n: 5, min: -8, q1: -4, median: 0, ciLow: -8, ciHigh: 8, q3: 4, max: 8, mean: 0 });
  expect(spearmanRho([1, 1, 3, null, 5], [12, 12, 2, 0, -4])).toEqual({ n: 4, rho: -1 });
  expect(spearmanRho([2, 2], [1, 2])).toEqual({ n: 2, rho: null });
  expect(wilsonCI(1, 2).ciLow).toBeCloseTo(0.09453);
  expect(wilsonCI(0, 0).rate).toBeNull();
  expect(signedSymlog(-10)).toBeCloseTo(-Math.log(2));
  const controls = funnelCurves(0.2, 100).at(-1)!;
  expect(controls.n).toBe(100);
  expect(controls.ratioLow998).toBeLessThan(controls.ratioLow95!);
  expect(controls.ratioHigh998).toBeGreaterThan(controls.ratioHigh95!);
});

test("a missing store serves filterable public examples with working drilldowns", async () => {
  const filters = parseInsightFilters(new URLSearchParams("window=7d&project=Example+Queue"))!;
  const data = await loadInsights(filters, end, "");
  expect(data.source.kind).toBe("fixture");
  expect(data.v1ReviewImpact.reviewers.length).toBeGreaterThan(0);
  expect(data.v3WorktreeLanes.worktreeLanes.length).toBeGreaterThan(0);
  expect(data.v4Explorer.records.every(({ projectName }) => projectName === "Example Queue")).toBe(true);
  const thread = await loadForensics(data.v2ContextPareto.sawtooth[0]!.threadId, end, "");
  expect(thread?.episodes[0]?.backwardSlice).toHaveLength(5);
  expect(parseInsightFilters(new URLSearchParams("window=invalid"))).toBeNull();
});
