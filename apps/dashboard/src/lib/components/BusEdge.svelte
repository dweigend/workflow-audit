<script lang="ts">
  import { BaseEdge, type EdgeProps } from "@xyflow/svelte";

  /** A precomputed orthogonal trunk-and-rail path from the grid layout. */
  let { id, data, style, markerEnd }: EdgeProps = $props();
  const path = $derived(String(data?.route ?? ""));
</script>

<BaseEdge {id} {path} {style} {markerEnd} />
