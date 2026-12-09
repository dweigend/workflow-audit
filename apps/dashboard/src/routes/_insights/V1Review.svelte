<script lang="ts">
  import type { EChartsCoreOption } from "echarts/core";
  import type { InsightsData, ReviewRound } from "#lib/insights-types.ts";
  import {
    axisName, base, boxChart, boxTooltip, categoryAxis, esc, intervalSeries, percentAxis, rateCiSeries, rateTooltip, referenceLine, symlog, symlogAxis, valueAxis,
    type Theme,
  } from "#lib/insights/chart-kit.ts";
  import { modelName, signed, unknownModel } from "#lib/insights/format.ts";
  import Badge from "./Badge.svelte";
  import EChart from "#lib/components/EChart.svelte";
  import Hint from "./Hint.svelte";
  import Panel from "./Panel.svelte";
  import Swatch from "./Swatch.svelte";

  interface Props { data: InsightsData["v1ReviewImpact"]; focus: boolean; onopen: (threadIds: string[]) => void }
  let { data, focus, onopen }: Props = $props();

  const roundOrder: ReviewRound[] = ["R1", "R2", "R3", "R4+"];
  /** Focus mode drops thin and unattributed reviewers; `alle` shows every row. */
  const relevant = (model: string, n: number) => !focus || (n > 5 && model !== unknownModel);

  const roundTotals = $derived.by(() => {
    const totals = new Map<string, number>();
    for (const { reviewerModel, cleanRate, otherReviews } of data.rounds) {
      totals.set(reviewerModel, (totals.get(reviewerModel) ?? 0) + cleanRate.n + otherReviews);
    }
    return [...totals].map(([model, n]) => ({ model, n })).sort((a, b) => b.n - a.n || a.model.localeCompare(b.model));
  });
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
  const roundRows = $derived(roundOrder.map((round) => {
    const cells = active.map(({ model }) => data.rounds.find((r) => r.reviewerModel === model && r.round === round));
    const n = cells.reduce((sum, cell) => sum + (cell?.cleanRate.n ?? 0) + (cell?.otherReviews ?? 0), 0);
    return { round, cells, n };
  }));
  const activeN = $derived(roundRows.reduce((sum, row) => sum + row.n, 0));
  const toggle = (model: string) => { toggled = new Map(toggled).set(model, !isOn(model)); };
  const isolate = (model: string) => { toggled = new Map(overlayModels.map((m) => [m.model, m.model === model])); };

  function netLocChart(theme: Theme) {
    const rows = reviewers.map((r) => ({ label: modelName(r.reviewerModel), box: r.netLoc, color: colorOf(theme, r.reviewerModel) }));
    const min = Math.min(...rows.map(({ box }) => box.min ?? 0));
    const max = Math.max(...rows.map(({ box }) => box.max ?? 0));
    const chart = boxChart(theme, rows, {
      ...symlogAxis(theme, min, max, 10, signed), ...axisName(theme, "← schrumpft · Δ Netto-LOC · wächst →"),
    }, (v) => symlog(v, 10), signed);
    return { ...chart, series: [...chart.series, referenceLine(theme.text2, [{ xAxis: 0 }])] };
  }

  function directionChart(theme: Theme) {
    const rows = reviewers.map((r) => [
      { rate: r.pctGrew, color: theme.warn, label: "↑ wächst" },
      { rate: r.pctShrank, color: theme.ok, label: "↓ schrumpft" },
    ]);
    return {
      ...base(theme, { bottom: 30, left: 4 }, ({ dataIndex, seriesIndex }: { dataIndex: number; seriesIndex: number }) => {
        const { label, rate } = rows[dataIndex]![seriesIndex]!;
        return rateTooltip(`${modelName(reviewers[dataIndex]!.reviewerModel)} · ${label}`, rate);
      }),
      yAxis: categoryAxis(theme, reviewers.map(() => ""), { axisLabel: { show: false } }),
      xAxis: { ...percentAxis(theme), ...axisName(theme, "% der Reviews") },
      series: rateCiSeries(rows, true, ["% ↑", "% ↓"]),
    };
  }

  function roundChart(theme: Theme, clean: boolean) {
    const models = active.map(({ model }) => model);
    const rows = roundRows.map(({ cells }) => cells.map((cell, i) => ({ cell, color: colorOf(theme, models[i]!) })));
    const emptyRate = { k: 0, n: 0, rate: null, ciLow: null, ciHigh: null };
    return {
      ...base(theme, { bottom: 34, left: 30 }, ({ dataIndex, seriesIndex }: { dataIndex: number; seriesIndex: number }) => {
        const { round, cells } = roundRows[dataIndex]!;
        const cell = cells[seriesIndex];
        if (!cell) return "";
        const label = `${modelName(models[seriesIndex]!)} · ${round}`;
        return clean
          ? `${rateTooltip(`${label} · clean`, cell.cleanRate)}<br/>${esc(cell.otherReviews)} ohne Urteil`
          : boxTooltip(label, cell.score, (v) => v == null ? "—" : `${v.toFixed(1)}/10`);
      }),
      xAxis: categoryAxis(theme, roundRows.map(({ round, n }) => `${round}\nn=${n}`), { inverse: false, boundaryGap: true }),
      yAxis: clean ? { ...percentAxis(theme), ...axisName(theme, "% clean", "middle", 40) }
        : { ...valueAxis(theme, { min: 0, max: 10, interval: 2 }), ...axisName(theme, "Score /10") },
      series: clean
        ? rateCiSeries(rows.map((row) => row.map(({ cell, color }) => ({ rate: cell?.cleanRate ?? emptyRate, color }))), false, models, true)
        : intervalSeries(rows.map((row) => row.map(({ cell, color }) => ({
          value: cell?.score.median ?? null, low: cell?.score.ciLow ?? null, high: cell?.score.ciHigh ?? null, color,
        }))), false, models, true),
    };
  }
  const pickReviewer = ({ dataIndex }: { dataIndex: number }) => onopen(reviewers[dataIndex]?.sampleThreadIds ?? []);
  const cssColor = (model: string) => (palette.has(model) ? `var(--series-${palette.get(model)! + 1})` : "var(--text-3)");
</script>

{#snippet pair(layout: string, height: number, left: string, right: string,
  first: (theme: Theme) => EChartsCoreOption, second: (theme: Theme) => EChartsCoreOption, onpick?: typeof pickReviewer)}
  <div class={["grid grid-cols-1", layout]}>
    <EChart label={left} {height} build={first} {onpick} />
    <EChart label={right} {height} build={second} {onpick} />
  </div>
{/snippet}
<div class="grid gap-3">
  <Panel title="Wird Code nach dem Review größer oder kleiner?"
    info={["Box = Q1–Q3 · Whisker = Min/Max", "Farbbalken = Median, Bootstrap-95%-CI", "Rechts: Anteil, Wilson-95%", "Nur Reviews mit gemessenem Folge-Edit"]}>
    {#snippet meta()}
      <span class="num inline-flex items-center gap-1.5"><Swatch color="var(--status-warn)" />wächst</span>
      <span class="num inline-flex items-center gap-1.5"><Swatch color="var(--status-ok)" />schrumpft</span>
      <Hint text="Klick → Forensik" />
      <Badge n={totalN} level="E1" />
    {/snippet}
    {#if reviewers.length}
      {@render pair("lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]", rowHeight, "Netto-LOC nach Review je Reviewer, Boxplot mit 95%-CI",
        "Anteil wachsender und schrumpfender Reviews mit Wilson-CI", netLocChart, directionChart, pickReviewer)}
    {:else}
      <p class="p-6 text-text-3">Keine Reviews mit gemessener Netto-LOC in diesem Filter.</p>
    {/if}
  </Panel>

  <Panel title="Wie zufrieden wird der Reviewer von R1 → R4+?"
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
      {@render pair("lg:grid-cols-2", 260, "Review-Score je Runde und Modell, Median mit 95%-CI",
        "Anteil clean-Urteile je Runde und Modell mit Wilson-CI", (theme) => roundChart(theme, false), (theme) => roundChart(theme, true))}
    {:else}
      <p class="p-6 text-text-3">{overlayModels.length ? "Alle Modelle ausgeblendet." : "Keine Review-Runden in diesem Filter."}</p>
    {/if}
  </Panel>
</div>
