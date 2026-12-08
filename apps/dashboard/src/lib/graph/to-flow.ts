import type { GraphEdge, GraphIR, GraphNode, NormalizedSpan } from "@workflow-audit/contracts";
import { tokenSplit, type TokenSplit } from "#lib/metrics.ts";

export const nodeWidth = 248;
export const nodeHeight = 104;

export interface AuditNodeData extends Record<string, unknown> {
  node: GraphNode;
  span: NormalizedSpan | null;
  tokens: TokenSplit | null;
  /** For `loop_cluster` nodes: whether members are hidden. */
  collapsed: boolean | null;
  focused: boolean;
}

export interface AuditEdgeData extends Record<string, unknown> {
  kind: GraphEdge["kind"] | "member";
  contextDeltaTokens: number | null;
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
  if (contextDeltaTokens === null) return 1.5;
  return 1.5 + Math.min(6, Math.log2(1 + Math.abs(contextDeltaTokens) / 10));
}

function edgeLabel(kind: AuditEdgeData["kind"], edge: GraphEdge | null, delta: number | null): string {
  const base = edge?.branch?.label ?? edge?.label ?? kind ?? "";
  if (delta === null) return base.replaceAll("_", " ");
  const sign = delta > 0 ? "+" : delta < 0 ? "−" : "±";
  return `${base.replaceAll("_", " ")} · Δ${sign}${Math.abs(delta)} tok`;
}

/**
 * Convert GraphIR to Svelte Flow nodes and edges. Members of a `loop_cluster`
 * not listed in `expanded` are hidden and their edges reroute to the cluster.
 */
export function toFlow(
  ir: GraphIR,
  spans: readonly NormalizedSpan[],
  expanded: ReadonlySet<string>,
  focus: ReadonlySet<string> = new Set(),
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
      return {
        id: node.id,
        type: "audit",
        width: nodeWidth,
        height: nodeHeight,
        data: {
          node,
          span,
          tokens: tokenSplit(span?.tokenUsage),
          collapsed: node.kind === "loop_cluster" ? !expanded.has(node.id) : null,
          focused: focus.has(node.id),
        },
      };
    });

  const edges: FlowGraph["edges"] = [];
  const seen = new Set<string>();
  const push = (source: string, target: string, kind: AuditEdgeData["kind"], edge: GraphEdge | null) => {
    if (source === target) return;
    const id = `${source}->${target}:${kind ?? ""}`;
    if (seen.has(id)) return;
    seen.add(id);
    const delta = edge?.contextDeltaTokens ?? null;
    const width = edgeStrokeWidth(delta);
    const dash = kind === "member" || kind === "loops_to" ? "stroke-dasharray: 4 3;" : "";
    edges.push({
      id,
      source,
      target,
      label: edgeLabel(kind, edge, delta),
      data: { kind, contextDeltaTokens: delta },
      style: `stroke-width: ${width}px; ${dash}`,
    });
  };

  for (const edge of ir.edges) {
    push(owner.get(edge.from) ?? edge.from, owner.get(edge.to) ?? edge.to, edge.kind, edge);
  }
  for (const node of ir.nodes) {
    if (node.kind !== "loop_cluster" || !expanded.has(node.id)) continue;
    for (const member of node.memberIds ?? []) push(node.id, member, "member", null);
  }
  return { nodes, edges };
}
