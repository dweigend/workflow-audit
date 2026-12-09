import { execFile } from "node:child_process";
import { accessSync, constants, existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { error } from "@sveltejs/kit";
import { insightWindows, type ForensicsData, type InsightFilters, type InsightsData } from "#lib/insights-types.ts";
import { baseModel } from "#lib/insights/format.ts";
import { spearmanRho, wilsonCI } from "#lib/stats.ts";
import { resolveDataDir, resolveOverlayDir } from "./config";
import { fixtureForensics, fixtureInsights } from "./insights-fixture";

type Data = Omit<InsightsData, "source" | "filters" | "windowStartMs" | "windowEndMs">;
type Forensics = Omit<ForensicsData, "source">;
const missing = "no local ingest store found";

export function parseInsightFilters(params: URLSearchParams): InsightFilters | null {
  const window = insightWindows.find((value) => value === (params.get("window") ?? "30d"));
  if (!window) return null;
  return { window, project: params.get("project") || null,
    harness: params.get("harness") || null, model: baseModel(params.get("model")) || null };
}

function binary() {
  if (process.env.WORKFLOW_AUDIT_BIN) return process.env.WORKFLOW_AUDIT_BIN;
  for (let dir = dirname(fileURLToPath(import.meta.url)); ; dir = dirname(dir)) {
    const candidate = join(dir, ".venv", "bin", "workflow-audit");
    if (existsSync(candidate)) return candidate;
    if (dir === dirname(dir)) return "workflow-audit";
  }
}

function call(args: string[], input?: object): Promise<unknown> {
  return new Promise((resolve, reject) => {
    const child = execFile(binary(), ["dashboard-view", ...args], {
      maxBuffer: 32 * 1024 * 1024, timeout: 30_000,
    }, (error, stdout) => {
      if (error) return reject(error);
      try {
        resolve(JSON.parse(stdout));
      } catch (error) {
        reject(error);
      }
    });
    if (input) {
      child.stdin?.on("error", reject);
      child.stdin?.end(JSON.stringify(input));
    }
  });
}

async function liveView(args: string[]): Promise<unknown> {
  try {
    return await call(args);
  } catch (cause) {
    console.error("workflow-audit dashboard-view failed", cause);
    error(500, "The local ingest store could not be queried");
  }
}

function storeArgs(end: number, dataDir: string | null): string[] | { reason: string } {
  if (!dataDir) return { reason: missing };
  try {
    accessSync(join(dataDir, "ingest.sqlite"), constants.R_OK);
  } catch (error) {
    return { reason: (error as NodeJS.ErrnoException).code === "ENOENT"
      ? missing : "local ingest store could not be read" };
  }
  const overlay = resolveOverlayDir(process.argv, process.env);
  return ["--data-dir", resolve(dataDir), "--end-ms", String(end), ...(overlay ? ["--overlay", resolve(overlay)] : [])];
}

function reason(payload: unknown): string | null {
  if (typeof payload === "object" && payload && "reason" in payload && typeof payload.reason === "string") {
    return payload.reason;
  }
  return null;
}

function view(payload: unknown): Data {
  if (typeof payload !== "object" || !payload || !("v1ReviewImpact" in payload) ||
    !("v2ContextPareto" in payload) || !("v3WorktreeLanes" in payload) || !("v4Explorer" in payload)) {
    throw new Error("Invalid workflow-audit Insights response");
  }
  return payload as Data;
}

function localFixture(fixture: ReturnType<typeof fixtureInsights>): Data {
  const { records, v2ContextPareto, gitLanes, worktreeLanes } = fixture;
  const metrics = [
    "carryCostTokens", "peakContextTokens", "grossLoc", "netLoc", "reworkLoc", "reworkRatio", "touchedFiles",
    "toolCalls", "errorRetries", "duplicateFetches", "compactions", "reviewRounds", "durationMs",
  ] as const satisfies Data["v4Explorer"]["metrics"];
  const series = metrics.map((metric) => records.map((record) => record[metric]));
  const writtenWorktrees = new Map<string, boolean>();
  for (const lane of worktreeLanes) {
    if (lane.worktreeKey) writtenWorktrees.set(lane.worktreeKey, lane.writes > 0 || writtenWorktrees.get(lane.worktreeKey) === true);
  }
  return {
    v1ReviewImpact: { reviewers: [], rounds: [] },
    v2ContextPareto,
    v3WorktreeLanes: {
      gitLanes, worktreeLanes,
      readOnlyRate: wilsonCI(worktreeLanes.filter((lane) => lane.classification === "read_only_worktree").length, worktreeLanes.length),
      concurrentWriteRate: wilsonCI(worktreeLanes.filter((lane) => lane.classification === "justified_concurrent_write").length, worktreeLanes.length),
      readOnlyWorktreeRate: wilsonCI([...writtenWorktrees.values()].filter((written) => !written).length, writtenWorktrees.size),
    },
    v4Explorer: {
      records, metrics, cohortThreads: records.length,
      spearman: series.map((y) => series.map((x) => spearmanRho(x, y))),
      funnels: [], funnelBasis: "",
    },
  };
}

/** GET /api/insights?window=30d&harness=codex */
export async function loadInsights(
  filters: InsightFilters, end = Date.now(), dataDir = resolveDataDir(process.argv, process.env),
): Promise<InsightsData> {
  const start = filters.window === "all" ? null : end - Number.parseInt(filters.window) * 86_400_000;
  const metadata = { filters, windowStartMs: start, windowEndMs: end };
  const args = storeArgs(end, dataDir);
  const flags = (["project", "model", "harness"] as const).flatMap((key) =>
    filters[key] ? [`--${key}=${filters[key]}`] : []);
  const payload = Array.isArray(args) ? await liveView([...args, "--window", filters.window, ...flags]) : args;
  const fallback = reason(payload);
  if (!fallback) return { ...view(payload), ...metadata, source: { kind: "sqlite" } };
  const fixture = fixtureInsights(filters, start, end);
  let data: Data;
  try {
    data = view(await call(["--fixture-stdin"], fixture));
  } catch {
    data = localFixture(fixture);
  }
  return { ...data, ...metadata, source: { kind: "fixture", reason: fallback } };
}

/** GET /api/forensics/example-thread-1 */
export async function loadForensics(
  threadId: string, end = Date.now(), dataDir = resolveDataDir(process.argv, process.env),
): Promise<ForensicsData | null> {
  const args = storeArgs(end, dataDir);
  const payload = Array.isArray(args) ? await liveView([...args, `--thread=${threadId}`]) : args;
  const fallback = reason(payload);
  if (fallback) {
    const fixture = fixtureForensics(threadId, end);
    return fixture && { ...fixture, source: { kind: "fixture", reason: fallback } };
  }
  if (payload === null) return null;
  if (typeof payload !== "object" || !("context" in payload) || !("linkedThreads" in payload) ||
    !("topCarryCostSpans" in payload) || !("episodes" in payload)) {
    throw new Error("Invalid workflow-audit Forensics response");
  }
  return { ...payload as Forensics, source: { kind: "sqlite" } };
}
