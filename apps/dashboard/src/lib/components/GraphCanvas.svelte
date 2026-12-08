<script lang="ts">
  import type { GraphIR, NormalizedSpan } from "@workflow-audit/contracts";
  import { Background, Controls, SvelteFlow, type Edge, type Node } from "@xyflow/svelte";
  import { setContext, untrack } from "svelte";
  import { layoutGraph } from "#lib/graph/layout.ts";
  import { toFlow, type AuditEdgeData, type AuditNodeData } from "#lib/graph/to-flow.ts";
  import AuditNode from "./AuditNode.svelte";
  import ViewportSync from "./ViewportSync.svelte";

  interface Props {
    ir: GraphIR;
    spans: NormalizedSpan[];
    focus: string[];
    expanded: Set<string>;
    selectedId: string | null;
    ontoggleloop: (id: string) => void;
    onselect: (id: string | null) => void;
  }
  let { ir, spans, focus, expanded, selectedId, ontoggleloop, onselect }: Props = $props();

  setContext("toggle-loop", (id: string) => ontoggleloop(id));
  const nodeTypes = { audit: AuditNode };

  let nodes = $state.raw<Node<AuditNodeData, "audit">[]>([]);
  let edges = $state.raw<Edge<AuditEdgeData>[]>([]);
  let layoutVersion = $state(0);
  let layoutError = $state<string | null>(null);

  $effect(() => {
    const flow = toFlow(ir, spans, expanded, new Set(focus));
    let cancelled = false;
    void layoutGraph({ direction: "DOWN", nodes: flow.nodes, edges: flow.edges }).then((result) => {
      if (cancelled) return;
      layoutError = result.error ?? null;
      nodes = flow.nodes.map((node) => ({
        ...node,
        position: result.positions[node.id] ?? { x: 0, y: 0 },
        selected: node.id === untrack(() => selectedId),
      }));
      edges = flow.edges.map((edge) => ({ ...edge, type: "smoothstep", labelStyle: "font-family: var(--font-mono); font-size: 10.5px;" }));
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
    if (current.every((node) => node.selected === (node.id === id))) return;
    nodes = current.map((node) => ({ ...node, selected: node.id === id }));
  });
</script>

<div class="relative h-full w-full" aria-label="Execution graph canvas (read-only). Use the evidence list for keyboard navigation.">
  <SvelteFlow
    bind:nodes
    bind:edges
    {nodeTypes}
    nodesDraggable={false}
    nodesConnectable={false}
    elementsSelectable={true}
    edgesFocusable={false}
    minZoom={0.2}
    proOptions={{ hideAttribution: true }}
    onnodeclick={({ node }) => onselect(node.id)}
    onpaneclick={() => onselect(null)}
  >
    <Background gap={24} />
    <Controls showLock={false} />
    <ViewportSync {selectedId} {layoutVersion} />
  </SvelteFlow>
  {#if layoutVersion === 0}
    <p class="num absolute inset-0 grid place-items-center text-[12px] text-text-3">laying out graph…</p>
  {/if}
  {#if layoutError}
    <p class="num absolute bottom-2 left-2 bg-crit-soft px-2 text-[11px] text-crit">layout error: {layoutError}</p>
  {/if}
</div>
