<script lang="ts">
  import type { Snippet } from "svelte";
  import type { DataSourceInfo } from "#lib/types.ts";
  import Icon from "./Icon.svelte";
  import SourceIndicator from "./SourceIndicator.svelte";

  /** The single-line header: brand (or back link), page controls, data source. */
  let { source, synthetic = false, back = false, children }: { source: DataSourceInfo; synthetic?: boolean; back?: boolean; children?: Snippet } =
    $props();
</script>

<header class="sticky top-0 z-30 flex h-11 shrink-0 items-center gap-3 border-b border-line bg-surface-0/90 px-3 backdrop-blur-sm lg:px-4">
  <a href="/" class="flex shrink-0 items-center gap-2 text-text-1" aria-label={back ? "Back to overview" : "Overview"} title="Overview">
    {#if back}<Icon name="arrowLeft" size={16} class="text-text-2" />{/if}
    <span class="grid size-6 place-items-center rounded-md bg-select text-surface-0"><Icon name="activity" size={14} /></span>
    {#if !back}<span class="hidden text-[13px] font-semibold tracking-tight sm:inline">workflow-audit</span>{/if}
  </a>
  <div class="flex min-w-0 flex-1 items-center gap-2">{@render children?.()}</div>
  <SourceIndicator {source} {synthetic} />
</header>
