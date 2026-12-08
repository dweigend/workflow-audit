<script lang="ts">
  import { cacheHitBars, harnessLines, startupBars, tokensPerCommitLine } from "#lib/charts.ts";
  import Chart from "#lib/components/Chart.svelte";
  import ChartCard from "#lib/components/ChartCard.svelte";
  import OutlierTable from "#lib/components/OutlierTable.svelte";
  import SourceBadge from "#lib/components/SourceBadge.svelte";
  import { formatPercent, formatTokens, healthTotals, lastDays, ratio } from "#lib/metrics.ts";
  import type { PageProps } from "./$types";

  let { data }: PageProps = $props();
  const overview = $derived(data.overview);

  const windows = [7, 14, 28] as const;
  const symbols = ["●", "■", "▲"];
  let windowDays = $state<number>(14);
  let hidden = $state<string[]>([]);

  const slotOf = (harness: string) => overview.harnesses.indexOf(harness);
  const active = $derived(overview.harnesses.filter((h) => !hidden.includes(h)).map((name) => ({ name, slot: slotOf(name) })));
  const days = $derived(lastDays(overview.daily, windowDays));
  const daily = $derived(overview.daily.filter((r) => days.includes(r.day) && !hidden.includes(r.harness)));
  const startup = $derived(overview.startup.filter((s) => !hidden.includes(s.harness)));
  const threads = $derived(overview.threads.filter((t) => !hidden.includes(t.harness)));
  const totals = $derived(healthTotals(daily, overview.commits));
  const overBudget = $derived(
    startup.filter((s) => s.budgetTokens !== null && s.instructionTokens + s.skillTokens + s.mcpSchemaTokens > s.budgetTokens),
  );

  function toggle(harness: string) {
    hidden = hidden.includes(harness) ? hidden.filter((h) => h !== harness) : [...hidden, harness];
  }

  const dailyRows = (pick: (r: (typeof daily)[number]) => string) => daily.map((r) => [r.day, r.harness, pick(r)]);
</script>

<svelte:head><title>Overview · Workflow Audit</title></svelte:head>

<div class="flex flex-col gap-4">
  <header class="flex flex-wrap items-end justify-between gap-3 border-b border-line-strong pb-3">
    <div>
      <div class="eyebrow">macro health</div>
      <h1 class="text-[22px] font-semibold">Token and startup budget overview</h1>
    </div>
    <SourceBadge source={overview.source} />
  </header>

  {#if overview.syntheticSeries}
    <p class="border-l-2 border-warn bg-warn-soft px-3 py-1.5 text-[12.5px]">
      <span class="num">▲ synthetic</span> Daily series and startup audits below are generated demo values. Outlier threads come from the public contract fixtures.
    </p>
  {/if}

  <div class="flex flex-wrap items-center gap-x-6 gap-y-2" role="group" aria-label="Filters">
    <div class="flex flex-wrap items-center gap-1.5">
      <span class="eyebrow mr-1">harness</span>
      {#each overview.harnesses as harness, slot (harness)}
        <button class="btn" aria-pressed={!hidden.includes(harness)} onclick={() => toggle(harness)}>
          <span aria-hidden="true" style:color={hidden.includes(harness) ? undefined : `var(--series-${slot + 1})`}>{symbols[slot] ?? "◆"}</span>
          {harness}
        </button>
      {/each}
    </div>
    <div class="flex items-center gap-1.5">
      <span class="eyebrow mr-1">window</span>
      {#each windows as w (w)}
        <button class="btn" aria-pressed={windowDays === w} onclick={() => (windowDays = w)}>{w}d</button>
      {/each}
    </div>
  </div>

  <dl class="grid grid-cols-2 gap-px border border-line bg-line md:grid-cols-5">
    {#each [
      { label: "tokens", value: formatTokens(totals.totalTokens), note: `${days.length} days` },
      { label: "waste", value: formatPercent(totals.wasteRatio), note: "est. repeated work" },
      { label: "cache hit", value: formatPercent(totals.cacheHitRatio), note: "cache read / input" },
      { label: "tokens / commit", value: totals.tokensPerCommit === null ? "—" : formatTokens(totals.tokensPerCommit), note: "integrated on mainline" },
      { label: "over startup budget", value: `${overBudget.length}/${startup.length}`, note: overBudget.map((s) => s.harness).join(", ") || "all within budget" },
    ] as tile (tile.label)}
      <div class="bg-surface-1 px-3 py-2">
        <dt class="eyebrow">{tile.label}</dt>
        <dd class="num text-[22px] leading-tight font-semibold">{tile.value}</dd>
        <dd class="truncate text-[11px] text-text-3">{tile.note}</dd>
      </div>
    {/each}
  </dl>

  <div class="grid gap-3 lg:grid-cols-2">
    <ChartCard title="Token burn by harness" unit="tokens / day" columns={["day", "harness", "tokens"]} rows={dailyRows((r) => String(r.totalTokens))}>
      <Chart label="Daily tokens per harness" build={(t) => harnessLines(t, days, active, daily, (r) => r.totalTokens, formatTokens)} />
    </ChartCard>
    <ChartCard title="Waste share by harness" unit="% of tokens" columns={["day", "harness", "waste"]} rows={dailyRows((r) => formatPercent(ratio(r.wasteTokens, r.totalTokens)))}>
      <Chart label="Daily waste percentage per harness" build={(t) => harnessLines(t, days, active, daily, (r) => ratio(r.wasteTokens, r.totalTokens), (v) => `${Math.round(v * 100)}%`)} />
    </ChartCard>
    <ChartCard title="Cache hit rate by harness" unit={`${windowDays}d window`}>
      <Chart label="Cache hit rate per harness" height={Math.max(120, active.length * 40 + 24)} build={(t) => cacheHitBars(t, active, daily)} />
    </ChartCard>
    <ChartCard title="Startup context & MCP overhead vs budget" unit="est. tokens" columns={["harness", "instructions", "skills", "mcp schemas", "mcp tools", "budget"]} rows={startup.map((s) => [s.harness, s.instructionTokens, s.skillTokens, s.mcpSchemaTokens, s.mcpToolCount, s.budgetTokens ?? "none"])}>
      <Chart label="Startup context per harness, stacked by source, with budget markers" height={Math.max(150, startup.length * 44 + 48)} build={(t) => startupBars(t, startup)} />
    </ChartCard>
    <ChartCard title="Tokens per integrated commit" unit="tokens / commit · selected harnesses" wide columns={["day", "integrated commits"]} rows={overview.commits.filter((c) => days.includes(c.day)).map((c) => [c.day, c.integratedCommits])}>
      <Chart label="Tokens per integrated commit per day" height={180} build={(t) => tokensPerCommitLine(t, days, daily, overview.commits)} />
    </ChartCard>
  </div>

  <OutlierTable {threads} {slotOf} />
</div>
