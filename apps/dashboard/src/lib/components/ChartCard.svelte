<script lang="ts">
  import type { Snippet } from "svelte";

  interface Props {
    title: string;
    unit: string;
    children: Snippet;
    columns?: string[];
    rows?: (string | number)[][];
    wide?: boolean;
  }
  let { title, unit, children, columns = [], rows = [], wide = false }: Props = $props();
</script>

<section class="panel flex min-w-0 flex-col p-3" class:lg:col-span-2={wide}>
  <header class="mb-2 flex items-baseline justify-between gap-2">
    <h2 class="text-[13px] font-semibold">{title}</h2>
    <span class="eyebrow">{unit}</span>
  </header>
  {@render children()}
  {#if rows.length}
    <details class="mt-2 text-[11.5px]">
      <summary class="num cursor-pointer text-text-3">data table</summary>
      <div class="max-h-56 overflow-auto">
        <table class="num w-full text-left">
          <thead><tr>{#each columns as column (column)}<th class="py-0.5 pr-3 font-normal text-text-3">{column}</th>{/each}</tr></thead>
          <tbody>
            {#each rows as row, index (index)}
              <tr class="border-t border-line">{#each row as cell, cellIndex (cellIndex)}<td class="py-0.5 pr-3">{cell}</td>{/each}</tr>
            {/each}
          </tbody>
        </table>
      </div>
    </details>
  {/if}
</section>
