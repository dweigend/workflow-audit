import type { TokenUsage } from "@workflow-audit/contracts";

export interface TokenSplit {
  cache: number;
  fresh: number;
  output: number;
}

/** Decompose one span before combining usage across calls. */
export function tokenSplit(
  usage: (TokenUsage & { cacheCreationTokens?: number }) | undefined, harness?: string, sourceId?: string,
): TokenSplit | null {
  if (!usage) return null;
  const input = usage.inputTokens ?? 0;
  const read = usage.cacheReadTokens ?? 0;
  const output = usage.outputTokens ?? 0;
  let cache = read + (usage.cacheWriteTokens ?? usage.cacheCreationTokens ?? 0);
  let fresh = input;
  if (usage.inputIncludesCache === true) {
    cache = Math.min(input, cache);
    fresh = input - cache;
  } else if (usage.inputIncludesCache == null) {
    const t3 = sourceId === "t3" || sourceId?.startsWith("t3_") || sourceId?.startsWith("t3-");
    const claude = harness === "claude" || harness === "claude_code";
    if (t3 || (!claude && (harness !== undefined || input >= cache))) {
      fresh = Math.max(0, input - cache);
    }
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
