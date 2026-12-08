<script lang="ts">
  import { formatPercent, formatTokens } from "#lib/metrics.ts";
  import type { ThreadRow } from "#lib/types.ts";
  import Icon from "./Icon.svelte";
  import SeriesMark from "./SeriesMark.svelte";

  let { threads, slotOf }: { threads: ThreadRow[]; slotOf: (harness: string) => number } = $props();

  type Key = "outlierScore" | "totalTokens" | "wasteRatio" | "findingCount" | "loopCount";
  const columns: { key: Key; label: string; format: (row: ThreadRow) => string }[] = [
    { key: "totalTokens", label: "Tokens", format: (r) => formatTokens(r.totalTokens) },
    { key: "wasteRatio", label: "Waste", format: (r) => formatPercent(r.wasteRatio) },
    { key: "loopCount", label: "Loops", format: (r) => String(r.loopCount) },
    { key: "findingCount", label: "Findings", format: (r) => String(r.findingCount) },
  ];
  const pageSize = 50;

  let query = $state("");
  let sortKey = $state<Key>("outlierScore");
  let descending = $state(true);
  let limit = $state(pageSize);

  const matching = $derived.by(() => {
    const needle = query.trim().toLowerCase();
    return threads
      .filter((t) => !needle || `${t.title} ${t.threadId}`.toLowerCase().includes(needle))
      .toSorted((a, b) => (descending ? b[sortKey] - a[sortKey] : a[sortKey] - b[sortKey]));
  });
  const visible = $derived(matching.slice(0, limit));
  const maxScore = $derived(Math.max(1e-9, ...threads.map((t) => t.outlierScore)));

  function sortBy(key: Key) {
    if (sortKey === key) descending = !descending;
    else [sortKey, descending] = [key, true];
  }
</script>

{#snippet header(key: Key, label: string, align: "left" | "right")}
  <th scope="col" class="px-3 py-2 font-normal" class:text-right={align === "right"} aria-sort={sortKey === key ? (descending ? "descending" : "ascending") : "none"}>
    <button class="inline-flex items-center gap-0.5 hover:text-text-1" class:text-text-1={sortKey === key} onclick={() => sortBy(key)}>
      {label}{#if sortKey === key}<Icon name={descending ? "chevronDown" : "chevronUp"} size={12} />{/if}
    </button>
  </th>
{/snippet}

<section class="flex min-h-0 w-full flex-col overflow-hidden rounded-lg border border-line bg-surface-1" aria-labelledby="outliers-title">
  <header class="flex items-center gap-3 border-b border-line px-3 py-2">
    <h2 id="outliers-title" class="text-[13px] font-semibold">Outliers</h2>
    <span class="num text-[11px] text-text-3">{matching.length}</span>
    <label class="ml-auto flex h-7 w-full max-w-64 items-center gap-1.5 rounded-md border border-line bg-surface-0 px-2 text-text-3 focus-within:border-line-strong">
      <Icon name="search" size={14} />
      <span class="sr-only">Filter threads by title or id</span>
      <input bind:value={query} oninput={() => (limit = pageSize)} class="w-full bg-transparent text-[12.5px] text-text-1 outline-none placeholder:text-text-3" placeholder="Filter threads" />
    </label>
  </header>
  <div class="min-h-0 flex-1 overflow-auto">
    <table class="w-full min-w-[640px] text-left text-[12.5px]">
      <thead class="sticky top-0 z-10 bg-surface-1 text-[11.5px] text-text-3 shadow-[0_1px_0_var(--line)]">
        <tr>
          {@render header("outlierScore", "Score", "left")}
          <th scope="col" class="px-3 py-2 font-normal">Thread</th>
          {#each columns as column (column.key)}{@render header(column.key, column.label, "right")}{/each}
        </tr>
      </thead>
      <tbody>
        {#each visible as row (row.threadId)}
          <tr class="group border-t border-line/60 hover:bg-surface-2">
            <td class="w-32 px-3 py-1.5">
              <span class="flex items-center gap-2">
                <span class="num w-11 text-right text-text-1">{row.outlierScore.toFixed(2)}</span>
                <span class="h-1 w-12 overflow-hidden rounded-full bg-surface-2" aria-hidden="true">
                  <span class="block h-full rounded-full bg-text-2" style:width={`${Math.max(4, (row.outlierScore / maxScore) * 100)}%`}></span>
                </span>
              </span>
            </td>
            <td class="max-w-0 px-3 py-1.5">
              <span class="flex min-w-0 items-center gap-2">
                <span title={row.harness}><SeriesMark slot={slotOf(row.harness)} /><span class="sr-only">{row.harness}</span></span>
                {#if row.graphKind}
                  <a class="min-w-0 truncate font-medium hover:text-select hover:underline" href={`/threads/${encodeURIComponent(row.threadId)}`} title={`${row.title} · ${row.harness} · ${row.threadId}`}>{row.title}</a>
                  {#if row.graphKind === "orchestration_tree"}<Icon name="network" size={13} class="text-text-3" label="orchestration tree" />{/if}
                {:else}
                  <span class="min-w-0 truncate text-text-2" title={`${row.title} · ${row.harness} · no graph`}>{row.title}</span>
                {/if}
              </span>
            </td>
            {#each columns as column (column.key)}
              <td class="num w-20 px-3 py-1.5 text-right" class:text-text-3={row[column.key] === 0}>{column.format(row)}</td>
            {/each}
          </tr>
        {:else}
          <tr><td colspan={columns.length + 2} class="px-3 py-6 text-center text-text-3">No matching threads</td></tr>
        {/each}
      </tbody>
    </table>
    {#if matching.length > limit}
      <button class="num w-full border-t border-line py-2 text-[11.5px] text-text-2 hover:bg-surface-2 hover:text-text-1" onclick={() => (limit += pageSize * 4)}>
        +{Math.min(pageSize * 4, matching.length - limit)} more
      </button>
    {/if}
  </div>
</section>
