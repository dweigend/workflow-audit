<script lang="ts">
  import type { Snippet } from "svelte";
  import InfoTip from "./InfoTip.svelte";

  interface Props { title: string; meta?: Snippet; children: Snippet; class?: string; info?: string[] }
  let { title, meta, children, class: className = "", info }: Props = $props();
</script>

<section class={`flex min-w-0 flex-col border border-line bg-surface-1 ${className}`}>
  <header class="flex min-h-9 flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b border-line px-3 py-1.5">
    <h2 class="relative flex items-center gap-1 text-[12.5px] font-semibold text-text-1">{title}{#if info?.length}<InfoTip lines={info} />{/if}</h2>
    {#if meta}<div class="flex flex-wrap items-center gap-1.5 text-[11px] text-text-3">{@render meta()}</div>{/if}
  </header>
  <div class="flex min-h-0 flex-1 flex-col px-2 pt-1 pb-2">{@render children()}</div>
</section>
