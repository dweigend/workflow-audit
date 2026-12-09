<script lang="ts">
  import type { InsightsData, NumericInsightMetric, ThreadParameters } from "#lib/insights-types.ts";
  import {
    alpha, axisName, base, boxCiSeries, boxTooltip, categoryAxis, esc, symlog, symlogAxis, valueAxis, type Theme,
  } from "#lib/insights/chart-kit.ts";
  import { duration, harnessName, metricLabels, modelName, pct, projectName, roleName, tokens, unknownModel, worktreeClassNames } from "#lib/insights/format.ts";
  import { boxplotBootstrapCI, spearmanRho } from "#lib/stats.ts";
  import Badge from "./Badge.svelte";
  import EChart from "./EChart.svelte";
  import Hint from "./Hint.svelte";
  import Panel from "./Panel.svelte";
  import Segmented from "./Segmented.svelte";
  import Swatch from "./Swatch.svelte";

  interface Props {
    data: InsightsData["v4Explorer"];
    focus: boolean;
    onopen: (threadIds: string[]) => void;
    onfilter: (key: "model" | "project", value: string) => void;
  }
  let { data, focus, onopen, onfilter }: Props = $props();

  type Mode = "heatmap" | "scatter" | "boxplot";
  type GroupKey = "none" | "harness" | "model" | "projectName" | "role" | "worktreeClass";
  let mode = $state<Mode>("heatmap");
  let xMetric = $state<NumericInsightMetric>("toolCalls");
  let yMetric = $state<NumericInsightMetric>("peakContextTokens");
  let groupKey = $state<GroupKey>("harness");
  let funnelBy = $state<"model" | "project" | "skill">("model");

  const groupLabel = (key: GroupKey, record: ThreadParameters): string => {
    switch (key) {
      case "harness": return harnessName(record.harness);
      case "model": return modelName(record.model);
      case "projectName": return projectName(record.projectName);
      case "role": return roleName(record.role);
      case "worktreeClass": return record.worktreeClass ? worktreeClassNames[record.worktreeClass] : "Kein Worktree";
      default: return "Alle";
    }
  };
  const groupOptions: { value: GroupKey; label: string }[] = [
    { value: "none", label: "—" }, { value: "harness", label: "Harness" }, { value: "model", label: "Modell" },
    { value: "projectName", label: "Projekt" }, { value: "role", label: "Rolle" }, { value: "worktreeClass", label: "Worktree" },
  ];

  const scale = (metric: NumericInsightMetric) =>
    metric === "reworkRatio" ? null : metric === "durationMs" ? 60_000 : metric.endsWith("Tokens") ? 100 : 1;
  const fmt = (metric: NumericInsightMetric) => (v: number) =>
    metric === "durationMs" ? duration(v) : metric === "reworkRatio" ? pct(v) : tokens(v);
  const t = (metric: NumericInsightMetric) => (v: number) => (scale(metric) == null ? v : symlog(v, scale(metric)!));

  function axisFor(theme: Theme, metric: NumericInsightMetric, values: number[]) {
    const linthresh = scale(metric);
    if (linthresh == null) return valueAxis(theme, { min: 0, max: 1, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: (v: number) => pct(v) } });
    return symlogAxis(theme, Math.min(0, ...values), Math.max(1, ...values), linthresh, fmt(metric));
  }

  const pairs = $derived(data.records.filter((r) => Number.isFinite(r[xMetric]) && Number.isFinite(r[yMetric])));
  const overall = $derived(spearmanRho(data.records.map((r) => r[xMetric]), data.records.map((r) => r[yMetric])));
  const groupsOf = (records: ThreadParameters[]) => {
    const map = new Map<string, ThreadParameters[]>();
    for (const r of records) {
      const key = groupLabel(groupKey, r);
      map.set(key, [...(map.get(key) ?? []), r]);
    }
    return [...map.entries()].sort((a, b) => b[1].length - a[1].length);
  };
  const scatterGroups = $derived.by(() => {
    const all = groupsOf(pairs);
    const head = all.slice(0, 6);
    const rest = all.slice(6).flatMap(([, items]) => items);
    return rest.length ? [...head, ["Weitere", rest] as [string, ThreadParameters[]]] : head;
  });
  const boxGroups = $derived(groupsOf(data.records.filter((r) => Number.isFinite(r[yMetric]))).filter(([, items]) => items.length >= 5).slice(0, 14)
    .map(([label, items]) => ({ label, items, box: boxplotBootstrapCI(items.map((r) => r[yMetric] as number)) })));

  function heatmap(theme: Theme) {
    const metrics = data.metrics;
    const cells = data.spearman.flatMap((row, i) => row.map((cell, j) => [j, i, cell.rho == null ? "-" : Number(cell.rho.toFixed(2)), cell.n]));
    const labels = metrics.map((m) => metricLabels[m] ?? m);
    return {
      ...base(theme, { bottom: 8, right: 70, top: 8 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { value: [number, number, number | string, number] }) =>
        `<b>${esc(labels[p.value[1]])}</b> × <b>${esc(labels[p.value[0]])}</b><br/>Spearman ρ = ${esc(p.value[2])} · n=${esc(p.value[3])}<br/><span style="opacity:.7">Klick → Log-Scatter</span>` },
      xAxis: { type: "category", data: labels, position: "top", axisLabel: { color: theme.text2, fontSize: 10.5, rotate: 40, interval: 0 }, axisLine: { show: false }, axisTick: { show: false }, splitArea: { show: false } },
      yAxis: { type: "category", data: labels, inverse: true, axisLabel: { color: theme.text2, fontSize: 10.5, interval: 0 }, axisLine: { show: false }, axisTick: { show: false } },
      visualMap: { min: -1, max: 1, calculable: false, orient: "vertical", right: 0, top: "middle", itemWidth: 10, itemHeight: 160, text: ["ρ +1", "−1"], textStyle: { color: theme.text3, fontSize: 10 }, inRange: { color: [theme.crit, theme.surface1, theme.series[0]] }, dimension: 2 },
      series: [{
        type: "heatmap", data: cells,
        label: { show: true, color: theme.text1, fontSize: 9.5, formatter: (p: { value: [number, number, number | string] }) => (p.value[0] === p.value[1] ? "" : String(p.value[2])) },
        itemStyle: { borderColor: theme.surface0, borderWidth: 1 }, emphasis: { itemStyle: { borderColor: theme.text1 } },
      }],
    };
  }

  function scatter(theme: Theme) {
    const tx = t(xMetric);
    const ty = t(yMetric);
    const xs = pairs.map((r) => r[xMetric] as number);
    const ys = pairs.map((r) => r[yMetric] as number);
    const shapes = ["rect", "triangle", "diamond", "circle", "pin", "roundRect", "emptyRect"];
    return {
      ...base(theme, { bottom: 30, top: 30, right: 20, left: 34 }),
      legend: { top: 0, left: 0, icon: "rect", itemWidth: 8, itemHeight: 8, textStyle: { color: theme.text2, fontSize: 10.5 } },
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { data: { r: ThreadParameters } }) => {
        const r = p.data.r;
        return `${esc(groupLabel(groupKey, r))} · ${esc(projectName(r.projectName))}<br/>${esc(metricLabels[xMetric])} ${esc(fmt(xMetric)(r[xMetric] as number))}<br/>${esc(metricLabels[yMetric])} ${esc(fmt(yMetric)(r[yMetric] as number))}`;
      } },
      xAxis: { ...axisFor(theme, xMetric, xs), ...axisName(theme, `${metricLabels[xMetric]} (${scale(xMetric) == null ? "linear" : "symlog"})`) },
      yAxis: { ...axisFor(theme, yMetric, ys), ...axisName(theme, `${metricLabels[yMetric]} (${scale(yMetric) == null ? "linear" : "symlog"})`, "middle", 44) },
      series: scatterGroups.map(([label, items], i) => {
        const rho = spearmanRho(items.map((r) => r[xMetric]), items.map((r) => r[yMetric]));
        return {
          type: "scatter", name: `${label}  ρ=${rho.rho == null ? "—" : rho.rho.toFixed(2)} n=${rho.n}`, symbol: shapes[i % shapes.length], symbolSize: 5,
          itemStyle: { color: alpha(i === 6 ? theme.text3 : theme.series[i % 6]!, 0.55) },
          data: items.map((r) => ({ value: [tx(r[xMetric] as number), ty(r[yMetric] as number)], r })),
        };
      }),
    };
  }

  function boxplot(theme: Theme) {
    const rows = boxGroups.map((g, i) => ({ label: g.label, box: g.box, color: theme.series[i % 6]! }));
    const values = boxGroups.flatMap((g) => [g.box.min ?? 0, g.box.max ?? 0]);
    return {
      ...base(theme, { bottom: 30 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number }) => boxTooltip(rows[p.dataIndex]!.label, rows[p.dataIndex]!.box, (v) => (v == null ? "—" : fmt(yMetric)(v))) },
      yAxis: categoryAxis(theme, boxGroups.map((g) => `${g.label}  n=${g.box.n}`), { axisLabel: { color: theme.text2, fontSize: 11, width: 240, overflow: "truncate" } }),
      xAxis: { ...axisFor(theme, yMetric, values), ...axisName(theme, `${metricLabels[yMetric]} (${scale(yMetric) == null ? "linear" : "symlog"})`) },
      series: [boxCiSeries(rows, true, t(yMetric))],
    };
  }

  const capped = $derived(data.cohortThreads > data.records.length);
  const funnel = $derived(data.funnels.find((f) => f.by === funnelBy) ?? null);
  const funnelLabel = (label: string) => (funnelBy === "model" ? modelName(label) : label);
  /** Focus mode keeps groups with n > 5 and drops placeholder or unattributed model labels. */
  const funnelPoints = $derived((funnel?.points ?? []).filter((p) => !focus || (p.n > 5 && !p.label.startsWith("<") && p.label !== unknownModel)));

  function funnelChart(theme: Theme) {
    const f = funnel!;
    // O/E uses stratified expected counts, so the precision axis is E itself: O/E = 1 ± z/√E (Poisson approximation).
    const shown = funnelPoints.filter((p) => p.observedExpectedRatio != null && p.expected > 0);
    const minE = Math.min(1, ...shown.map((p) => p.expected)) / 1.3;
    const maxE = Math.max(10, ...shown.map((p) => p.expected)) * 1.3;
    const es = Array.from({ length: 120 }, (_, i) => Math.exp(Math.log(minE) + Math.log(maxE / minE) * i / 119));
    const bound = (e: number, z: number) => Math.max(0, 1 + z / Math.sqrt(e));
    const limit = (z: number) => es.map((e) => [e, bound(e, z)]);
    const line = (z: number, color: string, dashed: boolean, name: string) => ({
      type: "line", name, data: limit(z), smooth: true, symbol: "none", silent: true,
      lineStyle: { color, width: 1, type: dashed ? "dashed" : "solid" }, itemStyle: { color },
    });
    const outside = (p: (typeof f.points)[number], z = 1.959963984540054) =>
      p.observedExpectedRatio != null && p.expected > 0 && (p.observedExpectedRatio > bound(p.expected, z) || p.observedExpectedRatio < bound(p.expected, -z));
    // Label the largest groups first and skip any label that would land on an already labelled point.
    const maxRatio0 = Math.max(2, ...shown.map((p) => p.observedExpectedRatio ?? 0));
    const placed: (typeof shown)[number][] = [];
    const alarming = (p: (typeof shown)[number]) => Number(outside(p, 3.090232306167814) && p.observedExpectedRatio! > 1);
    for (const p of shown.toSorted((a, b) => alarming(b) - alarming(a) || b.n - a.n)) {
      if (placed.length >= (focus ? 8 : 3)) break;
      // Approximate pixel distance in a ~460×480 px plot; labels run ~6.5 px per character to the right.
      const clear = placed.every((q) => {
        const dx = Math.log10(p.expected / q.expected) * 460 / Math.log10(maxE / minE);
        const width = 14 + 6.5 * funnelLabel(dx < 0 ? p.label : q.label).length;
        return Math.abs(dx) > width || Math.abs(p.observedExpectedRatio! - q.observedExpectedRatio!) * 480 / maxRatio0 > 14;
      });
      if (clear) placed.push(p);
    }
    const labelled = new Set(placed.map((p) => p.label));
    const maxRatio = Math.max(2, ...shown.map((p) => p.observedExpectedRatio ?? 0));
    return {
      ...base(theme, { bottom: 30, top: 12, right: 112, left: 34 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { data?: { p?: (typeof f.points)[number] } }) => {
        const it = p.data?.p;
        return it ? `<b>${esc(funnelLabel(it.label))}</b> · n=${esc(it.n)}<br/>Beobachtet ${esc(it.observed)} · Erwartet ${esc(it.expected.toFixed(1))}<br/>O/E ${esc(it.observedExpectedRatio?.toFixed(2) ?? "—")} · Rate ${esc(pct(it.observedRate))} vs. ${esc(pct(it.expectedRate))}` : "";
      } },
      xAxis: { ...valueAxis(theme, { type: "log", logBase: 10, min: minE, max: maxE, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: (v: number) => (v >= 10 ? v.toFixed(0) : v.toPrecision(1)) } }), ...axisName(theme, "Erwartet E (log)") },
      yAxis: { ...valueAxis(theme, { min: 0, max: Math.min(4, Math.max(2, Math.ceil(maxRatio * 1.15 * 2) / 2)) }), ...axisName(theme, "Beobachtet / Erwartet", "middle", 30) },
      series: [
        line(3.090232306167814, theme.text3, true, "99.8%"), line(-3.090232306167814, theme.text3, true, "99.8%"),
        line(1.959963984540054, theme.text2, false, "95%"), line(-1.959963984540054, theme.text2, false, "95%"),
        { type: "line", data: [], markLine: { silent: true, symbol: "none", label: { formatter: "O/E = 1", position: "insideStartTop", color: theme.text3, fontSize: 10 }, data: [{ yAxis: 1 }], lineStyle: { color: theme.text3, type: "solid" } } },
        {
          type: "scatter", name: "Gruppen", symbol: "rect", symbolSize: 8, z: 10, labelLayout: { hideOverlap: true },
          data: shown.map((p) => ({
            value: [p.expected, p.observedExpectedRatio], p,
            itemStyle: { color: outside(p) ? (p.observedExpectedRatio! > 1 ? theme.crit : theme.ok) : theme.series[0] },
            label: { show: labelled.has(p.label), formatter: funnelLabel(p.label), position: "right", color: theme.text2, fontSize: 10 },
          })),
        },
      ],
    };
  }

  const metricOptions = $derived(data.metrics.map((m) => ({ value: m, label: metricLabels[m] ?? m })));
</script>

<div class="grid gap-3 xl:grid-cols-12">
  <Panel title="Was hängt womit zusammen?" class="xl:col-span-7"
    info={["Spearman ρ, paarweise vollständige Fälle", "Heavy Tails auf Symlog-Achsen", "Korrelation, keine Kausalität", ...(capped ? [`Neueste ${data.records.length} von ${data.cohortThreads} Threads`] : [])]}>
    {#snippet meta()}
      {#if mode !== "boxplot"}<Hint text={mode === "heatmap" ? "Klick → Scatter" : "Klick → Forensik"} />{/if}
      <Segmented label="Ansicht" value={mode} onchange={(v) => (mode = v)} options={[{ value: "heatmap", label: "ρ-Heatmap" }, { value: "scatter", label: "Log-Scatter" }, { value: "boxplot", label: "Gruppen-Boxplot" }]} />
      <Badge n={mode === "heatmap" ? data.records.length : mode === "scatter" ? overall.n : boxGroups.reduce((s, g) => s + g.box.n, 0)} level="E1" />
    {/snippet}
    <div class="flex flex-wrap items-center gap-x-3 gap-y-1 px-1 pt-1 pb-2 text-[11.5px] text-text-3">
      {#if mode !== "boxplot"}
        <label class="flex items-center gap-1.5">X
          <select class="num h-6 border border-line bg-surface-0 px-1 text-text-1" bind:value={xMetric} disabled={mode === "heatmap"}>
            {#each metricOptions as o (o.value)}<option value={o.value}>{o.label}</option>{/each}
          </select>
        </label>
      {/if}
      <label class="flex items-center gap-1.5">Y
        <select class="num h-6 border border-line bg-surface-0 px-1 text-text-1" bind:value={yMetric} disabled={mode === "heatmap"}>
          {#each metricOptions as o (o.value)}<option value={o.value}>{o.label}</option>{/each}
        </select>
      </label>
      <label class="flex items-center gap-1.5">Gruppe
        <select class="num h-6 border border-line bg-surface-0 px-1 text-text-1" bind:value={groupKey} disabled={mode === "heatmap"}>
          {#each groupOptions as o (o.value)}<option value={o.value}>{o.label}</option>{/each}
        </select>
      </label>
      {#if mode === "scatter"}
        <span class="num ml-auto text-text-1">ρ = {overall.rho == null ? "—" : overall.rho.toFixed(2)} <span class="text-text-3">· n = {overall.n}</span></span>
      {/if}
    </div>
    {#if mode === "heatmap"}
      <EChart label="Spearman-Korrelationsmatrix der Thread-Parameter" height={540} build={heatmap}
        onpick={(p) => { const [x, y] = p.data as [number, number]; xMetric = data.metrics[x]!; yMetric = data.metrics[y]!; mode = "scatter"; }} />
    {:else if mode === "scatter"}
      <EChart label="Log-Scatterplot zweier Thread-Parameter mit Spearman ρ" height={540} build={scatter}
        onpick={(p) => { const r = (p.data as { r?: ThreadParameters }).r; if (r) onopen([r.threadId]); }} />
    {:else}
      <EChart label="Gruppen-Boxplot mit Bootstrap-95%-CI" height={Math.max(220, boxGroups.length * 28 + 60)} build={boxplot} />
    {/if}
  </Panel>

  <Panel title="Welche Gruppe hat mehr Friktion als ihre Aufgaben erwarten lassen?" class="xl:col-span-5"
    info={["Friktion = Retry, Doppel-Fetch oder Rework", "Erwartet: Rate je Rolle × Dateien-Bucket", "Grenzen: O/E = 1 ± z/√E (95% · 99,8%)", ...(capped ? [`Neueste ${data.records.length} von ${data.cohortThreads} Threads`] : [])]}>
    {#snippet meta()}
      <Segmented label="Funnel nach" value={funnelBy} onchange={(v) => (funnelBy = v)} options={[{ value: "model", label: "Modell" }, { value: "project", label: "Projekt" }, { value: "skill", label: "Skill" }]} />
      <Badge n={funnelPoints.reduce((s, p) => s + p.n, 0)} level="E1" />
    {/snippet}
    <div class="num flex flex-wrap items-center gap-x-3 gap-y-1 px-1 pt-1 pb-2 text-[10.5px] text-text-2" aria-label="Legende">
      <span class="inline-flex items-center gap-1.5"><Swatch color="var(--status-crit)" />mehr Friktion</span>
      <span class="inline-flex items-center gap-1.5"><Swatch color="var(--status-ok)" />weniger Friktion</span>
      <span class="inline-flex items-center gap-1.5"><Swatch color="var(--series-1)" />im Rahmen</span>
      <span class="inline-flex items-center gap-1.5"><Swatch color="var(--text-2)" shape="line" />95%</span>
      <span class="inline-flex items-center gap-1.5"><Swatch color="var(--text-3)" shape="dashed" />99,8%</span>
      {#if funnelBy !== "skill"}<span class="ml-auto"><Hint text="Klick → Filter" /></span>{/if}
    </div>
    {#if funnel && funnel.expectedRate}
      <EChart label="Schwierigkeitsbereinigter Funnel-Plot mit 95%- und 99,8%-Grenzen" height={540} build={funnelChart}
        onpick={(p) => { const it = (p.data as { p?: { label: string } } | null)?.p; if (it && funnelBy !== "skill") onfilter(funnelBy, it.label); }} />
    {:else}
      <p class="p-6 text-text-3">Zu wenige Threads für einen Funnel in diesem Filter.</p>
    {/if}
  </Panel>
</div>
