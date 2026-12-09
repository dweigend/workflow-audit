<script lang="ts">
  import type { InsightsData, ReviewRound } from "#lib/insights-types.ts";
  import {
    axisName, base, boxCiSeries, boxTooltip, categoryAxis, esc, intervalSeries, rateCiSeries, rateTooltip, symlog, symlogAxis, valueAxis,
    type Theme,
  } from "#lib/insights/chart-kit.ts";
  import { modelName, signed, unknownModel } from "#lib/insights/format.ts";
  import Badge from "./Badge.svelte";
  import EChart from "./EChart.svelte";
  import Hint from "./Hint.svelte";
  import Panel from "./Panel.svelte";
  import Swatch from "./Swatch.svelte";

  interface Props { data: InsightsData["v1ReviewImpact"]; focus: boolean; onopen: (threadIds: string[]) => void }
  let { data, focus, onopen }: Props = $props();

  const roundOrder: ReviewRound[] = ["R1", "R2", "R3", "R4+"];
  /** Focus mode drops thin and unattributed reviewers; `alle` shows every row. */
  const relevant = (model: string, n: number) => !focus || (n > 5 && model !== unknownModel);

  const roundTotals = $derived([...new Set(data.rounds.map((r) => r.reviewerModel))]
    .map((model) => ({ model, n: data.rounds.filter((r) => r.reviewerModel === model).reduce((s, r) => s + r.cleanRate.n + r.otherReviews, 0) }))
    .sort((a, b) => b.n - a.n || a.model.localeCompare(b.model)));
  /** One color per model across both panels, ranked by review volume; models past the palette stay neutral. */
  const palette = $derived(new Map(roundTotals.filter((r) => r.model !== unknownModel).slice(0, 6).map((r, i) => [r.model, i])));
  const colorOf = (theme: Theme, model: string) => (palette.has(model) ? theme.series[palette.get(model)!]! : theme.text3);

  const reviewers = $derived(data.reviewers.filter((r) => r.netLoc.n > 0 && relevant(r.reviewerModel, r.netLoc.n)));
  const totalN = $derived(reviewers.reduce((sum, r) => sum + r.netLoc.n, 0));
  const rowHeight = $derived(Math.max(160, reviewers.length * 30 + 56));

  const overlayModels = $derived(roundTotals.filter((r) => relevant(r.model, r.n)).slice(0, focus ? 6 : undefined));
  /** The five largest reviewers start visible; chips switch any model on or off. */
  let toggled = $state<Map<string, boolean>>(new Map());
  const isOn = (model: string) => toggled.get(model) ?? overlayModels.findIndex((m) => m.model === model) < 5;
  const active = $derived(overlayModels.filter((r) => isOn(r.model)));
  const emptyRound = (reviewerModel: string, round: ReviewRound) => ({
    reviewerModel, round, otherReviews: 0, evidenceLevel: "E1" as const,
    score: { n: 0, min: null, q1: null, median: null, ciLow: null, ciHigh: null, q3: null, max: null, mean: null },
    cleanRate: { k: 0, n: 0, rate: null, ciLow: null, ciHigh: null },
  });
  const cell = (model: string, round: ReviewRound) => data.rounds.find((r) => r.reviewerModel === model && r.round === round) ?? emptyRound(model, round);
  const roundN = (round: ReviewRound) => active.reduce((s, m) => { const c = cell(m.model, round); return s + c.cleanRate.n + c.otherReviews; }, 0);
  const activeN = $derived(roundOrder.reduce((s, round) => s + roundN(round), 0));

  function toggle(model: string) {
    toggled = new Map(toggled).set(model, !isOn(model));
  }
  function isolate(model: string) {
    toggled = new Map(overlayModels.map((m) => [m.model, m.model === model]));
  }

  function netLocChart(theme: Theme) {
    const lows = reviewers.map((r) => r.netLoc.min ?? 0);
    const highs = reviewers.map((r) => r.netLoc.max ?? 0);
    const rows = reviewers.map((r) => ({ label: modelName(r.reviewerModel), box: r.netLoc, color: colorOf(theme, r.reviewerModel) }));
    return {
      ...base(theme, { bottom: 30 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number }) => boxTooltip(rows[p.dataIndex]!.label, rows[p.dataIndex]!.box, signed) },
      yAxis: categoryAxis(theme, reviewers.map((r) => `${modelName(r.reviewerModel)}  n=${r.netLoc.n}`)),
      xAxis: { ...symlogAxis(theme, Math.min(...lows), Math.max(...highs), 10, signed), ...axisName(theme, "← schrumpft · Δ Netto-LOC · wächst →") },
      series: [
        boxCiSeries(rows, true, (v) => symlog(v, 10)),
        { type: "line", data: [], markLine: { silent: true, symbol: "none", label: { show: false }, data: [{ xAxis: 0 }], lineStyle: { color: theme.text2, type: "solid", width: 1 } } },
      ],
    };
  }

  function directionChart(theme: Theme) {
    const rows = reviewers.map((r) => [
      { rate: r.pctGrew, color: theme.warn, label: "↑ wächst" },
      { rate: r.pctShrank, color: theme.ok, label: "↓ schrumpft" },
    ]);
    return {
      ...base(theme, { bottom: 30, left: 4 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number; seriesIndex: number }) => rateTooltip(`${modelName(reviewers[p.dataIndex]!.reviewerModel)} · ${rows[p.dataIndex]![p.seriesIndex]!.label}`, rows[p.dataIndex]![p.seriesIndex]!.rate) },
      yAxis: categoryAxis(theme, reviewers.map(() => ""), { axisLabel: { show: false } }),
      xAxis: { ...valueAxis(theme, { min: 0, max: 100, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: "{value}%" } }), ...axisName(theme, "% der Reviews") },
      series: rateCiSeries(rows, true, ["% ↑", "% ↓"]),
    };
  }

  const roundAxis = (theme: Theme) => ({ ...categoryAxis(theme, roundOrder.map((round) => `${round}\nn=${roundN(round)}`), { inverse: false, boundaryGap: true }) });

  function scoreChart(theme: Theme) {
    const rows = roundOrder.map((round) => active.map(({ model }) => {
      const s = cell(model, round).score;
      return { value: s.median, low: s.ciLow, high: s.ciHigh, color: colorOf(theme, model) };
    }));
    return {
      ...base(theme, { bottom: 34, left: 30 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number; seriesIndex: number }) => {
        const model = active[p.seriesIndex]!.model;
        const round = roundOrder[p.dataIndex]!;
        return boxTooltip(`${modelName(model)} · ${round}`, cell(model, round).score, (v) => (v == null ? "—" : `${v.toFixed(1)}/10`));
      } },
      xAxis: roundAxis(theme),
      yAxis: { ...valueAxis(theme, { min: 0, max: 10, interval: 2 }), ...axisName(theme, "Score /10", "middle", 26) },
      series: intervalSeries(rows, false, active.map((m) => m.model), true),
    };
  }

  function cleanChart(theme: Theme) {
    const rows = roundOrder.map((round) => active.map(({ model }) => ({ rate: cell(model, round).cleanRate, color: colorOf(theme, model), label: model })));
    return {
      ...base(theme, { bottom: 34, left: 30 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number; seriesIndex: number }) => {
        const model = active[p.seriesIndex]!.model;
        const c = cell(model, roundOrder[p.dataIndex]!);
        return `${rateTooltip(`${modelName(model)} · ${c.round} · clean`, c.cleanRate)}<br/>${esc(c.otherReviews)} ohne Urteil`;
      } },
      xAxis: roundAxis(theme),
      yAxis: { ...valueAxis(theme, { min: 0, max: 100, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: "{value}%" } }), ...axisName(theme, "% clean", "middle", 40) },
      series: rateCiSeries(rows, false, active.map((m) => m.model), true),
    };
  }

  const cssColor = (model: string) => (palette.has(model) ? `var(--series-${palette.get(model)! + 1})` : "var(--text-3)");
</script>

<div class="grid gap-3 xl:grid-cols-12">
  <Panel title="Wird Code nach dem Review größer oder kleiner?" class="xl:col-span-12"
    info={["Box = Q1–Q3 · Whisker = Min/Max", "Farbbalken = Median, Bootstrap-95%-CI", "Rechts: Anteil, Wilson-95%", "Nur Reviews mit gemessenem Folge-Edit"]}>
    {#snippet meta()}
      <span class="num inline-flex items-center gap-1.5"><Swatch color="var(--status-warn)" />wächst</span>
      <span class="num inline-flex items-center gap-1.5"><Swatch color="var(--status-ok)" />schrumpft</span>
      <Hint text="Klick → Forensik" />
      <Badge n={totalN} level="E1" />
    {/snippet}
    {#if reviewers.length}
      <div class="grid grid-cols-1 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <EChart label="Netto-LOC nach Review je Reviewer, Boxplot mit 95%-CI" height={rowHeight} build={netLocChart} onpick={(p) => onopen(reviewers[p.dataIndex]?.sampleThreadIds ?? [])} />
        <EChart label="Anteil wachsender und schrumpfender Reviews mit Wilson-CI" height={rowHeight} build={directionChart} onpick={(p) => onopen(reviewers[p.dataIndex]?.sampleThreadIds ?? [])} />
      </div>
    {:else}
      <p class="p-6 text-text-3">Keine Reviews mit gemessener Netto-LOC in diesem Filter.</p>
    {/if}
  </Panel>

  <Panel title="Wie zufrieden wird der Reviewer von R1 → R4+?" class="xl:col-span-12"
    info={["Score: Median, Bootstrap-95%-CI", "Clean: Anteil an clean + blocker, Wilson-95%", "Runde: Rn im Titel, sonst Re-Review desselben Pakets", "Klick: Modell an/aus · Doppelklick: nur dieses"]}>
    {#snippet meta()}
      <div class="flex flex-wrap items-center gap-0.5" role="group" aria-label="Reviewer-Modelle">
        {#each overlayModels as m (m.model)}
          <button class="ctl num !h-[22px] !gap-1.5 !px-1.5 !text-[11px]" aria-pressed={isOn(m.model)} class:opacity-40={!isOn(m.model)}
            onclick={() => toggle(m.model)} ondblclick={() => isolate(m.model)} title={`${m.n} Reviews`}>
            <Swatch color={cssColor(m.model)} />{modelName(m.model)}
          </button>
        {/each}
      </div>
      <Badge n={activeN} level="E1" />
    {/snippet}
    {#if active.length}
      <div class="grid grid-cols-1 lg:grid-cols-2">
        <EChart label="Review-Score je Runde und Modell, Median mit 95%-CI" height={260} build={scoreChart} />
        <EChart label="Anteil clean-Urteile je Runde und Modell mit Wilson-CI" height={260} build={cleanChart} />
      </div>
    {:else}
      <p class="p-6 text-text-3">{overlayModels.length ? "Alle Modelle ausgeblendet." : "Keine Review-Runden in diesem Filter."}</p>
    {/if}
  </Panel>
</div>
