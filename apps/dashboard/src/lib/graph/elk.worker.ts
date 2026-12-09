/// <reference lib="webworker" />
import ELK from "elkjs/lib/elk.bundled.js";
import type { LayoutRequest, LayoutResponse } from "./layout";

const elk = new ELK();

function position({ x, y }: { x?: number; y?: number }) {
  return { x: x ?? 0, y: y ?? 0 };
}

self.onmessage = async (event: MessageEvent<LayoutRequest>) => {
  const { requestId, nodes, edges, direction } = event.data;
  try {
    const result = await elk.layout({
      id: "root",
      layoutOptions: {
        "elk.algorithm": "layered",
        "elk.direction": direction,
        "elk.layered.spacing.nodeNodeBetweenLayers": "36",
        "elk.spacing.nodeNode": "20",
        "elk.layered.spacing.edgeNodeBetweenLayers": "14",
        "elk.edgeRouting": "ORTHOGONAL",
        "elk.layered.nodePlacement.strategy": "BRANDES_KOEPF",
      },
      children: nodes.map((node) => ({ id: node.id, width: node.width, height: node.height })),
      edges: edges.map((edge) => ({ id: edge.id, sources: [edge.source], targets: [edge.target] })),
    });
    const positions: LayoutResponse["positions"] = {};
    for (const child of result.children ?? []) positions[child.id] = position(child);
    self.postMessage({ requestId, positions } satisfies LayoutResponse);
  } catch (error) {
    self.postMessage({
      requestId,
      positions: {},
      error: error instanceof Error ? error.message : "layout failed",
    } satisfies LayoutResponse);
  }
};
