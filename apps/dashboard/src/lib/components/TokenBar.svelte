<script lang="ts">
  import { formatTokens, type TokenSplit } from "#lib/metrics.ts";

  /** Cache / Fresh / Output split. Compact draws only the bar; the cache part is hatched so it never relies on color alone. */
  let { tokens, compact = false }: { tokens: TokenSplit; compact?: boolean } = $props();

  const parts = $derived([
    { key: "Cache", value: tokens.cache, color: "var(--token-cache)", pattern: true },
    { key: "Fresh", value: tokens.fresh, color: "var(--token-fresh)", pattern: false },
    { key: "Output", value: tokens.output, color: "var(--token-output)", pattern: false },
  ]);
  const total = $derived(tokens.cache + tokens.fresh + tokens.output);
  const summary = $derived(parts.map((p) => `${p.key} ${p.value} tokens`).join(", "));
</script>

<div class="w-full" role="img" aria-label={`Token usage: ${summary}`}>
  <div class="flex w-full gap-px overflow-hidden" class:h-[3px]={compact} class:h-1.5={!compact} class:rounded-full={!compact} aria-hidden="true">
    {#each parts as part (part.key)}
      {#if part.value > 0}
        <span
          class="h-full"
          style:flex-grow={part.value / total}
          style:background={part.pattern
            ? `repeating-linear-gradient(45deg, ${part.color} 0 3px, color-mix(in srgb, ${part.color} 55%, transparent) 3px 5px)`
            : part.color}
        ></span>
      {/if}
    {/each}
  </div>
  {#if !compact}
    <div class="num mt-1.5 flex gap-3 text-[11px] text-text-3" aria-hidden="true">
      {#each parts as part (part.key)}
        <span class="flex items-center gap-1 whitespace-nowrap">
          <span class="inline-block size-2 rounded-sm" style:background={part.color}></span>
          {part.key}
          <span class="text-text-1">{formatTokens(part.value)}</span>
        </span>
      {/each}
    </div>
  {/if}
</div>
