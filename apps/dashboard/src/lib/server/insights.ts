import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { insightWindows, type ForensicsData, type InsightFilters, type InsightsData } from "#lib/insights-types.ts";
import { baseModel } from "#lib/insights/format.ts";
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
    const child = execFile(binary(), ["dashboard-view", ...args], { maxBuffer: 32 * 1024 * 1024 }, (error, stdout) => {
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

function storeArgs(end: number, dataDir: string | null): string[] | null {
  if (!dataDir || !existsSync(join(dataDir, "ingest.sqlite"))) return null;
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

/** GET /api/insights?window=30d&harness=codex */
export async function loadInsights(
  filters: InsightFilters, end = Date.now(), dataDir = resolveDataDir(process.argv, process.env),
): Promise<InsightsData> {
  const start = filters.window === "all" ? null : end - Number.parseInt(filters.window) * 86_400_000;
  const metadata = { filters, windowStartMs: start, windowEndMs: end };
  const args = storeArgs(end, dataDir);
  const flags = (["project", "model", "harness"] as const).flatMap((key) =>
    filters[key] ? [`--${key}=${filters[key]}`] : []);
  const payload = args ? await call([...args, "--window", filters.window, ...flags]) : { reason: missing };
  const fallback = reason(payload);
  if (!fallback) return { ...view(payload), ...metadata, source: { kind: "sqlite" } };
  const fixture = await call(["--fixture-stdin"], fixtureInsights(filters, start, end));
  return { ...view(fixture), ...metadata, source: { kind: "fixture", reason: fallback } };
}

/** GET /api/forensics/example-thread-1 */
export async function loadForensics(
  threadId: string, end = Date.now(), dataDir = resolveDataDir(process.argv, process.env),
): Promise<ForensicsData | null> {
  const args = storeArgs(end, dataDir);
  const payload = args ? await call([...args, `--thread=${threadId}`]) : { reason: missing };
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
