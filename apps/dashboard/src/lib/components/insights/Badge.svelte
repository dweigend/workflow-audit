<script lang="ts">
  /** Sample size and evidence level travel together on every comparison. */
  let { n, level = "E1", title }: { n?: number | string; level?: "E1" | "E2" | null; title?: string } = $props();
  const levelTitle = { E1: "E1 · deskriptiv-korrelativ, keine Kausalaussage", E2: "E2 · trace-belegte Episode mit Span-Evidenz" };
</script>

<span class="inline-flex items-center gap-1" title={title}>
  {#if n !== undefined}<span class="num border border-line px-1.5 py-px text-[10.5px] text-text-2">n={n}</span>{/if}
  {#if level}<span class="num border px-1.5 py-px text-[10.5px] font-semibold" class:border-select={level === "E1"} class:text-select={level === "E1"} class:border-ok={level === "E2"} class:text-ok={level === "E2"} title={levelTitle[level]}>{level}</span>{/if}
</span>
