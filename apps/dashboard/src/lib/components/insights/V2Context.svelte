<script lang="ts">
  import type { InsightsData } from "#lib/insights-types.ts";
  import {
    alpha, axisName, base, boxCiSeries, boxTooltip, categoryAxis, rateCiSeries, rateTooltip, symlog, symlogAxis, valueAxis, type Theme,
  } from "#lib/insights/chart-kit.ts";
  import { harnessName, modelName, pct, projectName, roleName, signed, threadTitle, tokens } from "#lib/insights/format.ts";
  import Badge from "./Badge.svelte";
  import EChart from "./EChart.svelte";
  import Panel from "./Panel.svelte";
  import Segmented from "./Segmented.svelte";

  interface Props { data: InsightsData["v2ContextPareto"]; harnesses: string[]; onopen: (threadIds: string[]) => void }
  let { data, harnesses, onopen }: Props = $props();

  const threshold = $derived(data.thresholdTokens);
  const series = $derived(data.sawtooth.map((s) => ({ ...s, peak: Math.max(0, ...s.points.map((p) => p.contextTotalTokens)) }))
    .sort((a, b) => b.peak - a.peak));
  let pickedThread = $state<string | null>(null);
  const selected = $derived(series.find((s) => s.threadId === pickedThread) ?? series[0] ?? null);

  const groups = $derived(data.groups.filter((g) => g.peak.n >= 3)
    .sort((a, b) => a.harness.localeCompare(b.harness) || b.peak.n - a.peak.n));
  const groupHeight = $derived(Math.max(180, groups.length * 26 + 56));
  const groupN = $derived(groups.reduce((s, g) => s + g.peak.n, 0));

  type XMode = "totalTokens" | "carryCostTokens";
  type YMode = "friction" | "output";
  let xMode = $state<XMode>("totalTokens");
  let yMode = $state<YMode>("friction");
  type ParetoPoint = InsightsData["v2ContextPareto"]["pareto"][number];
  /** Output = net LOC delivered per 100k tokens (higher is better); friction is lower-is-better. */
  const yOf = (p: ParetoPoint) => (yMode === "friction" ? p.frictionScore : p.netLocPer100k);
  const pareto = $derived.by(() => {
    const points = data.pareto.filter((p) => p[xMode] > 0 && yOf(p) != null);
    const better = (a: number, b: number) => (yMode === "friction" ? a < b : a > b);
    const sorted = [...points].sort((a, b) => a[xMode] - b[xMode] || (better(yOf(a)!, yOf(b)!) ? -1 : 1));
    const frontier: ParetoPoint[] = [];
    let best: number | null = null;
    for (const p of sorted) if (best === null || better(yOf(p)!, best)) { frontier.push(p); best = yOf(p)!; }
    return { points, frontier, excluded: data.pareto.length - points.length };
  });

  const esc = (v: unknown) => String(v ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  const slot = (harness: string) => Math.max(0, harnesses.indexOf(harness));

  function sawtoothChart(theme: Theme) {
    const max = Math.max(threshold * 1.15, ...series.map((s) => s.peak));
    const active = selected;
    const compactions = active ? active.compactionTimestampsMs.map((ts) => active.points.find((p) => p.atMs >= ts)?.call ?? active.points.at(-1)?.call ?? 0) : [];
    return {
      ...base(theme, { bottom: 30, top: 24, right: 24, left: 34 }),
      tooltip: { ...base(theme).tooltip, trigger: "axis", formatter: (items: { seriesName: string; value: [number, number] }[]) => {
        const own = items.find((i) => i.seriesName === active?.threadId);
        return own ? `<b>${esc(threadTitle(active?.title, active?.harness))}</b><br/>Call ${own.value[0]} · Kontext ${tokens(own.value[1])}` : "";
      } },
      xAxis: { ...valueAxis(theme, { min: 1, max: "dataMax" }), ...axisName(theme, active?.callUnit === "t3_turn" ? "T3-Turn #" : "API-Call #") },
      yAxis: { ...valueAxis(theme, { min: 0, max, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: (v: number) => tokens(v) } }), ...axisName(theme, "Kontext-Füllstand (Tokens)", "middle", 44) },
      series: series.map((s) => {
        const isActive = s.threadId === active?.threadId;
        return {
          type: "line", name: s.threadId, z: isActive ? 5 : 1, symbol: "none", step: false,
          data: s.points.map((p) => [p.call, p.contextTotalTokens]),
          lineStyle: { color: isActive ? theme.series[0] : alpha(theme.text3, 0.18), width: isActive ? 1.75 : 1 },
          emphasis: { disabled: true },
          ...(isActive ? {
            areaStyle: { color: alpha(theme.series[0]!, 0.08) },
            markLine: {
              silent: true, symbol: "none",
              data: [
                { yAxis: threshold, lineStyle: { color: theme.crit, type: "solid", width: 1 }, label: { formatter: `${tokens(threshold)} · ORCHESTRATOR.md §9`, color: theme.crit, position: "insideEndTop", fontSize: 10.5 } },
                ...compactions.map((call) => ({ xAxis: call, lineStyle: { color: theme.warn, type: "dashed", width: 1 }, label: { formatter: "Compaction", color: theme.warn, position: "insideEndTop", fontSize: 10 } })),
              ],
            },
          } : {}),
        };
      }),
    };
  }

  function peakChart(theme: Theme) {
    const rows = groups.map((g) => ({ label: `${harnessName(g.harness)} · ${roleName(g.role)}`, box: g.peak, color: theme.series[slot(g.harness) % 6]! }));
    return {
      ...base(theme, { bottom: 30 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number }) => p.dataIndex == null ? "" : boxTooltip(rows[p.dataIndex]!.label, groups[p.dataIndex]!.peak, tokens) },
      yAxis: categoryAxis(theme, groups.map((g) => `${harnessName(g.harness)} · ${roleName(g.role)}  n=${g.peak.n}`)),
      xAxis: { ...valueAxis(theme, { type: "log", logBase: 10, min: 1000, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: (v: number) => tokens(v) } }), ...axisName(theme, "Peak-Kontext pro Thread (Tokens, log)") },
      series: [
        boxCiSeries(rows, true, (v) => Math.max(1000, v)),
        { type: "line", data: [], markLine: { silent: true, symbol: "none", data: [{ xAxis: threshold }], lineStyle: { color: theme.crit, type: "solid", width: 1 }, label: { formatter: "150k", color: theme.crit, fontSize: 10 } } },
      ],
    };
  }

  function overChart(theme: Theme) {
    const rows = groups.map((g) => [{ rate: g.overThreshold, color: theme.crit, label: "> 150k" }]);
    return {
      ...base(theme, { bottom: 30, left: 4 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number }) => rateTooltip(`${harnessName(groups[p.dataIndex]!.harness)} · ${roleName(groups[p.dataIndex]!.role)} > ${tokens(threshold)}`, groups[p.dataIndex]!.overThreshold) },
      yAxis: categoryAxis(theme, groups.map(() => ""), { axisLabel: { show: false } }),
      xAxis: { ...valueAxis(theme, { min: 0, max: 100, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: "{value}%" } }), ...axisName(theme, `% Threads > ${tokens(threshold)} (Wilson-95%)`) },
      series: rateCiSeries(rows, true, ["> 150k"]),
    };
  }

  function paretoChart(theme: Theme) {
    const byHarness = harnesses.map((h) => pareto.points.filter((p) => p.harness === h));
    const jitter = (id: string) => ((id.charCodeAt(id.length - 1) * 37 + id.charCodeAt(id.length - 3)) % 41) / 100 - 0.2;
    const shapes = ["rect", "triangle", "diamond", "circle"];
    return {
      ...base(theme, { bottom: 30, top: 28, right: 20, left: 34 }),
      legend: { top: 0, right: 0, icon: "rect", itemWidth: 8, itemHeight: 8, textStyle: { color: theme.text2, fontSize: 11 } },
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { data: { item: (typeof pareto.points)[number] } }) => {
        const it = p.data?.item;
        return it ? `<b>${esc(threadTitle(it.title, it.harness))}</b><br/>${esc(projectName(it.projectName))} · ${esc(modelName(it.model))}<br/>${xMode === "totalTokens" ? "Tokens" : "Carry-Cost"} ${tokens(it[xMode])} · Friktion ${it.frictionScore}${it.netLocPer100k == null ? "" : ` · ${signed(it.netLocPer100k)} LOC/100k`}${it.reworkRatio == null ? "" : ` · Rework ${pct(it.reworkRatio)}`}` : "";
      } },
      xAxis: { ...valueAxis(theme, { type: "log", logBase: 10, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: (v: number) => tokens(v) } }), ...axisName(theme, xMode === "totalTokens" ? "Tokens pro Thread (log) →  teurer" : "Carry-Cost pro Thread (log) →  teurer") },
      yAxis: yMode === "friction"
        ? { ...valueAxis(theme, { min: -0.5, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: (v: number) => (Number.isInteger(v) && v >= 0 ? String(v) : "") } }), ...axisName(theme, "Friktion ↓ besser (Retries + Dup + Rework)", "middle", 30) }
        : { ...symlogAxis(theme, Math.min(0, ...pareto.points.map((p) => p.netLocPer100k!)), Math.max(1, ...pareto.points.map((p) => p.netLocPer100k!)), 1, signed), ...axisName(theme, "Netto-LOC / 100k Tokens ↑ (signed symlog)", "middle", 40) },
      series: [
        ...byHarness.map((points, i) => ({
          type: "scatter", name: harnessName(harnesses[i]!), symbol: shapes[i % 4], symbolSize: 5,
          itemStyle: { color: alpha(theme.series[i % 6]!, 0.55) },
          data: points.map((p) => ({ value: [p[xMode], yMode === "friction" ? p.frictionScore + jitter(p.threadId) : symlog(p.netLocPer100k!, 1)], item: p })),
        })),
        {
          type: "line", name: "Pareto-Front", step: "end", symbol: "rect", symbolSize: 7, z: 10,
          lineStyle: { color: theme.text1, width: 1.5 }, itemStyle: { color: theme.text1 },
          data: pareto.frontier.map((p) => ({ value: [p[xMode], yMode === "friction" ? p.frictionScore : symlog(p.netLocPer100k!, 1)], item: p })),
        },
      ],
    };
  }

  function pickPareto(params: { data: unknown }) {
    const item = (params.data as { item?: { threadId: string } } | null)?.item;
    if (item) onopen([item.threadId]);
  }
</script>

<div class="grid gap-3 xl:grid-cols-12">
  <Panel title="Wie füllt sich der Orchestrator-Kontext über die Calls?" class="xl:col-span-8">
    {#snippet meta()}
      <span class="num">{selected ? `${harnessName(selected.harness)} · ${modelName(selected.model)} · Peak ${tokens(selected.peak)}` : ""}</span>
      <Badge n={selected?.points.length ?? 0} level="E1" title="n = Calls im gewählten Thread" />
      {#if selected}<button class="ctl !h-6 border !border-line" onclick={() => onopen([selected.threadId])}>Forensik öffnen</button>{/if}
    {/snippet}
    {#if selected}
      <EChart label="Kontext-Sägezahn über API-Calls mit 150k-Regel und Compactions" height={300} build={sawtoothChart} onpick={(p) => p.seriesName && onopen([p.seriesName])} />
    {:else}
      <p class="p-6 text-text-3">Keine Kontext-Messungen in diesem Filter.</p>
    {/if}
  </Panel>
  <Panel title="Threads nach Peak-Kontext" class="xl:col-span-4">
    {#snippet meta()}<Badge n={series.length} level={null} />{/snippet}
    <ul class="max-h-[300px] overflow-y-auto text-[11.5px]">
      {#each series as s (s.threadId)}
        <li>
          <button class="grid w-full grid-cols-[minmax(0,1fr)_auto] items-baseline gap-2 px-2 py-1 text-left hover:bg-surface-2" class:bg-select-soft={s.threadId === selected?.threadId} onclick={() => (pickedThread = s.threadId)} ondblclick={() => onopen([s.threadId])} title="Klick: Sägezahn · Doppelklick: Forensik">
            <span class="min-w-0 truncate text-text-1">{threadTitle(s.title, s.harness)} <span class="text-text-3">· {projectName(s.projectName)}</span></span>
            <span class="num" class:text-crit={s.peak > threshold} class:text-text-2={s.peak <= threshold}>{tokens(s.peak)}</span>
          </button>
        </li>
      {/each}
    </ul>
  </Panel>

  <Panel title={`Wie oft reißt ein Thread die ${tokens(threshold)}-Regel?`} class="xl:col-span-12"
    note="Peak-Kontext je Harness × Rolle (Gruppen ab n=3). Box = Q1–Q3, Balken = Bootstrap-95%-CI des Medians; rechts Anteil über der Regel mit Wilson-95%-CI.">
    {#snippet meta()}<Badge n={groupN} level="E1" />{/snippet}
    <div class="grid grid-cols-1 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
      <EChart label="Peak-Kontext je Gruppe, Log-Boxplot mit 95%-CI" height={groupHeight} build={peakChart} />
      <EChart label="Anteil über 150k je Gruppe mit Wilson-CI" height={groupHeight} build={overChart} />
    </div>
  </Panel>

  <Panel title="Was bekommt man für die Tokens — und wer liegt auf der Pareto-Front?" class="xl:col-span-12"
    note={`Treppe = Pareto-Front (${yMode === "friction" ? "niedrigste Friktion" : "meiste Netto-LOC pro 100k Tokens"} bei höchstens gleichem Aufwand).${yMode === "friction" ? " Friktion ganzzahlig, Punkte ±0.2 vertikal gestreut." : ""} ${pareto.excluded} Threads ohne positiven X-Wert oder ohne Messung ausgelassen. Klick öffnet die Forensik.`}>
    {#snippet meta()}
      <Segmented label="Y-Achse" value={yMode} onchange={(v) => (yMode = v)} options={[{ value: "friction", label: "Friktion" }, { value: "output", label: "LOC/100k" }]} />
      <Segmented label="X-Achse" value={xMode} onchange={(v) => (xMode = v)} options={[{ value: "totalTokens", label: "Tokens" }, { value: "carryCostTokens", label: "Carry-Cost" }]} />
      <Badge n={pareto.points.length} level="E1" />
    {/snippet}
    <EChart label="Pareto-Scatter Aufwand gegen Friktion" height={340} build={paretoChart} onpick={pickPareto} />
  </Panel>
</div>
