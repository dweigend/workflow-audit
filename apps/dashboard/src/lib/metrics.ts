import type { TokenUsage } from "@workflow-audit/contracts";
import type { DailyCommits, DailyHarnessMetrics } from "./types";

export interface TokenSplit {
  cache: number;
  fresh: number;
  output: number;
}

/**
 * Split usage into cached input, fresh input, and output.
 * `inputTokens` includes cache reads when it is at least as large; otherwise the
 * harness reported them separately and all input counts as fresh.
 */
export function tokenSplit(usage: TokenUsage | undefined): TokenSplit | null {
  if (!usage) return null;
  const input = usage.inputTokens ?? 0;
  const cache = usage.cacheReadTokens ?? 0;
  const fresh = input >= cache ? input - cache : input;
  const output = usage.outputTokens ?? 0;
  if (cache + fresh + output === 0) return null;
  return { cache, fresh, output };
}

export function ratio(part: number, whole: number): number {
  return whole > 0 ? part / whole : 0;
}

export function formatTokens(value: number): string {
  const abs = Math.abs(value);
  if (abs >= 1e9) return `${(value / 1e9).toFixed(abs >= 1e10 ? 0 : 1)}B`;
  if (abs >= 1e6) return `${(value / 1e6).toFixed(abs >= 1e7 ? 0 : 1)}M`;
  if (abs >= 1e3) return `${(value / 1e3).toFixed(abs >= 1e4 ? 0 : 1)}k`;
  return String(Math.round(value));
}

export function formatPercent(value: number): string {
  return `${(value * 100).toFixed(1)}%`;
}

export const dayMs = 86_400_000;

/** UTC calendar day (`YYYY-MM-DD`) of a timestamp. */
export function dayOf(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

/** The `count` UTC calendar days ending at `endDay`, oldest first, including days without data. */
export function calendarDays(endDay: string, count: number): string[] {
  const end = Date.parse(`${endDay}T00:00:00Z`);
  return Array.from({ length: count }, (_, index) => dayOf(end - (count - 1 - index) * dayMs));
}

export interface HealthTotals {
  totalTokens: number;
  wasteRatio: number;
  cacheHitRatio: number;
  tokensPerCommit: number | null;
}

/** Headline totals for the selected harnesses and days. */
export function healthTotals(daily: DailyHarnessMetrics[], commits: DailyCommits[], days: readonly string[]): HealthTotals {
  const sum = (pick: (row: DailyHarnessMetrics) => number) =>
    daily.reduce((total, row) => total + pick(row), 0);
  const totalTokens = sum((row) => row.totalTokens);
  const inWindow = new Set(days);
  const integrated = commits
    .filter((row) => inWindow.has(row.day))
    .reduce((total, row) => total + row.integratedCommits, 0);
  return {
    totalTokens,
    wasteRatio: ratio(sum((row) => row.wasteTokens), sum((row) => row.scoredTokens)),
    cacheHitRatio: ratio(sum((row) => row.cacheReadTokens), sum((row) => row.inputTokens)),
    tokensPerCommit: integrated > 0 ? totalTokens / integrated : null,
  };
}
