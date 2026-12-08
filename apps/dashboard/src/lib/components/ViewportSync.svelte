<script lang="ts">
  import { useSvelteFlow } from "@xyflow/svelte";
  import { untrack } from "svelte";

  let { selectedId, layoutVersion }: { selectedId: string | null; layoutVersion: number } = $props();
  const flow = useSvelteFlow();

  // Fit the whole graph after each layout pass. Viewport reads stay untracked.
  $effect(() => {
    if (layoutVersion > 0) untrack(() => void flow.fitView({ padding: 0.15, duration: 0 }));
  });

  // Bring a node picked from the evidence list into view.
  $effect(() => {
    const id = selectedId;
    if (!id || layoutVersion === 0) return;
    untrack(() => void flow.fitView({ nodes: [{ id }], padding: 1.2, maxZoom: 1.1, duration: 200 }));
  });
</script>
