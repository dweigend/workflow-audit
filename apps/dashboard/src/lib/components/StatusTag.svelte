<script lang="ts">
  import type { Status } from "#lib/graph/node-meta.ts";
  import Icon from "./Icon.svelte";

  let { status, text, iconOnly = false }: { status: Status; text: string; iconOnly?: boolean } = $props();
</script>

<span
  class="num inline-flex shrink-0 items-center gap-1 text-[11px] leading-4"
  class:text-ok={status === "ok"}
  class:text-warn={status === "warn"}
  class:text-crit={status === "crit"}
  class:text-text-2={status === "neutral"}
  title={text}
>
  <Icon name={status} size={13} label={iconOnly ? text : undefined} />{#if !iconOnly}{text}{/if}
</span>
