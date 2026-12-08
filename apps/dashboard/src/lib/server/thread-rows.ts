import type {
  AuditFinding,
  GraphIR,
  NormalizedSpan,
  OrchestrationTree,
  ThreadSummary,
} from "@workflow-audit/contracts";
import { tokenSplit } from "#lib/metrics.ts";
import type { GraphKind, ThreadRow } from "#lib/types.ts";

export interface ThreadGraph {
  kind: GraphKind;
  graph: GraphIR;
  tree: OrchestrationTree | null;
}

/** Nodes in a graph that belong to one thread. */
export function threadNodeIds(graph: GraphIR, threadId: string): string[] {
  return graph.nodes
    .filter((node) => "threadId" in node && node.threadId === threadId)
    .map((node) => node.id);
}

/**
 * Score a thread from its spans, loops, and findings. This is the demo
 * heuristic for fixture data; the audit engine supplies its own score.
 */
export function scoreThread(
  thread: ThreadSummary,
  spans: NormalizedSpan[],
  findings: AuditFinding[],
  owner: ThreadGraph | null,
): ThreadRow {
  let total = 0;
  let cache = 0;
  const loopMembers = new Map<string, number>();
  const loops = owner?.graph.nodes.filter((node) => node.kind === "loop_cluster") ?? [];
  for (const loop of loops) {
    for (const member of loop.memberIds ?? []) loopMembers.set(member, loop.iterationCount);
  }
  let waste = 0;
  for (const span of spans) {
    const split = tokenSplit(span.tokenUsage);
    if (!split) continue;
    const spanTotal = split.cache + split.fresh + split.output;
    total += spanTotal;
    cache += split.cache;
    const node = owner?.graph.nodes.find((n) => "spanId" in n && n.spanId === span.id);
    const iterations = node ? loopMembers.get(node.id) : undefined;
    if (iterations && iterations > 1) waste += (spanTotal * (iterations - 1)) / iterations;
  }
  const wasteRatio = total > 0 ? waste / total : 0;
  const loopCount = owner?.kind === "single_thread" ? loops.length : 0;
  return {
    threadId: thread.threadId,
    title: thread.title ?? thread.threadId,
    harness: thread.harness,
    startedAtMs: thread.startedAtMs,
    totalTokens: total,
    cacheReadTokens: cache,
    wasteRatio,
    outlierScore: Number((findings.length + loopCount + wasteRatio).toFixed(2)),
    loopCount,
    findingCount: findings.length,
    graphKind: owner?.kind ?? null,
  };
}
