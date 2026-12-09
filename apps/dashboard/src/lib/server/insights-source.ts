import type { Database, SQLQueryBindings } from "bun:sqlite";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import type { GitLane, InsightFilters, ThreadLabel } from "#lib/insights-types.ts";
import { baseModel } from "#lib/insights/format.ts";
import { resolveDataDir, resolveOverlayDir } from "./config";

export const contextThresholdTokens = 150_000;
const dayMs = 86_400_000;
const modelSql = "COALESCE(NULLIF(executed_model,''), NULLIF(requested_model,''))";

export function windowStart(filters: InsightFilters, end: number): number | null {
  return filters.window === "all" ? null : end - Number.parseInt(filters.window) * dayMs;
}

interface StoredThread {
  threadId: string;
  sourceId: string;
  harness: string;
  title: string | null;
  projectKey: string | null;
  projectName: string | null;
  nativeId: string | null;
  rootHash: string | null;
  branch: string | null;
  worktree: number;
  strategy: string | null;
  trigger: string | null;
  startedAt: number;
  endedAt: number | null;
  updatedAt: number;
  parentId: string | null;
  active: number;
  isT3: boolean;
}

export interface Session extends ThreadLabel {
  members: StoredThread[];
  t3: StoredThread | undefined;
  projectKey: string | null;
  rootHash: string | null;
  branch: string | null;
  endedAt: number | null;
  startedAt: number;
  updatedAt: number;
  parentId: string | null;
  role: string;
  orchestrator: boolean;
}

export interface Review {
  threadId: string;
  parentId: string | null;
  model: string | null;
  round: number | null;
  verdict: string;
  score: number | null;
  start: number | null;
  end: number | null;
  title: string | null;
}

export interface Span {
  spanId: string;
  parentSpanId: string | null;
  kind: string;
  at: number;
  duration: number;
  input: number | null;
  output: number | null;
  cacheRead: number | null;
  cacheWrite: number | null;
  inclusive: number | null;
  context: number | null;
  tool: string | null;
  argsHash: string | null;
  errorHash: string | null;
  resultHash: string | null;
  resultTokens: number | null;
  exitCode: number | null;
}
export type ContextSpan = Pick<Span, "spanId" | "kind" | "at" | "context" | "input" | "cacheRead" | "cacheWrite">;

export interface FileOp {
  spanId: string;
  path: string;
  op: string;
  added: number | null;
  deleted: number | null;
}

interface Delegation { child: string; parent: string; role: string | null }

function groupKey(row: StoredThread): string {
  const nativeId = row.nativeId ?? (row.harness === "antigravity" && row.threadId.startsWith("antigravity:")
    ? row.threadId.slice("antigravity:".length) : null);
  return nativeId ? JSON.stringify([row.harness, nativeId]) : row.threadId;
}

function roleOf(thread: StoredThread, parent: string | null, declared: string | null, reviewed: boolean): string {
  const role = declared?.trim().toLowerCase();
  if (reviewed || /^(review|reviewer|council|review_interview|code_review)$/.test(role ?? "")) return "review";
  if (/^(implement|implementation|implementer|worker)$/.test(role ?? "")) return "implementation";
  if (/^(research|researcher|explorer)$/.test(role ?? "")) return "research";
  if (/^(compact|compaction|compactor)$/.test(role ?? "")) return "compaction";
  if (role === "orchestrator") return role;
  if (!parent && !role && !thread.threadId.startsWith("thread:delegated-task:")) return "main_root";
  const hint = /^\[?(review|implementation|implement|research|compaction)\b/i.exec(thread.title ?? "")?.[1]?.toLowerCase();
  return thread.isT3 && !role && hint ? (hint === "implement" ? "implementation" : hint) : "helper_other";
}

export class InsightsSource {
  readonly tables: Set<string>;
  private readonly threadColumns: Set<string>;
  private readonly spanColumns: Set<string>;
  constructor(readonly db: Database, readonly start: number | null, readonly end: number, readonly t3Sources: Set<string>) {
    this.tables = new Set(this.rows<{ name: string }>("SELECT name FROM sqlite_schema WHERE type='table'").map(({ name }) => name));
    this.threadColumns = this.columns("threads");
    this.spanColumns = this.columns("spans");
  }

  private rows<T>(sql: string, ...args: SQLQueryBindings[]): T[] {
    return this.db.query<T, SQLQueryBindings[]>(sql).all(...args);
  }

  private columns(table: "spans" | "threads"): Set<string> {
    return new Set(this.rows<{ name: string }>(`PRAGMA table_info(${table})`).map(({ name }) => name));
  }

  reviews(): Review[] {
    return this.tables.has("review_outcomes") ? this.rows<Review>(`
      SELECT r.thread_id AS threadId, r.parent_thread_id AS parentId, NULLIF(r.reviewer_model,'') AS model,
             r.round_index AS round, r.verdict, r.score_10 AS score, r.started_at_ms AS start, r.completed_at_ms AS end,
             (SELECT t.title FROM threads t WHERE t.thread_id=r.thread_id) AS title
      FROM review_outcomes r WHERE coalesce(r.started_at_ms, r.completed_at_ms, 0)<=?
      ORDER BY r.started_at_ms, r.thread_id`, this.end).map((review) => ({ ...review, model: baseModel(review.model) })) : [];
  }

  private inventory(): StoredThread[] {
    // Older v1 stores may lack the Stage 1.5D metadata columns.
    const optional = (column: string) => this.threadColumns.has(column) ? `t.${column}` : "NULL";
    const rows = this.rows<StoredThread>(`
      SELECT t.thread_id AS threadId, t.source_id AS sourceId, t.harness, t.title, t.project_key AS projectKey,
             ${optional("project_name")} AS projectName, ${optional("native_session_id")} AS nativeId,
             ${optional("workspace_root_hash")} AS rootHash, ${optional("branch")} AS branch,
             t.worktree_flag AS worktree, ${optional("worktree_strategy")} AS strategy,
             ${optional("worktree_trigger")} AS trigger, t.started_at_ms AS startedAt, t.updated_at_ms AS updatedAt,
             t.ended_at_ms AS endedAt, t.parent_thread_id AS parentId,
             EXISTS(SELECT 1 FROM spans s WHERE s.thread_id=t.thread_id AND s.started_at_ms BETWEEN ? AND ?) AS active
      FROM threads t WHERE t.started_at_ms<=? ORDER BY t.updated_at_ms DESC, t.thread_id`,
    this.start ?? 0, this.end, this.end);
    return rows.map((row) => ({ ...row, isT3: this.t3Sources.has(row.sourceId) ||
      row.threadId.startsWith("thread:delegated-task:") }));
  }

  sessions(reviews: Review[], focus?: string): { sessions: Session[]; aliases: Map<string, Session> } {
    const groups = new Map<string, StoredThread[]>();
    const inventory = this.inventory();
    for (const row of inventory) {
      const key = groupKey(row);
      const group = groups.get(key);
      if (group) group.push(row);
      else groups.set(key, [row]);
    }
    const delegations = this.rows<Delegation>(`
      SELECT child_thread_id AS child, parent_thread_id AS parent, role FROM delegations
      WHERE started_at_ms IS NULL OR started_at_ms<=? ORDER BY started_at_ms, delegation_id`, this.end);
    const parents = new Map(delegations.map((entry) => [entry.child, entry]));
    const childCounts = new Set(delegations.map((entry) => entry.parent));
    const reviewed = new Set(reviews.map((review) => review.threadId));
    const models = this.db.query<{ model: string }, [string, number, number]>(`
      SELECT ${modelSql} AS model FROM spans WHERE thread_id=? AND started_at_ms BETWEEN ? AND ?
        AND kind='llm' AND ${modelSql} IS NOT NULL ORDER BY started_at_ms DESC, span_id DESC LIMIT 1`);
    const match = focus === undefined ? undefined : inventory.find((row) => row.threadId === focus)
      ?? inventory.find((row) => row.nativeId === focus || groupKey(row) === JSON.stringify([row.harness, focus]));
    const focusKey = match && groupKey(match);
    const sessions: Session[] = [];
    const aliases = new Map<string, Session>();
    for (const [key, members] of groups) {
      if (focus !== undefined && key !== focusKey) continue;
      const active = members.filter((member) => member.active);
      // A stale native trace must not suppress a live T3 trace in the requested window.
      const primary = active.find((member) => !member.isT3) ?? active[0] ??
        (focus === undefined ? undefined : members.find((member) => !member.isT3) ?? members[0]);
      if (!primary) continue;
      const t3 = active.find((member) => member.isT3) ?? members.find((member) => member.isT3);
      const metadata = t3 ?? primary;
      const delegation = parents.get(metadata.threadId) ?? parents.get(primary.threadId);
      const parentId = delegation?.parent ?? metadata.parentId ?? primary.parentId;
      const from = this.start ?? 0;
      const model = baseModel(models.get(primary.threadId, from, this.end)?.model ??
        (t3 && t3 !== primary ? models.get(t3.threadId, from, this.end)?.model : null) ?? null);
      const session: Session = {
        members, t3, model, parentId, threadId: primary.threadId, harness: primary.harness,
        title: (metadata.title?.trim() || primary.title?.trim() || "Untitled thread").slice(0, 180),
        projectName: metadata.projectName ?? primary.projectName ?? metadata.projectKey ?? primary.projectKey,
        projectKey: metadata.projectKey ?? primary.projectKey, rootHash: metadata.rootHash ?? primary.rootHash,
        branch: metadata.branch ?? primary.branch, startedAt: primary.startedAt, endedAt: primary.endedAt ?? metadata.endedAt,
        updatedAt: Math.max(primary.updatedAt, metadata.updatedAt),
        role: roleOf(metadata, parentId, delegation?.role ?? null, members.some((member) => reviewed.has(member.threadId))),
        orchestrator: members.some((member) => childCounts.has(member.threadId)) || delegation?.role === "orchestrator",
      };
      sessions.push(session);
      for (const member of members) aliases.set(member.threadId, session);
    }
    return { sessions, aliases };
  }

  spans(threadId: string, detail = false): Span[] {
    const optional = (column: string) => this.spanColumns.has(column) ? column : "NULL";
    const resultTokens = optional("result_tokens_est");
    const kinds = detail
      ? "kind NOT IN ('checkpoint','reasoning','notification')"
      : `(kind IN ('llm','compaction','tool','tool_substep') OR (kind='system' AND ${resultTokens}>0))`;
    return this.rows<Span>(`
      SELECT span_id AS spanId, parent_span_id AS parentSpanId, kind, started_at_ms AS at, coalesce(duration_ms,0) AS duration,
             input_tokens AS input, output_tokens AS output,
             cache_read_tokens AS cacheRead, cache_write_tokens AS cacheWrite, ${optional("input_includes_cache")} AS inclusive,
             context_total_tokens AS context, tool_name AS tool, tool_args_hash AS argsHash, error_hash AS errorHash,
             ${optional("result_hash")} AS resultHash, ${resultTokens} AS resultTokens, ${optional("exit_code")} AS exitCode
      FROM spans WHERE thread_id=? AND started_at_ms BETWEEN ? AND ? AND ${kinds} ORDER BY started_at_ms, span_id`,
    threadId, this.start ?? 0, this.end);
  }

  fileOps(threadId: string): FileOp[] {
    if (!this.tables.has("span_file_ops")) return [];
    return this.rows<FileOp>(`
      SELECT f.span_id AS spanId, f.rel_path AS path, f.op, f.lines_added AS added, f.lines_deleted AS deleted
      FROM span_file_ops f WHERE f.thread_id=?`, threadId);
  }

  editAnchors(threadId: string): { spanId: string; at: number; duration: number }[] {
    if (!this.tables.has("span_file_ops")) return [];
    return this.rows(`
      SELECT DISTINCT s.span_id AS spanId, s.started_at_ms AS at, coalesce(s.duration_ms,0) AS duration
      FROM span_file_ops f JOIN spans s ON s.span_id=f.span_id
      WHERE f.thread_id=? AND f.op IN ('create','write','edit','delete') AND s.kind<>'checkpoint'
        AND s.started_at_ms BETWEEN ? AND ?`, threadId, this.start ?? 0, this.end);
  }

  t3Context(threadId: string, full = false): ContextSpan[] {
    return this.rows<ContextSpan>(`
      SELECT span_id AS spanId, kind, started_at_ms AS at, context_total_tokens AS context,
             NULL AS input, NULL AS cacheRead, NULL AS cacheWrite
      FROM spans WHERE thread_id=? AND started_at_ms BETWEEN ? AND ?
        AND ${full ? "kind IN ('compaction','llm')" : "kind='llm' AND context_total_tokens>0"}
      ORDER BY started_at_ms, span_id`, threadId, this.start ?? 0, this.end);
  }

  skills(threadIds: string[]): string[] {
    if (!this.tables.has("thread_provenance")) return [];
    return this.rows<{ label: string }>(`
      SELECT DISTINCT coalesce(
        CASE WHEN j.type='text' THEN j.value
        WHEN j.type='object' THEN coalesce(j.value->>'name', j.value->>'basename', j.value->>'path',
                                          j.value->>'skill', j.value->>'skillName', j.value->>'id') END, '') AS label
      FROM json_each(?) ids CROSS JOIN thread_provenance p ON p.thread_id=ids.value
      CROSS JOIN json_each(CASE WHEN json_valid(p.skills_loaded_json) THEN p.skills_loaded_json END) j`,
    JSON.stringify(threadIds)).map(({ label }) => label.replaceAll("\\", "/").split("/").filter(Boolean).at(-1) ?? "")
      .filter(Boolean);
  }

  gitLanes(): GitLane[] {
    if (!this.tables.has("git_branch_lanes")) return [];
    return this.rows<GitLane>(`
      SELECT g.repo_key AS repoKey,g.lane_id AS laneId,g.thread_id AS threadId,NULL AS projectName,g.branch,
             g.base_sha AS baseSha,g.head_sha AS headSha,g.created_at_ms AS createdAtMs,g.merged_at_ms AS mergedAtMs,
             g.branch_deleted_at_ms AS branchDeletedAtMs,g.worktree_removed_at_ms AS worktreeRemovedAtMs,
             g.status,g.commit_count AS commitCount,coalesce(g.net_loc, CASE WHEN g.commit_count=1 THEN (
               SELECT c.insertions-coalesce(c.deletions,0) FROM git_commits c
               WHERE c.repo_key=g.repo_key AND c.commit_sha=g.head_sha AND c.insertions IS NOT NULL
             ) END) AS netLoc
      FROM git_branch_lanes g ORDER BY g.created_at_ms DESC, g.repo_key, g.lane_id`);
  }

  relatedThreadIds(ids: string[]): { threadId: string; relation: "parent" | "child" }[] {
    const keys = JSON.stringify(ids);
    return this.rows(`
      SELECT parent_thread_id AS threadId, 'parent' AS relation FROM delegations WHERE child_thread_id IN (SELECT value FROM json_each(?))
      UNION SELECT child_thread_id, 'child' FROM delegations WHERE parent_thread_id IN (SELECT value FROM json_each(?))
      UNION SELECT parent_thread_id, 'parent' FROM threads WHERE thread_id IN (SELECT value FROM json_each(?)) AND parent_thread_id IS NOT NULL
      UNION SELECT thread_id, 'child' FROM threads WHERE parent_thread_id IN (SELECT value FROM json_each(?))
      LIMIT 30`, keys, keys, keys, keys);
  }

  label(threadId: string): ThreadLabel | null {
    const project = this.threadColumns.has("project_name") ? "coalesce(t.project_name,t.project_key)" : "t.project_key";
    return this.rows<ThreadLabel>(`
      SELECT t.thread_id AS threadId, substr(coalesce(nullif(trim(t.title),''),'Untitled thread'),1,180) AS title,
             ${project} AS projectName, t.harness,
             (SELECT ${modelSql} FROM spans WHERE thread_id=t.thread_id AND kind='llm' AND ${modelSql} IS NOT NULL
              ORDER BY started_at_ms DESC,span_id DESC LIMIT 1) AS model
      FROM threads t WHERE t.thread_id=?`, threadId)[0] ?? null;
  }
}

function configuredT3Sources(): Set<string> {
  const sources = new Set(["t3", "t3_sqlite"]);
  const overlay = resolveOverlayDir(process.argv, process.env);
  if (!overlay || !existsSync(join(overlay, "config.toml"))) return sources;
  try {
    const config = Bun.TOML.parse(readFileSync(join(overlay, "config.toml"), "utf8")) as { sources?: Record<string, { adapter?: string }> };
    for (const [id, source] of Object.entries(config.sources ?? {})) {
      if (source.adapter === "t3_sqlite") sources.add(id);
    }
  } catch {
    // Built-in source IDs still work when the optional overlay cannot be read.
  }
  return sources;
}

export async function readInsightsStore<T>(
  start: number | null, end: number, read: (source: InsightsSource) => T,
  dataDir = resolveDataDir(process.argv, process.env),
): Promise<{ value: T } | { reason: string }> {
  if (typeof Bun === "undefined") return { reason: "SQLite requires Bun" };
  if (!dataDir || !existsSync(join(dataDir, "ingest.sqlite"))) return { reason: "no local ingest store found" };
  let db: Database | undefined;
  try {
    let version: { value: string } | null;
    try {
      const { Database } = await import("bun:sqlite");
      db = new Database(join(dataDir, "ingest.sqlite"), { readonly: true });
      db.exec("BEGIN");
      version = db.query<{ value: string }, []>("SELECT value FROM schema_meta WHERE key='schema_version'").get();
    } catch {
      return { reason: "local ingest store could not be read" };
    }
    if (version?.value !== "1") return { reason: "unsupported local ingest schema" };
    return { value: read(new InsightsSource(db, start, end, configuredT3Sources())) };
  } finally {
    db?.close();
  }
}
