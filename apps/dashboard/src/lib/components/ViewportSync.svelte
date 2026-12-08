<script lang="ts">
  import { useSvelteFlow } from "@xyflow/svelte";
  import { untrack } from "svelte";
  import { anchorWindow } from "#lib/graph/viewport.ts";
  import type { AuditNodeData } from "#lib/graph/to-flow.ts";

  let { selectedId, layoutVersion }: { selectedId: string | null; layoutVersion: number } = $props();
  const flow = useSvelteFlow();
  const readableZoom = 0.6;

  /** Fit the whole graph; when that would shrink nodes below a readable size, fit the cluster around the anchor node instead. */
  async function fitReadable() {
    await flow.fitView({ padding: 0.08, maxZoom: 1.25, duration: 0 });
    if (flow.getViewport().zoom >= readableZoom) return;
    const ids = anchorWindow(
      flow.getNodes().map((node) => {
        const data = node.data as AuditNodeData;
        return { id: node.id, x: node.position.x, y: node.position.y, kind: data.node.kind, focused: data.focused };
      }),
    );
    if (!ids.length) return;
    await flow.fitView({ nodes: ids.map((id) => ({ id })), padding: 0.1, minZoom: readableZoom, maxZoom: 1, duration: 0 });
  }

  // Fit the whole graph after each layout pass. Viewport reads stay untracked.
  $effect(() => {
    if (layoutVersion > 0) untrack(() => void fitReadable());
  });

  // Bring a node picked from the evidence list into view.
  $effect(() => {
    const id = selectedId;
    if (!id || layoutVersion === 0) return;
    untrack(() => void flow.fitView({ nodes: [{ id }], padding: 1.2, maxZoom: 1.1, duration: 200 }));
  });
</script>
