<script lang="ts">
  let { requested, executed }: { requested: string | undefined; executed: string | undefined } = $props();

  const mismatch = $derived(requested !== undefined && executed !== undefined && requested !== executed);
</script>

<span
  class="num inline-flex max-w-full items-center gap-1 border px-1 text-[10.5px] leading-4"
  class:border-warn={mismatch}
  class:bg-warn-soft={mismatch}
  class:border-line={!mismatch}
  title={`requested: ${requested ?? "unknown"} · executed: ${executed ?? "unknown"}`}
>
  <span class="text-text-3">req</span>
  <span class="truncate">{requested ?? "unknown"}</span>
  <span aria-hidden="true">{mismatch ? "≠" : "="}</span>
  <span class="sr-only">{mismatch ? "differs from" : "matches"}</span>
  <span class="text-text-3">exec</span>
  <span class="truncate">{executed ?? "unknown"}</span>
</span>
