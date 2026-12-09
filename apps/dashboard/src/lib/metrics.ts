import type { TokenUsage } from "@workflow-audit/contracts";

export interface TokenSplit {
  cache: number;
  fresh: number;
  output: number;
}

/** Decompose one span. A supplied harness enables the graph listing's legacy fallback. */
export function tokenSplit(usage: TokenUsage | undefined, harness?: string): TokenSplit | null {
  if (!usage) return null;
  const input = usage.inputTokens ?? 0;
  const read = usage.cacheReadTokens ?? 0;
  const output = usage.outputTokens ?? 0;
  let cache = read + (usage.cacheWriteTokens ?? 0);
  let fresh = input;
  if (usage.inputIncludesCache === true) {
    cache = Math.min(input, cache);
    fresh = input - cache;
  } else if (usage.inputIncludesCache == null && harness !== "claude" && harness !== "claude_code") {
    cache = read;
    // Detail views without a harness retain the legacy heuristic for unflagged data.
    fresh = harness === undefined && input < read ? input : Math.max(0, input - read);
  }
  return cache + fresh + output > 0 ? { cache, fresh, output } : null;
}

export function formatTokens(value: number): string {
  const abs = Math.abs(value);
  if (abs >= 1e9) return `${(value / 1e9).toFixed(abs >= 1e10 ? 0 : 1)}B`;
  if (abs >= 1e6) return `${(value / 1e6).toFixed(abs >= 1e7 ? 0 : 1)}M`;
  if (abs >= 1e3) return `${(value / 1e3).toFixed(abs >= 1e4 ? 0 : 1)}k`;
  return String(Math.round(value));
}
