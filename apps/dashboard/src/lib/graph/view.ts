import type {
  AuditFinding,
  ContextTransferNode,
  GraphEdge,
  GraphIR,
  GraphNode,
  NormalizedSpan,
  OrchestrationTree,
  TokenUsage,
} from "@workflow-audit/contracts";
import { tokenSplit, type TokenSplit } from "#lib/metrics.ts";

/** One thread of a tree, resolved from the tree summary, its spans, and its findings. */
export interface ThreadInfo {
  threadId: string;
  title: string | null;
  harness: string | null;
  spanCount: number;
  startedAtMs: number | null;
  tokens: TokenSplit | null;
  findingCount: number;
  worst: AuditFinding["severity"] | null;
}

/** Context transfers folded into one thread node. */
export interface TransferSummary {
  events: ContextTransferNode[];
  /** Summed context change, or null when no event carries one. */
  deltaTokens: number | null;
}

export interface GraphView {
  graph: GraphIR;
  /** Context transfers per orchestrator or delegate node id, always computed from the full graph. */
  transfers: Map<string, TransferSummary>;
}

const rank = { info: 1, warning: 2, error: 3 } as const;

export function isThreadNode(node: GraphNode): node is Extract<GraphNode, { kind: "orchestrator" | "delegate" }> {
  return node.kind === "orchestrator" || node.kind === "delegate";
}

/** Resolve every tree thread in one pass over spans and findings. Span usage wins over the summary total. */
export function threadInfo(
  tree: OrchestrationTree | null,
  spans: readonly NormalizedSpan[],
  findings: readonly AuditFinding[],
): Map<string, ThreadInfo> {
  const usage = new Map<string, Required<Pick<TokenUsage, "inputTokens" | "outputTokens" | "cacheReadTokens">>>();
  for (const span of spans) {
    const u = span.tokenUsage;
    if (!u) continue;
    const sum = usage.get(span.threadId) ?? { inputTokens: 0, outputTokens: 0, cacheReadTokens: 0 };
    sum.inputTokens += u.inputTokens ?? 0;
    sum.outputTokens += u.outputTokens ?? 0;
    sum.cacheReadTokens += u.cacheReadTokens ?? 0;
    usage.set(span.threadId, sum);
  }
  const info = new Map<string, ThreadInfo>();
  for (const thread of tree?.threads ?? []) {
    info.set(thread.threadId, {
      threadId: thread.threadId,
      title: thread.title?.trim() || null,
      harness: thread.harness,
      spanCount: thread.spanCount,
      startedAtMs: thread.startedAtMs,
      tokens: tokenSplit(usage.get(thread.threadId)) ?? tokenSplit(thread.tokenUsage),
      findingCount: 0,
      worst: null,
    });
  }
  for (const finding of findings) {
    const thread = info.get(finding.threadId);
    if (!thread) continue;
    thread.findingCount += 1;
    if (!thread.worst || rank[finding.severity] > rank[thread.worst]) thread.worst = finding.severity;
  }
  return info;
}

function pairKey(a: string, b: string): string {
  return a < b ? `${a}\u0000${b}` : `${b}\u0000${a}`;
}

/**
 * Derive the graph to draw. `fold` removes `context_transfer` nodes and keeps one
 * edge per bridged node pair only where no edge joins the pair yet, so return
 * transfers never add back-edges. `findingsOnly` keeps the root, threads with
 * findings, and their ancestors. The GraphIR itself is never changed.
 */
export function viewGraph(
  ir: GraphIR,
  options: { fold: boolean; findingsOnly: boolean; threads: ReadonlyMap<string, ThreadInfo>; rootThreadId?: string },
): GraphView {
  const nodeOfThread = new Map<string, string>();
  for (const node of ir.nodes) if (isThreadNode(node) && !nodeOfThread.has(node.threadId)) nodeOfThread.set(node.threadId, node.id);

  const transfers = new Map<string, TransferSummary>();
  const transferIds = new Set<string>();
  for (const node of ir.nodes) {
    if (node.kind !== "context_transfer") continue;
    transferIds.add(node.id);
    const owners = new Set([nodeOfThread.get(node.fromThreadId), nodeOfThread.get(node.toThreadId)]);
    for (const owner of owners) {
      if (!owner) continue;
      const summary = transfers.get(owner) ?? { events: [], deltaTokens: null };
      summary.events.push(node);
      if (node.contextDeltaTokens !== undefined) summary.deltaTokens = (summary.deltaTokens ?? 0) + node.contextDeltaTokens;
      transfers.set(owner, summary);
    }
  }

  let nodes = ir.nodes;
  let edges = ir.edges;
  if (options.fold && transferIds.size) {
    nodes = nodes.filter((node) => !transferIds.has(node.id));
    edges = edges.filter((edge) => !transferIds.has(edge.from) && !transferIds.has(edge.to));
    const joined = new Set(edges.map((edge) => pairKey(edge.from, edge.to)));
    const into = new Map<string, string[]>();
    const outOf = new Map<string, string[]>();
    for (const edge of ir.edges) {
      if (transferIds.has(edge.to) && !transferIds.has(edge.from)) into.set(edge.to, [...(into.get(edge.to) ?? []), edge.from]);
      if (transferIds.has(edge.from) && !transferIds.has(edge.to)) outOf.set(edge.from, [...(outOf.get(edge.from) ?? []), edge.to]);
    }
    const bridged: GraphEdge[] = [];
    for (const id of transferIds) {
      for (const from of into.get(id) ?? []) {
        for (const to of outOf.get(id) ?? []) {
          const key = pairKey(from, to);
          if (from === to || joined.has(key)) continue;
          joined.add(key);
          bridged.push({ from, to, kind: "transfers_context" });
        }
      }
    }
    edges = [...edges, ...bridged];
  }

  if (options.findingsOnly) {
    const parent = new Map<string, string>();
    for (const node of nodes) {
      if (node.kind !== "delegate") continue;
      const owner = nodeOfThread.get(node.parentThreadId);
      if (owner && owner !== node.id) parent.set(node.id, owner);
    }
    const keep = new Set<string>();
    for (const node of nodes) {
      if (!isThreadNode(node)) continue;
      const isRoot = node.kind === "orchestrator" || node.threadId === options.rootThreadId;
      if (!isRoot && !options.threads.get(node.threadId)?.findingCount) continue;
      for (let id: string | undefined = node.id; id && !keep.has(id); id = parent.get(id)) keep.add(id);
    }
    const kept = (threadId: string | undefined) => {
      const id = threadId && nodeOfThread.get(threadId);
      return Boolean(id && keep.has(id));
    };
    nodes = nodes.filter((node) => {
      if (isThreadNode(node)) return keep.has(node.id);
      if (node.kind === "context_transfer" || node.kind === "handoff") return kept(node.fromThreadId) && kept(node.toThreadId);
      return "threadId" in node && kept(node.threadId);
    });
    const ids = new Set(nodes.map((node) => node.id));
    edges = edges.filter((edge) => ids.has(edge.from) && ids.has(edge.to));
  }

  return { graph: { schemaVersion: 1, nodes, edges }, transfers };
}
