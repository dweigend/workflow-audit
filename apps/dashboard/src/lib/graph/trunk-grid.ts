import type { GraphEdge, GraphNode } from "@workflow-audit/contracts";
import { nodeHeight, nodeWidth, type AuditNodeData } from "./to-flow.ts";
import { groupGraphItems, indexThreadNodes } from "./view.ts";

/** Above this many direct children, an orchestration tree switches from ELK to the trunk grid. */
export const fanoutLimit = 8;
const colGap = 24;
const rowGap = 36;
const indent = 48;
const spineOffset = 16;
const rowStep = nodeHeight + rowGap;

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

type Point = { x: number; y: number };
type Anchor = "top" | "left";

function isThread(node: GraphNode) {
  return node.kind === "orchestrator" || node.kind === "delegate";
}

function threadOwner(node: GraphNode, threads: ReadonlyMap<string, string>) {
  const thread = "threadId" in node ? node.threadId : "fromThreadId" in node ? node.fromThreadId : undefined;
  return thread && threads.get(thread);
}

function addThreadOwners(
  nodes: readonly GridNode[], byId: ReadonlyMap<string, GridNode>, parent: Map<string, string>,
) {
  const nodeOfThread = indexThreadNodes(nodes, ({ data }) => data.node, ({ id }) => id);
  for (const { id, data: { node } } of nodes) {
    if (parent.has(id) || isThread(byId.get(id)!.data.node)) continue;
    const owner = threadOwner(node, nodeOfThread);
    if (owner && owner !== id) parent.set(id, owner);
  }
}

function treeParents(nodes: readonly GridNode[], edges: readonly GridEdge[], byId: ReadonlyMap<string, GridNode>) {
  const parent = new Map<string, string>();
  const valid = edges.filter(({ source, target }) => source !== target && byId.has(source) && byId.has(target));
  const delegates = valid.filter((edge) => edge.data.kind === "delegates");
  const fromThreads = valid.filter((edge) => isThread(byId.get(edge.source)!.data.node));

  // Prefer delegates, then other edges from a thread, then the node's own thread.
  for (const { source, target } of [...delegates, ...fromThreads]) {
    if (!parent.has(target)) parent.set(target, source);
  }
  addThreadOwners(nodes, byId, parent);
  return parent;
}

function start({ data }: GridNode): number {
  return data.thread?.startedAtMs ?? data.span?.startedAtMs ?? Number.POSITIVE_INFINITY;
}

function placement(children: ReadonlyMap<string, string[]>) {
  const positions: Record<string, Point> = {};
  const anchors = new Map<string, Anchor>();
  const placed = new Set<string>();

  function pin(id: string, x: number, y: number) {
    positions[id] = { x, y };
    placed.add(id);
  }

  function placeLeaves(leaves: string[], columns: number, x: number, bottom: number) {
    leaves.forEach((id, i) => {
      pin(id, x + (i % columns) * (nodeWidth + colGap), bottom + rowGap + Math.floor(i / columns) * rowStep);
      anchors.set(id, "top");
    });
    return bottom + Math.ceil(leaves.length / columns) * rowStep;
  }

  const childrenOf = (id: string) => children.get(id) ?? [];

  /** Place a node and its descendants and return the block's bottom edge. */
  function place(id: string, x: number, y: number): number {
    pin(id, x, y);
    const kids = childrenOf(id).filter((kid) => !placed.has(kid));
    const columns = kids.length > 120 ? 5 : 4;
    const gx = x + indent;
    let bottom = y + nodeHeight;
    let leaves: string[] = [];
    for (const kid of kids) {
      if (placed.has(kid)) continue;
      if (!childrenOf(kid).some((grandchild) => !placed.has(grandchild))) {
        leaves.push(kid);
        continue;
      }
      bottom = placeLeaves(leaves, columns, gx, bottom);
      leaves = [];
      anchors.set(kid, "left");
      bottom = place(kid, gx, bottom + rowGap);
    }
    return placeLeaves(leaves, columns, gx, bottom);
  }

  return { positions, anchors, placed, place };
}

function railRoutes(edges: readonly GridEdge[], parent: ReadonlyMap<string, string>, { positions, anchors }: ReturnType<typeof placement>) {
  const routes: Record<string, string> = {};
  for (const { id, source, target } of edges) {
    const side = anchors.get(target);
    if (!side || parent.get(target) !== source) continue;
    const from = positions[source]!;
    const to = positions[target]!;
    const spine = from.x + spineOffset;
    const top = from.y + nodeHeight;
    routes[id] = side === "top"
      ? `M ${spine} ${top} V ${to.y - rowGap / 2} H ${to.x + nodeWidth / 2} V ${to.y}`
      : `M ${spine} ${top} V ${to.y + nodeHeight / 2} H ${to.x}`;
  }
  return routes;
}

function familyRows(nodes: readonly GridNode[], parent: ReadonlyMap<string, string>, byId: ReadonlyMap<string, GridNode>) {
  const index = new Map(nodes.map((node, i) => [node.id, i]));
  const siblings = groupGraphItems(nodes, (node) => parent.get(node.id));
  const children = new Map<string, string[]>();
  for (const [id, group] of siblings) {
    if (!id) continue;
    children.set(id, group.sort((a, b) => start(byId.get(a.id)!) - start(byId.get(b.id)!) || index.get(a.id)! - index.get(b.id)!).map((node) => node.id));
  }

  const isRoot = (id: string) => Number(byId.get(id)!.data.node.kind === "orchestrator");
  const roots = (siblings.get(undefined) ?? []).map((node) => node.id);
  roots.sort((a, b) => isRoot(b) - isRoot(a) || index.get(a)! - index.get(b)!);
  return { roots, children };
}

/** Lay out high-fanout trees deterministically with rails above leaf rows and spines beside parent blocks. */
export function trunkGridLayout(nodes: readonly GridNode[], edges: readonly GridEdge[]) {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const parent = treeParents(nodes, edges, byId);
  const { roots, children } = familyRows(nodes, parent, byId);
  const grid = placement(children);
  let bottom = -rowGap;
  for (const root of roots) bottom = grid.place(root, 0, bottom + rowGap);
  // Nodes caught in a parent cycle form a final block.
  for (const { id } of nodes) if (!grid.placed.has(id)) bottom = grid.place(id, 0, bottom + rowGap);
  return { positions: grid.positions, routes: railRoutes(edges, parent, grid) };
}
