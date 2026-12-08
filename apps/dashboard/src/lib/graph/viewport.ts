export interface PlacedNode {
  id: string;
  x: number;
  y: number;
  kind: string;
  focused: boolean;
}

/**
 * Nodes to fit when the whole graph would render too small: an anchor (first
 * focused node, else the orchestrator, else the top-left node) and the nearest
 * nodes inside a bounded window around it, so the view never spans distant clusters.
 */
export function anchorWindow(
  nodes: readonly PlacedNode[],
  { dx = 1200, above = 120, below = 720, cap = 20 }: { dx?: number; above?: number; below?: number; cap?: number } = {},
): string[] {
  const anchor =
    nodes.find((node) => node.focused) ??
    nodes.find((node) => node.kind === "orchestrator") ??
    nodes.toSorted((a, b) => a.y - b.y || a.x - b.x)[0];
  if (!anchor) return [];
  const near = nodes
    .filter((node) => node !== anchor && Math.abs(node.x - anchor.x) <= dx && node.y >= anchor.y - above && node.y <= anchor.y + below)
    .toSorted((a, b) => Math.abs(a.y - anchor.y) - Math.abs(b.y - anchor.y) || Math.abs(a.x - anchor.x) - Math.abs(b.x - anchor.x));
  return [anchor, ...near].slice(0, cap).map((node) => node.id);
}
