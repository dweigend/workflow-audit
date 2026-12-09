<script lang="ts">
  import TokenBar from "#lib/components/TokenBar.svelte";
  import TopBar from "#lib/components/TopBar.svelte";
  import type { PageProps } from "./$types";

  let { data }: PageProps = $props();
</script>

<svelte:head><title>Thread &amp; Evidence Graph · Workflow Audit</title></svelte:head>
<TopBar source={data.source} />

<main id="main" class="mx-auto flex w-full max-w-[1080px] flex-1 flex-col gap-3 p-3 lg:p-4">
  <h1 class="text-xl font-semibold">Thread &amp; Evidence Graph</h1>
  <form method="get" class="flex flex-wrap items-end gap-2" aria-label="Filter threads">
    <label class="flex min-w-48 flex-1 flex-col gap-1 text-text-2">
      Search by title or ID
      <input type="search" name="q" value={data.query} class="min-w-0 border border-line-strong bg-surface-1 px-2 py-1 text-text-1" />
    </label>
    <label class="flex flex-col gap-1 text-text-2">
      Harness
      <select name="harness" value={data.harness} class="border border-line-strong bg-surface-1 px-2 py-1 text-text-1">
        <option value="">All harnesses</option>
        {#each data.options as harness (harness)}<option value={harness}>{harness}</option>{/each}
      </select>
    </label>
    <button class="border border-line-strong bg-surface-2 px-3 py-1 hover:text-select">Filter</button>
  </form>
  <p class="num text-text-2">{data.count} threads</p>
  <ul class="divide-y divide-line border border-line bg-surface-1">
    {#each data.rows as row (row.threadId)}
      <li class="grid gap-2 px-3 py-2 sm:grid-cols-[minmax(0,1fr)_12rem_9rem] sm:items-center">
        <div class="min-w-0">
          {#if row.hasGraph}
            <a class="block truncate font-medium hover:text-select hover:underline" href={row.href} title={row.title}>{row.title}</a>
          {:else}
            <span class="block truncate text-text-2" title={row.title}>{row.title}</span>
          {/if}
          <span class="text-xs text-text-2">{row.harness}</span>
        </div>
        <span class="num text-text-2">{#if row.hasGraph}Graph ready{:else}No graph{/if} · {row.findingCount} findings</span>
        <div class="num flex flex-col gap-1 text-text-2">
          <span title="{row.total} tokens">{row.formattedTotal} tokens</span>
          <TokenBar tokens={row.tokens} compact />
        </div>
      </li>
    {:else}
      <li class="px-3 py-6 text-center text-text-2">No matching threads</li>
    {/each}
  </ul>
  {#if data.previous || data.next}
    <nav class="flex gap-4 text-select" aria-label="Thread pages">
      {#if data.previous}<a href={data.previous} class="hover:underline">Previous</a>{/if}
      {#if data.next}<a href={data.next} class="hover:underline">Next</a>{/if}
    </nav>
  {/if}
</main>
