<script lang="ts">
  import Icon from "../Icon.svelte";

  /** Statistical footnotes stay one hover or focus away instead of sitting under the chart. */
  let { lines, label = "Lesehilfe" }: { lines: string[]; label?: string } = $props();
  const id = $props.id();
</script>

<span class="info inline-flex">
  <button type="button" class="grid size-5 place-items-center text-text-3 hover:text-text-1" aria-label={label} aria-describedby={id}>
    <Icon name="question" size={13} />
  </button>
  <span {id} role="tooltip" class="tip num absolute top-full left-0 z-40 mt-1 w-max max-w-[min(340px,85vw)] border border-line-strong bg-surface-2 px-2.5 py-1.5 text-[11px] leading-relaxed text-text-2">
    {#each lines as line, i (i)}<span class="block">{line}</span>{/each}
  </span>
</span>

<style>
  /* Anchored to the panel title; hidden tips take no layout space. */
  .tip {
    display: none;
  }
  .info:hover .tip,
  .info:focus-within .tip {
    display: block;
  }
</style>
