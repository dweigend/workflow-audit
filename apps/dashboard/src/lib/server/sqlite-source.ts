import type { Database } from "bun:sqlite";
import { parseContract, type ContractName, type Contracts } from "@workflow-audit/contracts";
import { dayOf } from "#lib/metrics.ts";
import type { Dataset, GraphKind, OverviewData, StartupOverhead, ThreadRow } from "#lib/types.ts";
import { threadNodeIds } from "./thread-rows";

type Row = Record<string, string | number | null>;

/** Parse stored wire JSON and validate it against the M0 v1 schema on entry. */
function wire<Name extends ContractName>(name: Name, json: unknown): Contracts[Name] {
  return parseContract(name, JSON.parse(String(json)));
}

const charsPerToken = 4;

function overview(ingest: Database, audit: Database, runId: string): Omit<OverviewData, "source"> {
  const threads = new Map(
    (ingest.query("SELECT thread_id, harness, title, started_at_ms, summary_json FROM threads").all() as Row[]).map(
      (row) => [String(row.thread_id), row],
    ),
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

  const byKey = new Map<string, OverviewData["daily"][number]>();
  for (const [index, score] of scores.entries()) {
    const row = rows[index]!;
    const summary = threads.get(row.threadId);
    const usage = summary ? wire("ThreadSummary", summary.summary_json).tokenUsage : undefined;
    const day = dayOf(row.startedAtMs);
    const key = `${day}\u0000${row.harness}`;
    const entry = byKey.get(key) ?? { day, harness: row.harness, totalTokens: 0, inputTokens: 0, cacheReadTokens: 0, wasteTokens: 0 };
    entry.totalTokens += row.totalTokens;
    entry.inputTokens += usage?.inputTokens ?? row.totalTokens;
    entry.cacheReadTokens += row.cacheReadTokens;
    entry.wasteTokens += Number(score.waste_tokens_est);
    byKey.set(key, entry);
  }

  const commits = (
    ingest
      .query(
        `SELECT committed_at_ms FROM git_commits WHERE is_mainline = 1 AND is_revert = 0`,
      )
      .all() as Row[]
  ).reduce((acc, row) => {
    const day = dayOf(Number(row.committed_at_ms));
    acc.set(day, (acc.get(day) ?? 0) + 1);
    return acc;
  }, new Map<string, number>());

  const startup: StartupOverhead[] = (
    audit.query("SELECT * FROM startup_audits WHERE run_id = ? ORDER BY harness").all(runId) as Row[]
  ).map((row) => ({
    harness: String(row.harness),
    instructionTokens: Math.round(Number(row.instruction_chars) / charsPerToken),
    skillTokens: Math.round(Number(row.skill_frontmatter_chars) / charsPerToken),
    mcpSchemaTokens: Number(row.mcp_schema_tokens_est),
    mcpToolCount: Number(row.mcp_tool_count),
    budgetTokens: row.budget_chars === null ? null : Math.round(Number(row.budget_chars) / charsPerToken),
  }));

  const daily = [...byKey.values()].sort((a, b) => a.day.localeCompare(b.day));
  return {
    syntheticSeries: false,
    harnesses: [...new Set([...daily.map((d) => d.harness), ...startup.map((s) => s.harness)])].sort(),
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

function thread(ingest: Database, audit: Database, runId: string, threadId: string): ReturnType<Dataset["thread"]> {
  const summaryRow = ingest.query("SELECT summary_json FROM threads WHERE thread_id = ?").get(threadId) as Row | null;
  if (!summaryRow) return null;
  const summary = wire("ThreadSummary", summaryRow.summary_json);
  const graphQuery = audit.query("SELECT kind, graph_json FROM graphs WHERE run_id = ? AND thread_id = ? LIMIT 1");
  const root = rootThread(ingest, threadId);
  const graphRow = (graphQuery.get(runId, threadId) ?? graphQuery.get(runId, root)) as Row | null;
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
    // Regime definitions live in overlay profiles; the inspector shows profile references without them.
    profiles: [],
    focusNodeIds: tree && tree.rootThreadId !== threadId ? threadNodeIds(graph, threadId) : [],
  };
}

/**
 * Open both stores strictly read-only. Returns a reason string instead of a
 * dataset when the stores are missing, unreadable, or on another schema version.
 */
export async function sqliteDataset(dataDir: string): Promise<Dataset | string> {
  if (typeof Bun === "undefined") return "the read-only store needs the Bun runtime";
  const { Database } = await import("bun:sqlite");
  const { existsSync } = await import("node:fs");
  const { join } = await import("node:path");
  const paths = { ingest: join(dataDir, "ingest.sqlite"), audit: join(dataDir, "audit.sqlite") };
  if (!existsSync(paths.ingest) || !existsSync(paths.audit)) return "no local store found";
  try {
    const ingest = new Database(paths.ingest, { readonly: true });
    const audit = new Database(paths.audit, { readonly: true });
    for (const db of [ingest, audit]) {
      const version = db.query("SELECT value FROM schema_meta WHERE key = 'schema_version'").get() as Row | null;
      if (version?.value !== "1") return "local store uses an unsupported schema version";
    }
    const run = audit
      .query("SELECT run_id FROM audit_runs WHERE completed_at_ms IS NOT NULL ORDER BY completed_at_ms DESC LIMIT 1")
      .get() as Row | null;
    if (!run) return "local store has no completed audit run";
    const runId = String(run.run_id);
    const source = { kind: "sqlite" as const, runId };
    return {
      source,
      overview: () => ({ source, ...overview(ingest, audit, runId) }),
      thread: (threadId) => thread(ingest, audit, runId, threadId),
    };
  } catch (error) {
    return `local store could not be read (${error instanceof Error ? error.message : "unknown error"})`;
  }
}
