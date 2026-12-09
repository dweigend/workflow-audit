import { existsSync } from "node:fs";
import { join } from "node:path";
import type { Database } from "bun:sqlite";
import { parseContract, type ContractName, type Contracts, type PolicyProfile } from "@workflow-audit/contracts";
import type { EventEvidence } from "#lib/evidence.ts";
import type { Dataset, ThreadRow } from "#lib/types.ts";
import { sumTokens, threadNodeIds } from "./thread-rows";

type Row = Record<string, string | number | null>;

/** Parse stored wire JSON and validate it against the M0 v1 schema on entry. */
function wire<Name extends ContractName>(name: Name, json: unknown): Contracts[Name] {
  return parseContract(name, JSON.parse(String(json)));
}

function storedSpan(row: Row): Contracts["NormalizedSpan"] {
  const raw: unknown = JSON.parse(String(row.span_json));
  if (raw && typeof raw === "object" && "tokenUsage" in raw) {
    const usage = raw.tokenUsage;
    if (usage && typeof usage === "object" && "cacheCreationTokens" in usage) {
      const { cacheCreationTokens, ...tokens } = usage;
      raw.tokenUsage = { cacheWriteTokens: cacheCreationTokens, ...tokens };
    }
  }
  const span = parseContract("NormalizedSpan", raw);
  if (span.tokenUsage && row.flag !== null) span.tokenUsage.inputIncludesCache = row.flag === 1;
  return span;
}

const treeFirst = "CASE WHEN kind = 'orchestration_tree' THEN 0 ELSE 1 END";

function threadRows(ingest: Database, audit: Database, runId: string): ThreadRow[] {
  const threads = new Map(
    (ingest.query("SELECT thread_id, title, started_at_ms FROM threads").all() as Row[]).map((row) => [row.thread_id, row]),
  );
  const graphs = new Set((audit.query("SELECT thread_id FROM graphs WHERE run_id = ?").all(runId) as Row[]).map((row) => row.thread_id));
  return (audit.query("SELECT thread_id, harness, finding_count FROM thread_scores WHERE run_id = ?").all(runId) as Row[]).map((score) => {
    const thread = threads.get(score.thread_id);
    return {
      threadId: String(score.thread_id),
      title: String(thread?.title ?? score.thread_id),
      harness: String(score.harness),
      startedAtMs: Number(thread?.started_at_ms ?? 0),
      findingCount: Number(score.finding_count),
      hasGraph: graphs.has(score.thread_id),
    };
  });
}

function tokenFlag(ingest: Database): string {
  const columns = ingest.query("PRAGMA table_info(spans)").all() as Row[];
  const stored = columns.some((column) => column.name === "input_includes_cache") ? "input_includes_cache" : "NULL";
  return `coalesce(${stored}, json_extract(span_json, '$.tokenUsage.inputIncludesCache'))`;
}

function readThreadTokens(ingest: Database, flag: string): Dataset["threadTokens"] {
  const spans = ingest.query<
    { harness: string; source_id: string; input: number; read: number; written: number; output: number; flag: number | null },
    [string]
  >(`SELECT harness, source_id, coalesce(input_tokens, 0) AS input, coalesce(cache_read_tokens, 0) AS read,
       coalesce(cache_write_tokens, json_extract(span_json, '$.tokenUsage.cacheWriteTokens'),
                json_extract(span_json, '$.tokenUsage.cacheCreationTokens'), 0) AS written,
       coalesce(output_tokens, 0) AS output, ${flag} AS flag
     FROM spans WHERE thread_id = ? AND kind = 'llm'`);
  return (id) => sumTokens(spans.all(id).map((row) => ({
    harness: row.harness,
    sourceId: row.source_id,
    usage: {
      inputTokens: row.input, cacheReadTokens: row.read, cacheWriteTokens: row.written, outputTokens: row.output,
      inputIncludesCache: row.flag === null ? undefined : row.flag === 1,
    },
  })));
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
  flag: string,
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
  const spans = (ingest.query(`SELECT span_json, ${flag} AS flag FROM spans WHERE thread_id IN (${marks}) ORDER BY started_at_ms`)
    .all(...members) as Row[]).map(storedSpan);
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

/** Store setup failures trigger the fixture fallback. Callback errors propagate. */
export async function withSqliteDataset<T>(
  dataDir: string,
  profiles: PolicyProfile[],
  read: (dataset: Dataset) => T,
): Promise<{ value: T } | { reason: string }> {
  if (typeof Bun === "undefined") return { reason: "the read-only store needs the Bun runtime" };
  const { Database } = await import("bun:sqlite");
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
      const run = audit.query(`
        SELECT run_id FROM audit_runs WHERE completed_at_ms IS NOT NULL
        ORDER BY completed_at_ms DESC, run_id DESC LIMIT 1
      `).get() as Row | null;
      if (!run) return { reason: "local store has no completed audit run" };
      const runId = String(run.run_id);
      const source = { kind: "sqlite" as const, runId };
      const flag = tokenFlag(ingest);
      dataset = {
        source,
        threads: () => threadRows(ingest, audit, runId),
        threadTokens: readThreadTokens(ingest, flag),
        thread: (threadId) => thread(ingest, audit, runId, profiles, threadId, flag),
      };
    } catch (error) {
      return { reason: `local store could not be read (${error instanceof Error ? error.message : "unknown error"})` };
    }
    return { value: read(dataset) };
  } finally {
    for (const db of open) db.close();
  }
}
