<script lang="ts">
  import type { DataSourceInfo } from "#lib/types.ts";

  let { source }: { source: DataSourceInfo } = $props();
</script>

{#if source.kind === "sqlite"}
  <span class="num border border-ok px-1.5 text-[11px] text-ok" title="Read-only local store">● local store · run {source.runId}</span>
{:else}
  <span class="num border border-warn px-1.5 text-[11px] text-warn" title={`Fixture fallback: ${source.reason}`}>▲ demo fixtures · {source.reason}</span>
{/if}
