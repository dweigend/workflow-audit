<script lang="ts">
  import type { Snippet } from "svelte";

  let { title, unit, children, class: className = "" }: { title: string; unit: string; children: Snippet; class?: string } = $props();
</script>

<section class={`flex min-w-0 flex-col gap-2 rounded-lg border border-line bg-surface-1 px-3 pt-2.5 pb-2 ${className}`}>
  <h2 class="flex items-baseline justify-between gap-2 text-[12.5px] font-medium text-text-1">
    {title}<span class="num text-[11px] font-normal text-text-3">{unit}</span>
  </h2>
  {@render children()}
</section>
