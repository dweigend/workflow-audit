import type { GraphEdge, GraphIR, GraphNode, NormalizedSpan } from "@workflow-audit/contracts";
import { tokenSplit, type TokenSplit } from "#lib/metrics.ts";
import { pairKey, threadForNode, type ThreadInfo, type TransferSummary } from "./view.ts";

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

/** Plain sequence and membership edges are unlabeled unless the IR supplies a label. */
function edgeLabel(kind: AuditEdgeData["kind"], edge: GraphEdge | null, delta: number | null): string {
  const name = edge?.branch?.label ?? edge?.label ?? defaultEdgeLabel(kind);
  const label = name.replaceAll("_", " ");
  return delta === null ? label : [label, edgeDelta(delta)].filter(Boolean).join(" · ");
}

function defaultEdgeLabel(kind: AuditEdgeData["kind"]) {
  return kind === "next" || kind === "member" ? "" : (kind ?? "");
}

function edgeDelta(delta: number): string {
  const sign = delta > 0 ? "+" : delta < 0 ? "−" : "±";
  return `Δ${sign}${Math.abs(delta)}`;
}

function loopOwners(nodes: GraphNode[], expanded: ReadonlySet<string>) {
  const owner = new Map<string, string>();
  for (const node of nodes) {
    if (node.kind !== "loop_cluster" || expanded.has(node.id)) continue;
    for (const member of node.memberIds ?? []) owner.set(member, node.id);
  }
  return owner;
}

function flowEdge(id: string, source: string, target: string, kind: AuditEdgeData["kind"], edge: GraphEdge | null, parallel: number) {
  const delta = edge?.contextDeltaTokens ?? null;
  const width = 1.25 + Math.min(6, Math.log2(1 + Math.abs(delta ?? 0) / 10));
  const dash = kind === "member" || kind === "loops_to" ? "stroke-dasharray: 4 3;" : "";
  return {
    id, source, target,
    label: edgeLabel(kind, edge, delta),
    data: { kind, contextDeltaTokens: delta, parallel } satisfies AuditEdgeData,
    style: `stroke-width: ${width}px; ${dash}`,
  };
}

function nodeSpan(node: GraphNode, spans: ReadonlyMap<string, NormalizedSpan>) {
  return "spanId" in node && node.spanId ? (spans.get(node.spanId) ?? null) : null;
}

function nodeTokens(span: NormalizedSpan | null, thread: ThreadInfo | null) {
  return tokenSplit(span?.tokenUsage) ?? thread?.tokens ?? null;
}

function flowEdges(ir: GraphIR, owner: ReadonlyMap<string, string>, expanded: ReadonlySet<string>) {
  const edges: ReturnType<typeof flowEdge>[] = [];
  const parallel = new Map<string, number>();
  const merged = new Set<string>();

  function push(id: string, source: string, target: string, kind: AuditEdgeData["kind"], edge: GraphEdge | null) {
    const pair = pairKey(source, target);
    const index = parallel.get(pair) ?? 0;
    parallel.set(pair, index + 1);
    edges.push(flowEdge(id, source, target, kind, edge, index));
  }

  function bridge(source: string, target: string, edge: GraphEdge) {
    if (source === target) return;
    const key = `${source}->${target}:${edge.kind ?? ""}`;
    if (merged.has(key)) return;
    merged.add(key);
    push(`r:${key}`, source, target, edge.kind, edge);
  }

  ir.edges.forEach((edge, index) => {
    const source = owner.get(edge.from) ?? edge.from;
    const target = owner.get(edge.to) ?? edge.to;
    if (source === edge.from && target === edge.to) push(`e${index}`, source, target, edge.kind, edge);
    else bridge(source, target, edge);
  });
  for (const node of ir.nodes) {
    if (node.kind !== "loop_cluster" || !expanded.has(node.id)) continue;
    for (const member of node.memberIds ?? []) push(`m:${node.id}->${member}`, node.id, member, "member", null);
  }
  return edges;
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
) {
  const spanById = new Map(spans.map((span) => [span.id, span]));
  const owner = loopOwners(ir.nodes, expanded);
  const nodes = ir.nodes.filter((node) => !owner.has(node.id)).map((node) => {
    const span = nodeSpan(node, spanById);
    const thread = threadForNode(node, enrich.threads);
    const data: AuditNodeData = {
      node, span, thread,
      tokens: nodeTokens(span, thread),
      collapsed: node.kind === "loop_cluster" ? !expanded.has(node.id) : null,
      focused: focus.has(node.id),
      transfers: enrich.transfers?.get(node.id) ?? null,
    };
    return { id: node.id, type: "audit" as const, width: nodeWidth, height: nodeHeight, data };
  });
  return { nodes, edges: flowEdges(ir, owner, expanded) };
}
