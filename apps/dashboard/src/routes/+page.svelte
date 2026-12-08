<script lang="ts">
  import { cacheHitBars, harnessLines, startupBars, tokensPerCommitLine } from "#lib/charts.ts";
  import Chart from "#lib/components/Chart.svelte";
  import ChartCard from "#lib/components/ChartCard.svelte";
  import Icon from "#lib/components/Icon.svelte";
  import OutlierTable from "#lib/components/OutlierTable.svelte";
  import SeriesMark from "#lib/components/SeriesMark.svelte";
  import TopBar from "#lib/components/TopBar.svelte";
  import { calendarDays, formatPercent, formatTokens, healthTotals, ratio } from "#lib/metrics.ts";
  import type { PageProps } from "./$types";

  let { data }: PageProps = $props();
  const overview = $derived(data.overview);

  const windows = [7, 14, 28] as const;
  let windowDays = $state<number>(14);
  let hidden = $state<string[]>([]);

  const slotOf = (harness: string) => overview.harnesses.indexOf(harness);
  const active = $derived(overview.harnesses.filter((h) => !hidden.includes(h)).map((name) => ({ name, slot: slotOf(name) })));
  const days = $derived(calendarDays(overview.endDay, windowDays));
  const daily = $derived.by(() => {
    const inWindow = new Set(days);
    return overview.daily.filter((r) => inWindow.has(r.day) && !hidden.includes(r.harness));
  });
  const startup = $derived(overview.startup.filter((s) => !hidden.includes(s.harness)));
  const threads = $derived(overview.threads.filter((t) => !hidden.includes(t.harness)));
  const totals = $derived(healthTotals(daily, overview.commits, days));
  const overBudget = $derived(startup.filter((s) => s.overBudget));
  // The bottom row shares one height so the three charts align.
  const rowHeight = $derived(Math.max(130, active.length * 30 + 16, startup.length * 32 + 44));

  function toggle(harness: string) {
    hidden = hidden.includes(harness) ? hidden.filter((h) => h !== harness) : [...hidden, harness];
  }
</script>

<svelte:head><title>Overview · Workflow Audit</title></svelte:head>

<TopBar source={overview.source} synthetic={overview.syntheticSeries}>
  <div class="flex min-w-0 flex-1 items-center gap-1 overflow-x-auto" role="group" aria-label="Filters">
    <div class="flex shrink-0 items-center rounded-md border border-line p-0.5" role="group" aria-label="Window">
      {#each windows as w (w)}
        <button class="ctl num !h-[22px] !px-2 !text-[11.5px]" aria-pressed={windowDays === w} onclick={() => (windowDays = w)}>{w}d</button>
      {/each}
    </div>
    <span class="mx-1 h-4 w-px shrink-0 bg-line" aria-hidden="true"></span>
    {#each overview.harnesses as harness, slot (harness)}
      <button class="ctl shrink-0" aria-pressed={!hidden.includes(harness)} onclick={() => toggle(harness)} title={hidden.includes(harness) ? `Show ${harness}` : `Hide ${harness}`}>
        <SeriesMark {slot} />{harness}
      </button>
    {/each}
  </div>
</TopBar>

<main id="main" class="mx-auto flex w-full max-w-[1680px] flex-1 flex-col gap-3 p-3 lg:p-4">
  <dl class="grid grid-cols-3 gap-x-4 gap-y-3 px-1 lg:grid-cols-5 lg:gap-x-6">
    {#each [
      { label: "Tokens", value: formatTokens(totals.totalTokens), alert: false, title: `${days[0]} – ${days.at(-1)} UTC` },
      { label: "Waste", value: formatPercent(totals.wasteRatio), alert: false, title: "Estimated repeated work, share of scored tokens" },
      { label: "Cache hit", value: formatPercent(totals.cacheHitRatio), alert: false, title: "Cache reads / input tokens" },
      { label: "Tokens / commit", value: totals.tokensPerCommit === null ? "—" : formatTokens(totals.tokensPerCommit), alert: false, title: "Per integrated mainline commit" },
      { label: "Over budget", value: `${overBudget.length}/${startup.length}`, alert: overBudget.length > 0, title: overBudget.map((s) => s.harness).join(", ") || "All harnesses within their startup budget" },
    ] as tile (tile.label)}
      <div class="min-w-0" title={tile.title}>
        <dt class="truncate text-[11.5px] text-text-3">{tile.label}</dt>
        <dd class="num flex items-center gap-1.5 text-[18px] leading-tight sm:text-[22px] font-semibold tracking-tight" class:text-crit={tile.alert}>
          {#if tile.alert}<Icon name="warn" size={16} />{/if}{tile.value}
        </dd>
      </div>
    {/each}
  </dl>

  <div class="grid gap-3 lg:grid-cols-12">
    <div class="relative h-[62dvh] lg:col-span-7 lg:row-span-2 lg:h-auto lg:min-h-[440px]">
      <div class="absolute inset-0 flex"><OutlierTable {threads} {slotOf} /></div>
    </div>
    <ChartCard title="Token burn" unit="tokens / day" class="lg:col-span-5">
      <Chart label="Daily tokens per harness" height={170} build={(t) => harnessLines(t, days, active, daily, (r) => r.totalTokens, formatTokens, 0)} />
    </ChartCard>
    <ChartCard title="Waste share" unit="% of scored tokens" class="lg:col-span-5">
      <Chart
        label="Daily waste share per harness"
        height={170}
        build={(t) => harnessLines(t, days, active, daily, (r) => (r.scoredTokens > 0 ? ratio(r.wasteTokens, r.scoredTokens) : null), (v) => `${Math.round(v * 100)}%`, null)}
      />
    </ChartCard>
    <ChartCard title="Cache hit rate" unit={`${windowDays}d`} class="lg:col-span-3">
      <Chart label="Cache hit rate per harness" height={rowHeight} build={(t) => cacheHitBars(t, active, daily)} />
    </ChartCard>
    <ChartCard title="Startup context vs budget" unit="est. tokens" class="lg:col-span-5">
      <Chart label="Startup context per harness, stacked by source, with budget markers" height={rowHeight} build={(t) => startupBars(t, startup)} />
    </ChartCard>
    <ChartCard title="Tokens per commit" unit="integrated, mainline" class="lg:col-span-4">
      <Chart label="Tokens per integrated commit per day" height={rowHeight} build={(t) => tokensPerCommitLine(t, days, daily, overview.commits)} />
    </ChartCard>
  </div>
</main>
