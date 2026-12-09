import type { GraphIR, TokenUsage } from "@workflow-audit/contracts";
import { tokenSplit, type TokenSplit } from "#lib/metrics.ts";

export function threadNodeIds(graph: GraphIR, threadId: string): string[] {
  return graph.nodes.filter((node) => "threadId" in node && node.threadId === threadId).map((node) => node.id);
}

export function sumTokens(spans: Iterable<{ usage?: TokenUsage; harness: string; sourceId: string }>): TokenSplit {
  const total = { cache: 0, fresh: 0, output: 0 };
  for (const { usage, harness, sourceId } of spans) {
    const split = tokenSplit(usage, sourceId === "t3" ? "t3" : harness);
    if (!split) continue;
    total.cache += split.cache;
    total.fresh += split.fresh;
    total.output += split.output;
  }
  return total;
}
