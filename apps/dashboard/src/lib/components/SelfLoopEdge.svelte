<script lang="ts">
  import { BaseEdge, type EdgeProps } from "@xyflow/svelte";
  import { nodeWidth } from "#lib/graph/to-flow.ts";

  /** An edge from a node back to itself, drawn as a loop on the node's right side. */
  let { id, sourceX, sourceY, targetX, targetY, label, labelStyle, style, markerEnd }: EdgeProps = $props();

  const reach = $derived(nodeWidth / 2 + 28);
  const path = $derived(
    `M ${sourceX} ${sourceY} C ${sourceX + reach} ${sourceY + 36}, ${targetX + reach} ${targetY - 36}, ${targetX} ${targetY}`,
  );
</script>

<BaseEdge {id} {path} {label} {labelStyle} {style} {markerEnd} labelX={sourceX + reach - 4} labelY={(sourceY + targetY) / 2} />
