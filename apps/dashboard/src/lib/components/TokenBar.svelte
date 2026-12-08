<script lang="ts">
  import { formatTokens, type TokenSplit } from "#lib/metrics.ts";

  let { tokens, compact = false }: { tokens: TokenSplit; compact?: boolean } = $props();

  const parts = $derived([
    { key: "Cache", short: "C", value: tokens.cache, color: "var(--token-cache)", pattern: true },
    { key: "Fresh", short: "F", value: tokens.fresh, color: "var(--token-fresh)", pattern: false },
    { key: "Output", short: "O", value: tokens.output, color: "var(--token-output)", pattern: false },
  ]);
  const total = $derived(tokens.cache + tokens.fresh + tokens.output);
  const summary = $derived(parts.map((p) => `${p.key} ${p.value} tokens`).join(", "));
</script>

<div class="w-full" role="img" aria-label={`Token usage: ${summary}`}>
  <div class="flex h-2 w-full gap-[2px] overflow-hidden" aria-hidden="true">
    {#each parts as part (part.key)}
      {#if part.value > 0}
        <span
          class="h-full first:rounded-l-[2px] last:rounded-r-[2px]"
          style:flex-grow={part.value / total}
          style:background={part.pattern
            ? `repeating-linear-gradient(45deg, ${part.color} 0 3px, color-mix(in srgb, ${part.color} 60%, transparent) 3px 5px)`
            : part.color}
        ></span>
      {/if}
    {/each}
  </div>
  <div class="num mt-1 flex justify-between gap-2 text-[10.5px] text-text-2" aria-hidden="true">
    {#each parts as part (part.key)}
      <span class="flex items-center gap-1 whitespace-nowrap">
        <span class="inline-block size-2" style:background={part.color}></span>
        {compact ? part.short : part.key}
        <span class="text-text-1">{formatTokens(part.value)}</span>
      </span>
    {/each}
  </div>
</div>
