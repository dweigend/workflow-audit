import type { GraphEdge } from "@workflow-audit/contracts";
import { nodeHeight, nodeWidth, type AuditNodeData } from "./to-flow.ts";

/** Above this many direct children, an orchestration tree switches from ELK to the trunk grid. */
export const fanoutLimit = 8;
const colGap = 24;
/** Vertical gap between rows; its middle is the horizontal rail channel. */
const rowGap = 36;
/** Children sit this far right of their parent, leaving the spine column free. */
const indent = 48;
/** Spine x offset inside the parent's left edge. */
const spineOffset = 16;

/** Largest number of `delegates` edges leaving one node. */
export function maxFanout(edges: readonly Pick<GraphEdge, "from" | "kind">[]): number {
  const count = new Map<string, number>();
  let max = 0;
  for (const edge of edges) {
    if (edge.kind !== "delegates") continue;
    const next = (count.get(edge.from) ?? 0) + 1;
    count.set(edge.from, next);
    max = Math.max(max, next);
  }
  return max;
}

interface GridNode {
  id: string;
  data: Pick<AuditNodeData, "node" | "span" | "thread">;
}
interface GridEdge {
  id: string;
  source: string;
  target: string;
  data: { kind: string | undefined };
}

export interface TrunkGrid {
  positions: Record<string, { x: number; y: number }>;
  /** Orthogonal SVG paths for parent→child edges, keyed by edge id. Other edges keep default routing. */
  routes: Record<string, string>;
}

/**
 * Deterministic trunk-and-rail layout for high-fanout trees. Each parent drops a
 * spine on its left; children follow in start order, leaves wrapped into a grid
 * (4 columns, 5 above 120 children) and children with their own children as
 * indented blocks. Edges run down the spine, along the gap above each row, and
 * into the child, so they never cross a card.
 */
export function trunkGridLayout(nodes: readonly GridNode[], edges: readonly GridEdge[]): TrunkGrid {
  const index = new Map(nodes.map((node, i) => [node.id, i]));
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const isThread = (id: string) => {
    const kind = byId.get(id)?.data.node.kind;
    return kind === "orchestrator" || kind === "delegate";
  };

  // One parent per node: a delegating edge first, else any edge from a thread node, else the node's own thread.
  const parent = new Map<string, string>();
  for (const pass of [(e: GridEdge) => e.data.kind === "delegates", (e: GridEdge) => isThread(e.source)]) {
    for (const edge of edges) {
      if (edge.source === edge.target || parent.has(edge.target) || !byId.has(edge.source) || !byId.has(edge.target) || !pass(edge)) continue;
      parent.set(edge.target, edge.source);
    }
  }
  const nodeOfThread = new Map<string, string>();
  for (const node of nodes) {
    const n = node.data.node;
    if ((n.kind === "orchestrator" || n.kind === "delegate") && !nodeOfThread.has(n.threadId)) nodeOfThread.set(n.threadId, node.id);
  }
  for (const node of nodes) {
    if (parent.has(node.id) || isThread(node.id)) continue;
    const n = node.data.node;
    const thread = "threadId" in n ? n.threadId : "fromThreadId" in n ? n.fromThreadId : undefined;
    const owner = thread ? nodeOfThread.get(thread) : undefined;
    if (owner && owner !== node.id) parent.set(node.id, owner);
  }

  const start = (id: string) => {
    const data = byId.get(id)!.data;
    return data.thread?.startedAtMs ?? data.span?.startedAtMs ?? Number.POSITIVE_INFINITY;
  };
  const children = new Map<string, string[]>();
  for (const node of nodes) {
    const p = parent.get(node.id);
    if (p) children.set(p, [...(children.get(p) ?? []), node.id]);
  }
  for (const list of children.values()) list.sort((a, b) => start(a) - start(b) || index.get(a)! - index.get(b)!);

  const positions: TrunkGrid["positions"] = {};
  const placed = new Set<string>();
  const anchor = new Map<string, "top" | "left">();

  /** Place `id` at (x, y) with its descendants; returns the block's bottom edge. */
  function place(id: string, x: number, y: number): number {
    positions[id] = { x, y };
    placed.add(id);
    const kids = (children.get(id) ?? []).filter((kid) => !placed.has(kid));
    const columns = kids.length > 120 ? 5 : 4;
    const gx = x + indent;
    let bottom = y + nodeHeight;
    let run: string[] = [];
    const flush = () => {
      run.forEach((kid, i) => {
        positions[kid] = { x: gx + (i % columns) * (nodeWidth + colGap), y: bottom + rowGap + Math.floor(i / columns) * (nodeHeight + rowGap) };
        placed.add(kid);
        anchor.set(kid, "top");
      });
      if (run.length) bottom += Math.ceil(run.length / columns) * (nodeHeight + rowGap);
      run = [];
    };
    for (const kid of kids) {
      if (placed.has(kid)) continue;
      if (!(children.get(kid) ?? []).some((grandchild) => !placed.has(grandchild))) {
        run.push(kid);
        continue;
      }
      flush();
      anchor.set(kid, "left");
      bottom = place(kid, gx, bottom + rowGap);
    }
    flush();
    return bottom;
  }

  const roots = nodes
    .filter((node) => !parent.has(node.id))
    .map((node) => node.id)
    .sort((a, b) => Number(byId.get(b)!.data.node.kind === "orchestrator") - Number(byId.get(a)!.data.node.kind === "orchestrator") || index.get(a)! - index.get(b)!);
  let bottom = -rowGap;
  for (const root of roots) bottom = place(root, 0, bottom + rowGap);
  // Nodes caught in a parent cycle: lay them out as a final block.
  for (const node of nodes) if (!placed.has(node.id)) bottom = place(node.id, 0, bottom + rowGap);

  const routes: TrunkGrid["routes"] = {};
  for (const edge of edges) {
    const from = positions[edge.source];
    const to = positions[edge.target];
    const side = anchor.get(edge.target);
    if (!from || !to || !side || parent.get(edge.target) !== edge.source) continue;
    const spine = from.x + spineOffset;
    const top = from.y + nodeHeight;
    routes[edge.id] =
      side === "top"
        ? `M ${spine} ${top} V ${to.y - rowGap / 2} H ${to.x + nodeWidth / 2} V ${to.y}`
        : `M ${spine} ${top} V ${to.y + nodeHeight / 2} H ${to.x}`;
  }
  return { positions, routes };
}
