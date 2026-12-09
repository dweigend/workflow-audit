<script lang="ts">
  import type { GraphIR, NormalizedSpan } from "@workflow-audit/contracts";
  import { Background, BackgroundVariant, Controls, MarkerType, MiniMap, SvelteFlow, type Edge, type Node } from "@xyflow/svelte";
  import { setContext, untrack } from "svelte";
  import { layoutGraph } from "#lib/graph/layout.ts";
  import { toFlow, type AuditEdgeData, type AuditNodeData } from "#lib/graph/to-flow.ts";
  import { trunkGridLayout } from "#lib/graph/trunk-grid.ts";
  import type { ThreadInfo, TransferSummary } from "#lib/graph/view.ts";
  import AuditNode from "./AuditNode.svelte";
  import BusEdge from "./BusEdge.svelte";
  import SelfLoopEdge from "./SelfLoopEdge.svelte";
  import ViewportSync from "./ViewportSync.svelte";

  interface Props {
    ir: GraphIR;
    spans: NormalizedSpan[];
    focus: string[];
    expanded: Set<string>;
    selectedId: string | null;
    threads: ReadonlyMap<string, ThreadInfo>;
    transfers: ReadonlyMap<string, TransferSummary>;
    /** Use the trunk-and-rail grid instead of ELK. */
    grid: boolean;
    ontoggleloop: (id: string) => void;
    onselect: (id: string | null) => void;
  }
  let { ir, spans, focus, expanded, selectedId, threads, transfers, grid, ontoggleloop, onselect }: Props = $props();

  setContext("toggle-loop", (id: string) => ontoggleloop(id));
  const nodeTypes = { audit: AuditNode };
  const edgeTypes = { self: SelfLoopEdge, bus: BusEdge };
  const marker = { type: MarkerType.ArrowClosed, width: 14, height: 14, color: "#5a606b" };

  let nodes = $state.raw<Node<AuditNodeData, "audit">[]>([]);
  let edges = $state.raw<Edge<AuditEdgeData>[]>([]);
  let layoutVersion = $state(0);
  let layoutError = $state<string | null>(null);

  const inactiveEdgeClass = $derived(grid ? "edge-dim" : "");

  /** Highlight edges touching the selection; in the grid, dim the rest so the bus stays quiet. */
  function decorate(edge: Edge<AuditEdgeData>, id: string | null): Edge<AuditEdgeData> {
    const active = id !== null && (edge.source === id || edge.target === id);
    const cls = active ? "edge-active" : inactiveEdgeClass;
    return edge.class === cls ? edge : { ...edge, class: cls, zIndex: active ? 1 : 0 };
  }

  $effect(() => {
    const flow = toFlow(ir, spans, expanded, new Set(focus), { threads, transfers });
    const useGrid = grid;
    let cancelled = false;
    const layout: Promise<{ positions: Record<string, { x: number; y: number }>; routes: Record<string, string>; error?: string }> = useGrid
      ? Promise.resolve(trunkGridLayout(flow.nodes, flow.edges))
      : layoutGraph({ direction: "DOWN", nodes: flow.nodes, edges: flow.edges }).then((result) => ({ ...result, routes: {} }));
    void layout.then((result) => {
      if (cancelled) return;
      layoutError = result.error ?? null;
      const id = untrack(() => selectedId);
      nodes = flow.nodes.map((node) => ({
        ...node,
        position: result.positions[node.id] ?? { x: 0, y: 0 },
        selected: node.id === id,
      }));
      edges = flow.edges.map((edge) => {
        const route = result.routes[edge.id];
        const placed = {
          ...edge,
          ...(route ? { label: "", data: { ...edge.data, route } } : {}),
          type: route ? "bus" : edge.source === edge.target ? "self" : "smoothstep",
          // Parallel edges between the same nodes route on separate offsets.
          pathOptions: { offset: 16 + 14 * edge.data.parallel, borderRadius: 0 },
          markerEnd: marker,
          labelStyle: "font-family: var(--font-mono); font-size: 10.5px;",
        };
        return decorate(placed, id);
      });
      layoutVersion += 1;
    });
    return () => {
      cancelled = true;
    };
  });

  // Mirror list selection onto the canvas without re-running layout.
  $effect(() => {
    const id = selectedId;
    const current = untrack(() => nodes);
    if (!current.every((node) => node.selected === (node.id === id))) nodes = current.map((node) => ({ ...node, selected: node.id === id }));
    const currentEdges = untrack(() => edges);
    const next = currentEdges.map((edge) => decorate(edge, id));
    if (next.some((edge, index) => edge !== currentEdges[index])) edges = next;
  });
</script>

<div class="relative h-full w-full" role="region" aria-label="Execution graph canvas (read-only). Use the evidence list for keyboard navigation.">
  <SvelteFlow
    bind:nodes
    bind:edges
    {nodeTypes}
    {edgeTypes}
    deleteKey={null}
    nodesDraggable={false}
    nodesConnectable={false}
    elementsSelectable={true}
    edgesFocusable={false}
    minZoom={0.05}
    proOptions={{ hideAttribution: true }}
    onnodeclick={({ node }) => onselect(node.id)}
    onpaneclick={() => onselect(null)}
  >
    <Background variant={BackgroundVariant.Lines} gap={24} />
    <Controls showLock={false} position="bottom-right" />
    {#if nodes.length > 20}
      <MiniMap
        position="top-right"
        width={168}
        height={112}
        bgColor="var(--surface-1)"
        maskColor="rgba(11, 12, 14, 0.72)"
        maskStrokeColor="var(--line-strong)"
        maskStrokeWidth={1}
        nodeColor={(node) => (node.selected ? "var(--select)" : "var(--line-strong)")}
        nodeStrokeWidth={0}
        nodeBorderRadius={0}
        pannable
        zoomable
        ariaLabel="Graph overview"
      />
    {/if}
    <ViewportSync {selectedId} {layoutVersion} />
  </SvelteFlow>
  {#if layoutVersion === 0}
    <p class="num absolute inset-0 grid place-items-center text-[12px] text-text-3">laying out…</p>
  {/if}
  {#if layoutError}
    <p class="num absolute bottom-2 left-2 border border-crit bg-crit-soft px-2 py-0.5 text-[11px] text-crit">layout failed: {layoutError}</p>
  {/if}
</div>
