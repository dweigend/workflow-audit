import type { GraphEdge, GraphIR, GraphNode, NormalizedSpan } from "@workflow-audit/contracts";
import { tokenSplit, type TokenSplit } from "#lib/metrics.ts";
import type { ThreadInfo, TransferSummary } from "./view.ts";

export const nodeWidth = 208;
export const nodeHeight = 58;

export interface AuditNodeData extends Record<string, unknown> {
  node: GraphNode;
  span: NormalizedSpan | null;
  tokens: TokenSplit | null;
  /** For `loop_cluster` nodes: whether members are hidden. */
  collapsed: boolean | null;
  focused: boolean;
  /** Tree thread behind an `orchestrator` or `delegate` node. */
  thread: ThreadInfo | null;
  /** Context transfers folded into this node. */
  transfers: TransferSummary | null;
}

export interface AuditEdgeData extends Record<string, unknown> {
  kind: GraphEdge["kind"] | "member";
  contextDeltaTokens: number | null;
  /** Position among edges joining the same two nodes, so parallel edges can be drawn apart. */
  parallel: number;
  /** Precomputed orthogonal path from the trunk grid layout. */
  route?: string;
}

export interface FlowGraph {
  nodes: { id: string; type: "audit"; data: AuditNodeData; width: number; height: number }[];
  edges: {
    id: string;
    source: string;
    target: string;
    label: string;
    data: AuditEdgeData;
    style: string;
  }[];
}

/** Stroke width in px for an edge's absolute context change. Unknown change keeps the base width. */
export function edgeStrokeWidth(contextDeltaTokens: number | null): number {
  if (contextDeltaTokens === null) return 1.25;
  return 1.25 + Math.min(6, Math.log2(1 + Math.abs(contextDeltaTokens) / 10));
}

/** Plain sequence edges stay unlabeled; every other kind, branch, label, or context change is shown. */
function edgeLabel(kind: AuditEdgeData["kind"], edge: GraphEdge | null, delta: number | null): string {
  const named = edge?.branch?.label ?? edge?.label ?? (kind === "next" || kind === "member" || !kind ? "" : kind);
  const base = named.replaceAll("_", " ");
  if (delta === null) return base;
  const sign = delta > 0 ? "+" : delta < 0 ? "−" : "±";
  return `${base ? `${base} · ` : ""}Δ${sign}${Math.abs(delta)}`;
}

/**
 * Convert GraphIR to Svelte Flow nodes and edges. Members of a `loop_cluster`
 * not listed in `expanded` are hidden and their edges reroute to the cluster.
 * Edges between visible nodes keep a one-to-one mapping to the IR, including
 * parallel edges and self-loops. Rerouted edges merge, and edges that fall
 * entirely inside a collapsed loop are hidden with it.
 */
export function toFlow(
  ir: GraphIR,
  spans: readonly NormalizedSpan[],
  expanded: ReadonlySet<string>,
  focus: ReadonlySet<string> = new Set(),
  enrich: { threads?: ReadonlyMap<string, ThreadInfo>; transfers?: ReadonlyMap<string, TransferSummary> } = {},
): FlowGraph {
  const spanById = new Map(spans.map((span) => [span.id, span]));
  const owner = new Map<string, string>();
  for (const node of ir.nodes) {
    if (node.kind !== "loop_cluster" || expanded.has(node.id)) continue;
    for (const member of node.memberIds ?? []) owner.set(member, node.id);
  }

  const nodes: FlowGraph["nodes"] = ir.nodes
    .filter((node) => !owner.has(node.id))
    .map((node) => {
      const span = "spanId" in node && node.spanId ? (spanById.get(node.spanId) ?? null) : null;
      const thread = node.kind === "orchestrator" || node.kind === "delegate" ? (enrich.threads?.get(node.threadId) ?? null) : null;
      return {
        id: node.id,
        type: "audit",
        width: nodeWidth,
        height: nodeHeight,
        data: {
          node,
          span,
          tokens: tokenSplit(span?.tokenUsage) ?? thread?.tokens ?? null,
          collapsed: node.kind === "loop_cluster" ? !expanded.has(node.id) : null,
          focused: focus.has(node.id),
          thread,
          transfers: enrich.transfers?.get(node.id) ?? null,
        },
      };
    });

  const edges: FlowGraph["edges"] = [];
  const merged = new Set<string>();
  const parallel = new Map<string, number>();
  const push = (id: string, source: string, target: string, kind: AuditEdgeData["kind"], edge: GraphEdge | null) => {
    const pair = source < target ? `${source}\u0000${target}` : `${target}\u0000${source}`;
    const index = parallel.get(pair) ?? 0;
    parallel.set(pair, index + 1);
    const delta = edge?.contextDeltaTokens ?? null;
    const dash = kind === "member" || kind === "loops_to" ? "stroke-dasharray: 4 3;" : "";
    edges.push({
      id,
      source,
      target,
      label: edgeLabel(kind, edge, delta),
      data: { kind, contextDeltaTokens: delta, parallel: index },
      style: `stroke-width: ${edgeStrokeWidth(delta)}px; ${dash}`,
    });
  };

  ir.edges.forEach((edge, index) => {
    const source = owner.get(edge.from) ?? edge.from;
    const target = owner.get(edge.to) ?? edge.to;
    if (source === edge.from && target === edge.to) {
      push(`e${index}`, source, target, edge.kind, edge);
      return;
    }
    if (source === target) return;
    const key = `${source}->${target}:${edge.kind ?? ""}`;
    if (merged.has(key)) return;
    merged.add(key);
    push(`r:${key}`, source, target, edge.kind, edge);
  });
  for (const node of ir.nodes) {
    if (node.kind !== "loop_cluster" || !expanded.has(node.id)) continue;
    for (const member of node.memberIds ?? []) push(`m:${node.id}->${member}`, node.id, member, "member", null);
  }
  return { nodes, edges };
}
