<script lang="ts">
  import { BaseEdge, type EdgeProps } from "@xyflow/svelte";
  import { nodeWidth } from "#lib/graph/to-flow.ts";

  /** An edge from a node back to itself, drawn as a loop on the node's right side. */
  let { id, sourceX, sourceY, targetX, targetY, label, labelStyle, style, markerEnd }: EdgeProps = $props();

  const reach = $derived(nodeWidth / 2 + 28);
  const path = $derived(`M ${sourceX} ${sourceY} V ${sourceY + 14} H ${sourceX + reach} V ${targetY - 14} H ${targetX} V ${targetY}`);
</script>

<BaseEdge {id} {path} {label} {labelStyle} {style} {markerEnd} labelX={sourceX + reach} labelY={(sourceY + targetY) / 2} />
