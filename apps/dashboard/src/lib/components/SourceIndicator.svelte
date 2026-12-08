<script lang="ts">
  import type { DataSourceInfo } from "#lib/types.ts";
  import Icon from "./Icon.svelte";

  let { source, synthetic = false }: { source: DataSourceInfo; synthetic?: boolean } = $props();
  const text = $derived(
    source.kind === "sqlite"
      ? `Local store, read-only · audit run ${source.runId}`
      : `Demo fixtures · ${source.reason}${synthetic ? " · daily series are synthetic" : ""}`,
  );
</script>

<span class="flex shrink-0 items-center gap-1.5 text-[11.5px]" class:text-ok={source.kind === "sqlite"} class:text-warn={source.kind !== "sqlite"} title={text}>
  <Icon name={source.kind === "sqlite" ? "database" : "flask"} size={15} />
  <span class="num hidden sm:inline">{source.kind === "sqlite" ? source.runId.slice(0, 8) : "demo"}</span>
  <span class="sr-only">{text}</span>
</span>
