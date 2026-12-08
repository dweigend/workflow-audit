<script lang="ts">
  import { seriesShape } from "#lib/charts.ts";

  /** Harness color plus marker shape, matching the chart series for that slot. */
  let { slot }: { slot: number } = $props();
  const shape = $derived(seriesShape(slot));
</script>

<svg width="10" height="10" viewBox="0 0 10 10" class="mark shrink-0" aria-hidden="true" style:color={`var(--series-${(slot % 6) + 1})`}>
  {#if shape === "rect"}<rect x="1" y="1" width="8" height="8" fill="currentColor" />
  {:else if shape === "triangle"}<path d="M5 1 9.2 9H.8Z" fill="currentColor" />
  {:else if shape === "diamond"}<path d="M5 .6 9.4 5 5 9.4.6 5Z" fill="currentColor" />
  {:else}<path d="M3.5 .5h3v3h3v3h-3v3h-3v-3h-3v-3h3Z" fill="currentColor" />{/if}
</svg>
