import type { WorktreeClass } from "#lib/insights-types.ts";

const harnessNames: Record<string, string> = {
  claude_code: "Claude Code", codex: "Codex", antigravity: "Antigravity", hermes: "Hermes", gemini_cli: "Gemini CLI",
};
const roleNames: Record<string, string> = {
  main_root: "Orchestrator", helper_other: "Helper", review: "Review", research: "Research", implementation: "Implementierung",
};
export const worktreeClassNames: Record<WorktreeClass, string> = {
  justified_concurrent_write: "Parallel-Write",
  single_writer_overhead: "Single-Writer-Overhead",
  read_only_worktree: "Read-only",
};

export const harnessName = (value: string) => harnessNames[value] ?? value.replaceAll("_", " ");
export const roleName = (value: string) => roleNames[value] ?? value.replaceAll("_", " ");
export const modelName = (value: string | null) => value ?? "Unknown model";
export const unknownModel = "Unknown model";

const effortSuffix = /-(?:tiered-)?(?:minimal|low|medium|high|xhigh|max)$/i;
/** Reasoning-effort variants (`-high`, `-tiered-high`, …) are the same model for every comparison. */
export function baseModel<T extends string | null | undefined>(value: T): T {
  return (value ? value.replace(/^[a-z][\w-]*:(?=\S)/i, "").replace(effortSuffix, "") : value) as T;
}
export const projectName = (value: string | null) => value ?? "Ohne Projekt";

/** Machine identifiers (hex digests, URL-encoded ids) never become labels. */
export function threadTitle(title: string | null | undefined, harness?: string): string {
  const clean = title?.trim();
  if (clean && !/^[0-9a-f]{12,}$/i.test(clean) && !clean.includes("%3A")) return clean;
  return harness ? `Thread ohne Titel · ${harnessName(harness)}` : "Thread ohne Titel";
}

export function humanize(value: string): string {
  const text = value.replaceAll("_", " ").replaceAll("-", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function tokens(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const abs = Math.abs(value);
  if (abs >= 1e9) return `${(value / 1e9).toFixed(abs >= 1e10 ? 0 : 1)}G`;
  if (abs >= 1e6) return `${(value / 1e6).toFixed(abs >= 1e7 ? 0 : 1)}M`;
  if (abs >= 1e3) return `${(value / 1e3).toFixed(abs >= 1e4 ? 0 : 1)}k`;
  return `${Math.round(value)}`;
}

export function signed(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return `${value > 0 ? "+" : value < 0 ? "−" : "±"}${tokens(Math.abs(value))}`;
}

export function pct(value: number | null | undefined, digits = 0): string {
  return value == null || !Number.isFinite(value) ? "—" : `${(value * 100).toFixed(digits)}%`;
}

export function pctRange(low: number | null, high: number | null): string {
  return low == null || high == null ? "" : `[${Math.round(low * 100)}–${Math.round(high * 100)}]`;
}

export function duration(ms: number): string {
  const minutes = ms / 60_000;
  if (minutes < 1) return `${Math.round(ms / 1000)}s`;
  if (minutes < 90) return `${Math.round(minutes)}min`;
  const hours = minutes / 60;
  return hours < 48 ? `${hours.toFixed(1)}h` : `${(hours / 24).toFixed(1)}d`;
}

export function dateTime(ms: number | null): string {
  if (ms == null) return "—";
  return new Date(ms).toLocaleString("de-DE", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

/** Keeps the last two path segments; full paths stay in the title attribute. */
export function shortPath(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts.length > 2 ? `…/${parts.slice(-2).join("/")}` : path;
}

export const metricLabels: Record<string, string> = {
  carryCostTokens: "Carry-Cost (Tokens)", peakContextTokens: "Peak-Kontext (Tokens)", grossLoc: "Brutto-LOC",
  netLoc: "Netto-LOC", reworkLoc: "Rework-LOC", reworkRatio: "Rework-Quote", touchedFiles: "Geänderte Dateien",
  toolCalls: "Tool-Calls", errorRetries: "Error-Retries", duplicateFetches: "Doppel-Fetches", compactions: "Compactions",
  reviewRounds: "Review-Runden", durationMs: "Dauer",
};
