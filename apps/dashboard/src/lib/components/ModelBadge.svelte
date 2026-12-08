<script lang="ts">
  import Icon from "./Icon.svelte";

  /**
   * Requested vs executed model. A missing side is shown as unknown and never
   * counted as a match or a mismatch.
   */
  let { requested, executed }: { requested: string | undefined; executed: string | undefined } = $props();

  const status = $derived(
    requested === undefined && executed === undefined
      ? "unknown"
      : requested === undefined || executed === undefined
        ? "partial"
        : requested === executed
          ? "match"
          : "mismatch",
  );
  const title = $derived(`requested ${requested ?? "unknown"} · executed ${executed ?? "unknown"}`);
</script>

<span
  class="num inline-flex max-w-full min-w-0 items-center gap-1 text-[11px] leading-4"
  class:text-text-2={status === "match"}
  class:text-text-3={status === "unknown" || status === "partial"}
  class:text-warn={status === "mismatch"}
  {title}
  data-model-state={status}
>
  {#if status === "unknown"}
    <Icon name="unknown" size={12} />model unknown
  {:else if status === "match"}
    <span class="truncate">{executed}</span>
  {:else if status === "mismatch"}
    <span class="truncate">{requested}</span><Icon name="notEqual" size={12} label="differs from" /><span class="truncate">{executed}</span>
  {:else}
    <span class="truncate text-text-2">{requested ?? executed}</span><Icon name="unknown" size={12} label={requested ? "executed model unknown" : "requested model unknown"} />
  {/if}
</span>
