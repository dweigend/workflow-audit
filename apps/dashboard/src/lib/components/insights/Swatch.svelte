<script lang="ts">
  /** Color key placed beside the control it explains. */
  let { color, shape = "square" }: { color: string; shape?: "square" | "line" | "dashed" } = $props();
</script>

{#if shape === "square"}
  <span class="inline-block size-2 shrink-0" style:background={color} aria-hidden="true"></span>
{:else}
  <span class="inline-block w-3 shrink-0 border-t-[1.5px]" class:border-dashed={shape === "dashed"} style:border-color={color} aria-hidden="true"></span>
{/if}
