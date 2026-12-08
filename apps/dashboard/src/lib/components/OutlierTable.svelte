<script lang="ts">
  import { formatPercent, formatTokens } from "#lib/metrics.ts";
  import type { ThreadRow } from "#lib/types.ts";

  let { threads, slotOf }: { threads: ThreadRow[]; slotOf: (harness: string) => number } = $props();

  type Key = "outlierScore" | "totalTokens" | "wasteRatio" | "findingCount" | "loopCount" | "startedAtMs";
  const columns: { key: Key; label: string; format: (row: ThreadRow) => string }[] = [
    { key: "outlierScore", label: "score", format: (r) => r.outlierScore.toFixed(2) },
    { key: "totalTokens", label: "tokens", format: (r) => formatTokens(r.totalTokens) },
    { key: "wasteRatio", label: "waste", format: (r) => formatPercent(r.wasteRatio) },
    { key: "loopCount", label: "loops", format: (r) => String(r.loopCount) },
    { key: "findingCount", label: "findings", format: (r) => String(r.findingCount) },
  ];
  const symbols = ["●", "■", "▲"];

  let query = $state("");
  let minScore = $state(0);
  let sortKey = $state<Key>("outlierScore");
  let descending = $state(true);

  const visible = $derived(
    threads
      .filter((t) => t.outlierScore >= minScore)
      .filter((t) => `${t.title} ${t.threadId}`.toLowerCase().includes(query.trim().toLowerCase()))
      .toSorted((a, b) => (descending ? b[sortKey] - a[sortKey] : a[sortKey] - b[sortKey])),
  );

  function sortBy(key: Key) {
    if (sortKey === key) descending = !descending;
    else [sortKey, descending] = [key, true];
  }
</script>

<section class="panel" aria-labelledby="outliers-title">
  <header class="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-2">
    <h2 id="outliers-title" class="text-[13px] font-semibold">Outlier threads <span class="num text-text-3">({visible.length}/{threads.length})</span></h2>
    <div class="flex flex-wrap items-center gap-2 text-[12px]">
      <label class="flex items-center gap-1">
        <span class="text-text-3">search</span>
        <input bind:value={query} class="num w-36 border border-line bg-surface-1 px-1.5 py-0.5" placeholder="title or id" />
      </label>
      <label class="flex items-center gap-1">
        <span class="text-text-3">min score</span>
        <input type="number" min="0" step="0.5" bind:value={minScore} class="num w-16 border border-line bg-surface-1 px-1.5 py-0.5" />
      </label>
    </div>
  </header>
  <div class="overflow-x-auto">
    <table class="w-full min-w-[560px] text-left text-[12.5px]">
      <thead class="text-text-3">
        <tr>
          <th scope="col" class="px-3 py-1.5 font-normal">thread</th>
          <th scope="col" class="px-3 py-1.5 font-normal">harness</th>
          {#each columns as column (column.key)}
            <th scope="col" class="px-3 py-1.5 text-right font-normal" aria-sort={sortKey === column.key ? (descending ? "descending" : "ascending") : "none"}>
              <button class="num hover:text-text-1" onclick={() => sortBy(column.key)}>
                {column.label}{sortKey === column.key ? (descending ? " ↓" : " ↑") : ""}
              </button>
            </th>
          {/each}
        </tr>
      </thead>
      <tbody>
        {#each visible as row (row.threadId)}
          <tr class="border-t border-line hover:bg-surface-2">
            <td class="max-w-[280px] px-3 py-1.5">
              {#if row.graphKind}
                <a class="block truncate font-medium underline-offset-2 hover:underline" href={`/threads/${encodeURIComponent(row.threadId)}`}>{row.title}</a>
              {:else}
                <span class="block truncate">{row.title}</span>
              {/if}
              <span class="num block truncate text-[10.5px] text-text-3">{row.threadId}{row.graphKind ? ` · ${row.graphKind.replace("_", " ")}` : " · no graph"}</span>
            </td>
            <td class="num px-3 py-1.5 text-[11.5px] whitespace-nowrap">
              <span aria-hidden="true" style:color={`var(--series-${slotOf(row.harness) + 1})`}>{symbols[slotOf(row.harness)] ?? "◆"}</span>
              {row.harness}
            </td>
            {#each columns as column (column.key)}
              <td class="num px-3 py-1.5 text-right">{column.format(row)}</td>
            {/each}
          </tr>
        {:else}
          <tr><td colspan={columns.length + 2} class="px-3 py-4 text-center text-text-3">No threads match the filters.</td></tr>
        {/each}
      </tbody>
    </table>
  </div>
</section>
