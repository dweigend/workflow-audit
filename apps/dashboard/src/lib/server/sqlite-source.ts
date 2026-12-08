import type { Database } from "bun:sqlite";
import { parseContract, type ContractName, type Contracts, type PolicyProfile } from "@workflow-audit/contracts";
import type { EventEvidence } from "#lib/evidence.ts";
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
const treeFirst = "CASE WHEN kind = 'orchestration_tree' THEN 0 ELSE 1 END";

interface AuditRun {
  runId: string;
  endDay: string;
  windowStartMs: number | null;
  windowEndMs: number | null;
}

/**
 * Daily tokens per harness, bucketed by each span's own UTC start day so a thread
 * that runs past midnight counts on both days. Input includes cache reads when it
 * is at least as large (see `tokenSplit`). Waste spreads each scored thread's ratio
 * over its spans within the audit window. Only those spans enter the waste denominator.
 */
function dailySeries(ingest: Database, run: AuditRun, wasteRatio: Map<string, number>): OverviewData["daily"] {
  const end = Date.parse(`${run.endDay}T00:00:00Z`) + dayMs;
  const rows = ingest
    .query(
      `WITH buckets AS (
         SELECT strftime('%Y-%m-%d', started_at_ms / 1000, 'unixepoch') AS day,
           harness, thread_id, started_at_ms,
           CASE WHEN COALESCE(input_tokens, 0) >= COALESCE(cache_read_tokens, 0) THEN COALESCE(input_tokens, 0)
                ELSE COALESCE(input_tokens, 0) + COALESCE(cache_read_tokens, 0) END AS input,
           COALESCE(cache_read_tokens, 0) AS cache, COALESCE(output_tokens, 0) AS output
         FROM spans WHERE started_at_ms >= ? AND started_at_ms < ?
       )
       SELECT day, harness, thread_id, SUM(input) AS input, SUM(cache) AS cache, SUM(output) AS output,
         SUM(CASE WHEN started_at_ms BETWEEN COALESCE(?, started_at_ms) AND COALESCE(?, started_at_ms)
                  THEN input + output ELSE 0 END) AS in_window
       FROM buckets GROUP BY day, harness, thread_id`,
    )
    .all(end - seriesDays * dayMs, end, run.windowStartMs, run.windowEndMs) as Row[];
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
      const scored = Number(row.in_window);
      entry.scoredTokens += scored;
      entry.wasteTokens += scored * ratio;
    }
    byKey.set(key, entry);
  }
  return [...byKey.values()].sort((a, b) => a.day.localeCompare(b.day) || a.harness.localeCompare(b.harness));
}

function startupBudget(row: Row): number | null {
  if (row.budget_chars !== null) return Math.round(Number(row.budget_chars) / charsPerToken);
  const limit = JSON.parse(String(row.detail_json))?.limits?.startupTokens;
  return typeof limit === "number" && Number.isFinite(limit) ? limit : null;
}

function overview(ingest: Database, audit: Database, run: AuditRun): Omit<OverviewData, "source"> {
  const { runId, endDay } = run;
  const threads = new Map(
    (ingest.query("SELECT thread_id, title, started_at_ms FROM threads").all() as Row[]).map((row) => [String(row.thread_id), row]),
  );
  const graphKinds = new Map<string, GraphKind>();
  const graphs = audit.query(`SELECT thread_id, kind FROM graphs WHERE run_id = ? ORDER BY ${treeFirst}`).all(runId) as Row[];
  for (const row of graphs) {
    const id = String(row.thread_id);
    if (!graphKinds.has(id)) graphKinds.set(id, row.kind as GraphKind);
  }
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
  const daily = dailySeries(ingest, run, new Map(rows.map((row) => [row.threadId, row.wasteRatio])));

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
    budgetTokens: startupBudget(row),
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
  const parent = ingest.query(
    `SELECT COALESCE(
       (SELECT parent_thread_id FROM threads WHERE thread_id = ?1),
       (SELECT parent_thread_id FROM delegations WHERE child_thread_id = ?1
        ORDER BY started_at_ms DESC, delegation_id LIMIT 1)
     ) AS id`,
  );
  let current = threadId;
  const seen = new Set([threadId]);
  for (let depth = 0; depth < 32; depth += 1) {
    const row = parent.get(current) as Row;
    if (typeof row.id !== "string" || seen.has(row.id)) break;
    current = row.id;
    seen.add(current);
  }
  return current;
}

function eventEvidence(ingest: Database, members: string[], marks: string): EventEvidence[] {
  const guards = ingest.query(
    `SELECT event_id, thread_id, mode, level, scope, kind FROM guard_events WHERE thread_id IN (${marks})`,
  ).all(...members) as Row[];
  const context = ingest.query(
    `SELECT event_id, source_thread_id, target_thread_id, kind, strategy, status, context_before_tokens, context_after_tokens
     FROM context_events WHERE source_thread_id IN (${marks})`,
  ).all(...members) as Row[];
  return [
    ...guards.map((row): EventEvidence => ({
      id: String(row.event_id),
      threadId: String(row.thread_id),
      kind: "guard_event",
      detail: [row.mode, row.level, row.kind, row.scope].filter(Boolean).join(" · "),
    })),
    ...context.map((row): EventEvidence => ({
      id: String(row.event_id),
      threadId: String(row.source_thread_id),
      kind: row.kind === "context_handoff" ? "context_handoff" : "context_transfer",
      detail: [
        row.target_thread_id ? `${row.source_thread_id} → ${row.target_thread_id}` : row.source_thread_id,
        row.strategy,
        row.status,
        row.context_before_tokens != null && row.context_after_tokens != null
          ? `${row.context_before_tokens} → ${row.context_after_tokens} tok`
          : null,
      ].filter(Boolean).join(" · "),
    })),
  ];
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
  const graphQuery = audit.query(
    `SELECT kind, mermaid_compact, graph_json FROM graphs WHERE run_id = ? AND thread_id = ?
     ORDER BY ${treeFirst} LIMIT 1`,
  );
  const ownGraph = graphQuery.get(runId, threadId) as Row | null;
  let graphRow = ownGraph;
  if (ownGraph?.kind !== "orchestration_tree") {
    const root = rootThread(ingest, threadId);
    if (root !== threadId) {
      const rootGraph = graphQuery.get(runId, root) as Row | null;
      if (rootGraph?.kind === "orchestration_tree" || !ownGraph) graphRow = rootGraph;
    }
  }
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
    eventEvidence: eventEvidence(ingest, members, marks),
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
          `SELECT run_id, window_start_ms, window_end_ms, completed_at_ms FROM audit_runs
           WHERE completed_at_ms IS NOT NULL ORDER BY completed_at_ms DESC, run_id DESC LIMIT 1`,
        )
        .get() as Row | null;
      if (!run) return { reason: "local store has no completed audit run" };
      const runId = String(run.run_id);
      const auditRun = {
        runId,
        endDay: dayOf(Number(run.window_end_ms ?? run.completed_at_ms)),
        windowStartMs: run.window_start_ms as number | null,
        windowEndMs: run.window_end_ms as number | null,
      };
      const source = { kind: "sqlite" as const, runId };
      dataset = {
        source,
        overview: () => ({ source, ...overview(ingest, audit, auditRun) }),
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
