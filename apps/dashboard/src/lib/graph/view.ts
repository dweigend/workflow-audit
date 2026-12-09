import type {
  AuditFinding,
  ContextTransferNode,
  GraphEdge,
  GraphIR,
  GraphNode,
  NormalizedSpan,
  OrchestrationTree,
} from "@workflow-audit/contracts";
import { tokenSplit, type TokenSplit } from "#lib/metrics.ts";

/** One thread resolved from the tree summary, spans, and findings. */
export type ThreadInfo = Pick<OrchestrationTree["threads"][number], "threadId" | "harness" | "spanCount" | "startedAtMs"> & {
  title: string | null;
  tokens: TokenSplit | null;
  findingCount: number;
  worst: AuditFinding["severity"] | null;
};

/** Context transfers folded into one thread node. */
export interface TransferSummary {
  events: ContextTransferNode[];
  /** Summed context change, or null when no event carries one. */
  deltaTokens: number | null;
}

type ThreadNode = Extract<GraphNode, { kind: "orchestrator" | "delegate" }>;

function isThreadNode(node: GraphNode): node is ThreadNode {
  return node.kind === "orchestrator" || node.kind === "delegate";
}

export function threadForNode(node: GraphNode | null, threads?: ReadonlyMap<string, ThreadInfo>): ThreadInfo | null {
  return node && isThreadNode(node) ? (threads?.get(node.threadId) ?? null) : null;
}

function spanUsage(spans: readonly NormalizedSpan[], harnesses: ReadonlyMap<string, string>): Map<string, TokenSplit> {
  const usage = new Map<string, TokenSplit>();
  for (const span of spans) {
    if (span.kind !== "llm") continue;
    const split = tokenSplit(span.tokenUsage, harnesses.get(span.threadId), span.sourceId);
    if (!split) continue;
    const sum = usage.get(span.threadId);
    if (sum) {
      sum.cache += split.cache;
      sum.fresh += split.fresh;
      sum.output += split.output;
    } else {
      usage.set(span.threadId, split);
    }
  }
  return usage;
}

const rank = { info: 1, warning: 2, error: 3 } as const;

function countFindings(info: Map<string, ThreadInfo>, findings: readonly AuditFinding[]): void {
  for (const finding of findings) {
    const thread = info.get(finding.threadId);
    if (!thread) continue;
    thread.findingCount += 1;
    if (!thread.worst || rank[finding.severity] > rank[thread.worst]) thread.worst = finding.severity;
  }
}

/** Resolve every tree thread in one pass over spans and findings. Span usage wins over the summary total. */
export function threadInfo(
  tree: OrchestrationTree | null,
  spans: readonly NormalizedSpan[],
  findings: readonly AuditFinding[],
): Map<string, ThreadInfo> {
  const threads = tree?.threads ?? [];
  const usage = spanUsage(spans, new Map(threads.map(({ threadId, harness }) => [threadId, harness])));
  const info = new Map<string, ThreadInfo>(threads.map(({ threadId, title, harness, sourceId, spanCount, startedAtMs, tokenUsage }) => [
    threadId, {
      threadId, harness, spanCount, startedAtMs,
      title: title?.trim() || null,
      tokens: usage.get(threadId) ?? tokenSplit(tokenUsage, harness, sourceId),
      findingCount: 0,
      worst: null,
    },
  ]));
  countFindings(info, findings);
  return info;
}

export function pairKey(a: string, b: string): string {
  return a < b ? `${a}\u0000${b}` : `${b}\u0000${a}`;
}

export function indexThreadNodes<T>(nodes: readonly T[], graphNode: (item: T) => GraphNode, id: (item: T) => string) {
  const ids = new Map<string, string>();
  for (const item of nodes) {
    const node = graphNode(item);
    if (isThreadNode(node) && !ids.has(node.threadId)) ids.set(node.threadId, id(item));
  }
  return ids;
}

function mergeDelta(total: number | null, delta: number | undefined) {
  return delta === undefined ? total : (total ?? 0) + delta;
}

function summarizeTransfers(events: ContextTransferNode[], nodeOfThread: ReadonlyMap<string, string>) {
  const transfers = new Map<string, TransferSummary>();
  for (const event of events) {
    const owners = new Set([nodeOfThread.get(event.fromThreadId), nodeOfThread.get(event.toThreadId)]);
    for (const owner of owners) {
      if (!owner) continue;
      const summary = transfers.get(owner) ?? { events: [], deltaTokens: null };
      summary.events.push(event);
      summary.deltaTokens = mergeDelta(summary.deltaTokens, event.contextDeltaTokens);
      transfers.set(owner, summary);
    }
  }
  return transfers;
}

function bridgeTransfer(edges: GraphEdge[], into: GraphEdge[], outOf: GraphEdge[], joined: Set<string>) {
  for (const { from } of into) {
    for (const { to } of outOf) {
      const key = pairKey(from, to);
      if (from === to || joined.has(key)) continue;
      joined.add(key);
      edges.push({ from, to, kind: "transfers_context" });
    }
  }
}

export function groupGraphItems<K, V>(items: readonly V[], key: (item: V) => K): Map<K, V[]> {
  const groups = new Map<K, V[]>();
  for (const item of items) {
    const id = key(item);
    const group = groups.get(id);
    if (group) group.push(item);
    else groups.set(id, [item]);
  }
  return groups;
}

function foldTransfers(ir: GraphIR, ids: ReadonlySet<string>): GraphIR {
  const edges = ir.edges.filter(({ from, to }) => !ids.has(from) && !ids.has(to));
  const joined = new Set(edges.map(({ from, to }) => pairKey(from, to)));
  const into = groupGraphItems(ir.edges.filter(({ from, to }) => !ids.has(from) && ids.has(to)), (edge) => edge.to);
  const outOf = groupGraphItems(ir.edges.filter(({ from, to }) => ids.has(from) && !ids.has(to)), (edge) => edge.from);
  for (const id of ids) bridgeTransfer(edges, into.get(id) ?? [], outOf.get(id) ?? [], joined);
  return { schemaVersion: 1, nodes: ir.nodes.filter(({ id }) => !ids.has(id)), edges };
}

function delegateParents(nodes: GraphNode[], nodeOfThread: ReadonlyMap<string, string>) {
  const parent = new Map<string, string>();
  for (const node of nodes) {
    if (node.kind !== "delegate") continue;
    const owner = nodeOfThread.get(node.parentThreadId);
    if (owner && owner !== node.id) parent.set(node.id, owner);
  }
  return parent;
}

interface ViewOptions {
  fold: boolean;
  findingsOnly: boolean;
  threads: ReadonlyMap<string, ThreadInfo>;
  rootThreadId?: string;
}

function findingsBranch(nodes: GraphNode[], parent: ReadonlyMap<string, string>, { threads, rootThreadId }: ViewOptions) {
  const keep = new Set<string>();
  const entries = nodes.filter(isThreadNode).filter((node) =>
    node.kind === "orchestrator" || node.threadId === rootThreadId || threads.get(node.threadId)?.findingCount,
  );
  for (const node of entries) {
    for (let id: string | undefined = node.id; id && !keep.has(id); id = parent.get(id)) keep.add(id);
  }
  return keep;
}

function filterFindings(ir: GraphIR, nodeOfThread: ReadonlyMap<string, string>, options: ViewOptions): GraphIR {
  const keep = findingsBranch(ir.nodes, delegateParents(ir.nodes, nodeOfThread), options);
  const kept = (threadId: string | undefined) => {
    const id = threadId && nodeOfThread.get(threadId);
    return Boolean(id && keep.has(id));
  };
  const nodes = ir.nodes.filter((node) => {
    if (isThreadNode(node)) return keep.has(node.id);
    if (node.kind === "context_transfer" || node.kind === "handoff") return kept(node.fromThreadId) && kept(node.toThreadId);
    return "threadId" in node && kept(node.threadId);
  });
  const ids = new Set(nodes.map((node) => node.id));
  return { schemaVersion: 1, nodes, edges: ir.edges.filter((edge) => ids.has(edge.from) && ids.has(edge.to)) };
}

/**
 * Fold context transfers by bridging previously unjoined pairs, so return
 * transfers never add back-edges. Filter findings with their ancestor threads.
 * Transfer summaries always come from the full IR.
 */
export function viewGraph(ir: GraphIR, options: ViewOptions) {
  const nodeOfThread = indexThreadNodes(ir.nodes, (node) => node, (node) => node.id);
  const events = ir.nodes.filter((node) => node.kind === "context_transfer");
  const transfers = summarizeTransfers(events, nodeOfThread);
  let graph = { schemaVersion: 1 as const, nodes: ir.nodes, edges: ir.edges };
  if (options.fold && events.length) graph = foldTransfers(graph, new Set(events.map((event) => event.id)));
  if (options.findingsOnly) graph = filterFindings(graph, nodeOfThread, options);
  return { graph, transfers };
}
