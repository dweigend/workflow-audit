import type { Database } from "bun:sqlite";
import { parseContract, type ContractName, type Contracts, type PolicyProfile } from "@workflow-audit/contracts";
import { dayMs, dayOf } from "#lib/metrics.ts";
import type { Dataset, GraphKind, OverviewData, StartupOverhead, ThreadRow } from "#lib/types.ts";
import { threadNodeIds } from "./thread-rows";

type Row = Record<string, string | number | null>;

/** Parse stored wire JSON and validate it against the M0 v1 schema on entry. */
function wire<Name extends ContractName>(name: Name, json: unknown): Contracts[Name] {
  return parseContract(name, JSON.parse(String(json)));
}

const charsPerToken = 4;
/** Days of daily series served; the UI windows (7/14/28) slice this. */
const seriesDays = 28;

/**
 * Daily tokens per harness, bucketed by each span's own UTC start day so a thread
 * that runs past midnight counts on both days. Input includes cache reads when it
 * is at least as large (see `tokenSplit`). Waste spreads each scored thread's ratio
 * over its spans; unscored threads add to tokens but not to the waste denominator.
 */
function dailySeries(ingest: Database, endDay: string, wasteRatio: Map<string, number>): OverviewData["daily"] {
  const end = Date.parse(`${endDay}T00:00:00Z`) + dayMs;
  const rows = ingest
    .query(
      `SELECT strftime('%Y-%m-%d', started_at_ms / 1000, 'unixepoch') AS day, harness, thread_id,
         SUM(CASE WHEN COALESCE(input_tokens, 0) >= COALESCE(cache_read_tokens, 0) THEN COALESCE(input_tokens, 0)
                  ELSE COALESCE(input_tokens, 0) + COALESCE(cache_read_tokens, 0) END) AS input,
         SUM(COALESCE(cache_read_tokens, 0)) AS cache,
         SUM(COALESCE(output_tokens, 0)) AS output
       FROM spans WHERE started_at_ms >= ? AND started_at_ms < ?
       GROUP BY day, harness, thread_id`,
    )
    .all(end - seriesDays * dayMs, end) as Row[];
  const byKey = new Map<string, OverviewData["daily"][number]>();
  for (const row of rows) {
    const day = String(row.day);
    const harness = String(row.harness);
    const key = `${day}\u0000${harness}`;
    const entry = byKey.get(key) ?? { day, harness, totalTokens: 0, inputTokens: 0, cacheReadTokens: 0, scoredTokens: 0, wasteTokens: 0 };
    const total = Number(row.input) + Number(row.output);
    const ratio = wasteRatio.get(String(row.thread_id));
    entry.totalTokens += total;
    entry.inputTokens += Number(row.input);
    entry.cacheReadTokens += Number(row.cache);
    if (ratio !== undefined) {
      entry.scoredTokens += total;
      entry.wasteTokens += total * ratio;
    }
    byKey.set(key, entry);
  }
  return [...byKey.values()].sort((a, b) => a.day.localeCompare(b.day) || a.harness.localeCompare(b.harness));
}

function overview(ingest: Database, audit: Database, runId: string, endDay: string): Omit<OverviewData, "source"> {
  const threads = new Map(
    (ingest.query("SELECT thread_id, title, started_at_ms FROM threads").all() as Row[]).map((row) => [String(row.thread_id), row]),
  );
  const graphKinds = new Map(
    (audit.query("SELECT thread_id, kind FROM graphs WHERE run_id = ?").all(runId) as Row[]).map((row) => [
      String(row.thread_id),
      row.kind as GraphKind,
    ]),
  );
  const scores = audit.query("SELECT * FROM thread_scores WHERE run_id = ?").all(runId) as Row[];
  const rows: ThreadRow[] = scores.map((score) => {
    const thread = threads.get(String(score.thread_id));
    return {
      threadId: String(score.thread_id),
      title: String(thread?.title ?? score.thread_id),
      harness: String(score.harness),
      startedAtMs: Number(thread?.started_at_ms ?? 0),
      totalTokens: Number(score.total_tokens),
      cacheReadTokens: Number(score.cache_read_tokens),
      wasteRatio: Number(score.waste_ratio),
      outlierScore: Number(score.outlier_score),
      loopCount: Number(score.loop_count),
      findingCount: Number(score.finding_count),
      graphKind: graphKinds.get(String(score.thread_id)) ?? null,
    };
  });
  const daily = dailySeries(ingest, endDay, new Map(rows.map((row) => [row.threadId, row.wasteRatio])));

  const commits = new Map<string, number>();
  for (const row of ingest.query("SELECT committed_at_ms FROM git_commits WHERE is_mainline = 1 AND is_revert = 0").all() as Row[]) {
    const day = dayOf(Number(row.committed_at_ms));
    commits.set(day, (commits.get(day) ?? 0) + 1);
  }

  const startup: StartupOverhead[] = (
    audit.query("SELECT * FROM startup_audits WHERE run_id = ? ORDER BY harness").all(runId) as Row[]
  ).map((row) => ({
    harness: String(row.harness),
    instructionTokens: Math.round(Number(row.instruction_chars) / charsPerToken),
    skillTokens: Math.round(Number(row.skill_frontmatter_chars) / charsPerToken),
    mcpSchemaTokens: Number(row.mcp_schema_tokens_est),
    mcpToolCount: Number(row.mcp_tool_count),
    budgetTokens: row.budget_chars === null ? null : Math.round(Number(row.budget_chars) / charsPerToken),
    overBudget: Number(row.over_budget) === 1,
  }));

  return {
    syntheticSeries: false,
    endDay,
    harnesses: [...new Set([...daily.map((d) => d.harness), ...startup.map((s) => s.harness), ...rows.map((r) => r.harness)])].sort(),
    daily,
    commits: [...commits].map(([day, integratedCommits]) => ({ day, integratedCommits })).sort((a, b) => a.day.localeCompare(b.day)),
    startup,
    threads: rows,
  };
}

/** Walk parent links to the thread that owns an orchestration graph. */
function rootThread(ingest: Database, threadId: string): string {
  let current = threadId;
  for (let depth = 0; depth < 32; depth += 1) {
    const row = ingest.query("SELECT parent_thread_id FROM threads WHERE thread_id = ?").get(current) as Row | null;
    if (!row?.parent_thread_id) break;
    current = String(row.parent_thread_id);
  }
  return current;
}

function thread(
  ingest: Database,
  audit: Database,
  runId: string,
  profiles: PolicyProfile[],
  threadId: string,
): ReturnType<Dataset["thread"]> {
  const summaryRow = ingest.query("SELECT summary_json FROM threads WHERE thread_id = ?").get(threadId) as Row | null;
  if (!summaryRow) return null;
  const summary = wire("ThreadSummary", summaryRow.summary_json);
  const graphQuery = audit.query("SELECT kind, mermaid_compact, graph_json FROM graphs WHERE run_id = ? AND thread_id = ? LIMIT 1");
  const graphRow = (graphQuery.get(runId, threadId) ?? graphQuery.get(runId, rootThread(ingest, threadId))) as Row | null;
  if (!graphRow) return null;

  const isTree = graphRow.kind === "orchestration_tree";
  const tree = isTree ? wire("OrchestrationTree", graphRow.graph_json) : null;
  const graph = tree ? tree.graph : wire("GraphIR", graphRow.graph_json);
  const members = tree ? tree.threads.map((t) => t.threadId) : [threadId];
  const marks = members.map(() => "?").join(",");
  const spans = (ingest.query(`SELECT span_json FROM spans WHERE thread_id IN (${marks}) ORDER BY started_at_ms`).all(...members) as Row[]).map(
    (row) => wire("NormalizedSpan", row.span_json),
  );
  const findings = (
    audit.query(`SELECT finding_json FROM findings WHERE run_id = ? AND thread_id IN (${marks})`).all(runId, ...members) as Row[]
  ).map((row) => wire("AuditFinding", row.finding_json));
  return {
    thread: summary,
    graphKind: isTree ? "orchestration_tree" : "single_thread",
    graph,
    tree,
    spans,
    findings,
    profiles,
    focusNodeIds: tree && tree.rootThreadId !== threadId ? threadNodeIds(graph, threadId) : [],
    mermaid: String(graphRow.mermaid_compact),
  };
}

/**
 * Open both stores strictly read-only for one read, then close them. Returns
 * `{ reason }` instead when the stores are missing, unreadable, or on another
 * schema version; errors thrown by `read` itself propagate.
 */
export async function withSqliteDataset<T>(
  dataDir: string,
  profiles: PolicyProfile[],
  read: (dataset: Dataset) => T,
): Promise<{ value: T } | { reason: string }> {
  if (typeof Bun === "undefined") return { reason: "the read-only store needs the Bun runtime" };
  const { Database } = await import("bun:sqlite");
  const { existsSync } = await import("node:fs");
  const { join } = await import("node:path");
  const paths = { ingest: join(dataDir, "ingest.sqlite"), audit: join(dataDir, "audit.sqlite") };
  if (!existsSync(paths.ingest) || !existsSync(paths.audit)) return { reason: "no local store found" };
  const open: Database[] = [];
  try {
    let dataset: Dataset;
    try {
      const ingest = new Database(paths.ingest, { readonly: true });
      open.push(ingest);
      const audit = new Database(paths.audit, { readonly: true });
      open.push(audit);
      for (const db of open) {
        const version = db.query("SELECT value FROM schema_meta WHERE key = 'schema_version'").get() as Row | null;
        if (version?.value !== "1") return { reason: "local store uses an unsupported schema version" };
      }
      const run = audit
        .query(
          `SELECT run_id, COALESCE(window_end_ms, completed_at_ms) AS end_ms FROM audit_runs
           WHERE completed_at_ms IS NOT NULL ORDER BY completed_at_ms DESC LIMIT 1`,
        )
        .get() as Row | null;
      if (!run) return { reason: "local store has no completed audit run" };
      const runId = String(run.run_id);
      const endDay = dayOf(Number(run.end_ms));
      const source = { kind: "sqlite" as const, runId };
      dataset = {
        source,
        overview: () => ({ source, ...overview(ingest, audit, runId, endDay) }),
        thread: (threadId) => thread(ingest, audit, runId, profiles, threadId),
      };
    } catch (error) {
      return { reason: `local store could not be read (${error instanceof Error ? error.message : "unknown error"})` };
    }
    return { value: read(dataset) };
  } finally {
    for (const db of open) db.close();
  }
}
