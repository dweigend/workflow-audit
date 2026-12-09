<script lang="ts">
  import type { InsightsData, ReviewRound } from "#lib/insights-types.ts";
  import {
    alpha, axisName, base, boxCiSeries, boxTooltip, categoryAxis, rateCiSeries, rateTooltip, symlog, symlogAxis, valueAxis,
    type Theme,
  } from "#lib/insights/chart-kit.ts";
  import { modelName, pct, pctRange, signed } from "#lib/insights/format.ts";
  import Badge from "./Badge.svelte";
  import EChart from "./EChart.svelte";
  import Panel from "./Panel.svelte";

  interface Props { data: InsightsData["v1ReviewImpact"]; onopen: (threadIds: string[]) => void }
  let { data, onopen }: Props = $props();

  const roundOrder: ReviewRound[] = ["R1", "R2", "R3", "R4+"];
  const reviewers = $derived(data.reviewers.filter((r) => r.netLoc.n > 0));
  const colorOf = (theme: Theme, index: number) => theme.series[index % theme.series.length]!;
  const totalN = $derived(reviewers.reduce((sum, r) => sum + r.netLoc.n, 0));

  const roundReviewers = $derived([...new Set(data.rounds.map((r) => r.reviewerModel))]
    .map((model) => ({ model, n: data.rounds.filter((r) => r.reviewerModel === model).reduce((s, r) => s + r.score.n + r.cleanRate.n, 0) }))
    .filter((r) => r.n > 0).sort((a, b) => b.n - a.n));
  let pickedReviewer = $state<string | null>(null);
  const reviewer = $derived(pickedReviewer && roundReviewers.some((r) => r.model === pickedReviewer) ? pickedReviewer : roundReviewers[0]?.model ?? null);
  const rounds = $derived(roundOrder.map((round) => data.rounds.find((r) => r.reviewerModel === reviewer && r.round === round)
    ?? { reviewerModel: reviewer ?? "", round, score: { n: 0, min: null, q1: null, median: null, ciLow: null, ciHigh: null, q3: null, max: null, mean: null }, cleanRate: { k: 0, n: 0, rate: null, ciLow: null, ciHigh: null }, otherReviews: 0, evidenceLevel: "E1" as const }));
  const rowHeight = $derived(Math.max(160, reviewers.length * 30 + 56));

  function netLocChart(theme: Theme) {
    const lows = reviewers.map((r) => r.netLoc.min ?? 0);
    const highs = reviewers.map((r) => r.netLoc.max ?? 0);
    const rows = reviewers.map((r, i) => ({ label: modelName(r.reviewerModel), box: r.netLoc, color: colorOf(theme, i) }));
    return {
      ...base(theme, { bottom: 30 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number }) => boxTooltip(rows[p.dataIndex]!.label, rows[p.dataIndex]!.box, signed) },
      yAxis: categoryAxis(theme, reviewers.map((r) => `${modelName(r.reviewerModel)}  n=${r.netLoc.n}`)),
      xAxis: { ...symlogAxis(theme, Math.min(...lows), Math.max(...highs), 10, signed), ...axisName(theme, "← schrumpft  |  Netto-LOC nach Review (signed symlog)  |  wächst →") },
      series: [
        boxCiSeries(rows, true, (v) => symlog(v, 10)),
        { type: "line", data: [], markLine: { silent: true, symbol: "none", label: { show: false }, data: [{ xAxis: 0 }], lineStyle: { color: theme.text2, type: "solid", width: 1 } } },
      ],
    };
  }

  function directionChart(theme: Theme) {
    const rows = reviewers.map((r) => [
      { rate: r.pctGrew, color: theme.series[1]!, label: "↑ wächst" },
      { rate: r.pctShrank, color: theme.series[2]!, label: "↓ schrumpft" },
    ]);
    return {
      ...base(theme, { bottom: 30, left: 4 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number; seriesIndex: number }) => rateTooltip(`${modelName(reviewers[p.dataIndex]!.reviewerModel)} · ${rows[p.dataIndex]![p.seriesIndex]!.label}`, rows[p.dataIndex]![p.seriesIndex]!.rate) },
      yAxis: categoryAxis(theme, reviewers.map(() => ""), { axisLabel: { show: false } }),
      xAxis: { ...valueAxis(theme, { min: 0, max: 100, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: "{value}%" } }), ...axisName(theme, "% ↑ wächst  ·  % ↓ schrumpft (Wilson-95%)") },
      series: rateCiSeries(rows, true, ["% ↑", "% ↓"]),
    };
  }

  function scoreChart(theme: Theme) {
    const valid = rounds.map((r, index) => ({ label: r.round, box: r.score, color: theme.series[0]!, index })).filter((r) => r.box.n > 0);
    return {
      ...base(theme, { bottom: 34, left: 30 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number }) => boxTooltip(valid[p.dataIndex]!.label, valid[p.dataIndex]!.box, (v) => (v == null ? "—" : `${v.toFixed(1)}/10`)) },
      xAxis: { ...categoryAxis(theme, rounds.map((r) => `${r.round}\nn=${r.score.n}`), { inverse: false }), ...axisName(theme, "Review-Runde", "middle", 34) },
      yAxis: { ...valueAxis(theme, { min: 0, max: 10, interval: 2 }), ...axisName(theme, "Score X/10", "middle", 26) },
      series: [boxCiSeries(valid, false)],
    };
  }

  function cleanChart(theme: Theme) {
    const color = theme.ok;
    const rate = rounds.map((r) => (r.cleanRate.rate == null ? null : r.cleanRate.rate * 100));
    const low = rounds.map((r) => (r.cleanRate.ciLow == null ? null : r.cleanRate.ciLow * 100));
    const width = rounds.map((r) => (r.cleanRate.ciLow == null ? null : (r.cleanRate.ciHigh! - r.cleanRate.ciLow) * 100));
    return {
      ...base(theme, { bottom: 34, left: 30 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number }) => `${rateTooltip(`${rounds[p.dataIndex]!.round} · % CLEAN`, rounds[p.dataIndex]!.cleanRate)}<br/>decided ${rounds[p.dataIndex]!.cleanRate.n} · other ${rounds[p.dataIndex]!.otherReviews}` },
      xAxis: { ...categoryAxis(theme, rounds.map((r) => `${r.round}\n${r.cleanRate.n}/${r.cleanRate.n + r.otherReviews} decided`), { inverse: false, boundaryGap: true }), ...axisName(theme, "Review-Runde", "middle", 34) },
      yAxis: { ...valueAxis(theme, { min: 0, max: 100, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: "{value}%" } }), ...axisName(theme, "% CLEAN (decided)", "middle", 40) },
      series: [
        { type: "line", stack: "ci", data: low, symbol: "none", lineStyle: { opacity: 0 }, silent: true, connectNulls: false },
        { type: "line", stack: "ci", data: width, symbol: "none", lineStyle: { opacity: 0 }, areaStyle: { color: alpha(color, 0.16) }, silent: true },
        ...rateCiSeries(rounds.map((r) => [{ rate: r.cleanRate, color, label: "% CLEAN" }]), false, ["% CLEAN"]),
        { type: "line", data: rate, symbol: "none", lineStyle: { color, width: 1.5 }, silent: true },
      ],
    };
  }
</script>

<div class="grid gap-3 xl:grid-cols-12">
  <Panel title="Wird Code nach dem Review größer oder kleiner?" class="xl:col-span-12"
    note="Box = Q1–Q3, Whisker = Min/Max, farbiger Balken = Bootstrap-95%-CI des Medians, weiße Linie = Median. Bedingt auf Reviews mit gemessenem Folge-Edit (Reviews ohne Netto-LOC-Messung fehlen). Klick auf einen Reviewer öffnet Beispiel-Threads in der Forensik.">
    {#snippet meta()}<span class="num">Δ Netto-LOC des Parent-Threads nach der Review-Runde</span><Badge n={totalN} level="E1" />{/snippet}
    {#if reviewers.length}
      <div class="grid grid-cols-1 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
        <EChart label="Netto-LOC nach Review je Reviewer, Boxplot mit 95%-CI" height={rowHeight} build={netLocChart} onpick={(p) => onopen(reviewers[p.dataIndex]?.sampleThreadIds ?? [])} />
        <EChart label="Anteil wachsender und schrumpfender Reviews mit Wilson-CI" height={rowHeight} build={directionChart} onpick={(p) => onopen(reviewers[p.dataIndex]?.sampleThreadIds ?? [])} />
      </div>
      <div class="flex flex-wrap gap-x-4 gap-y-1 px-2 pt-1 text-[11px] text-text-3">
        {#each reviewers.slice(0, 6) as r (r.reviewerModel)}
          <button class="num hover:text-text-1" onclick={() => onopen(r.sampleThreadIds)} title="Beispiele in der Forensik öffnen">
            {modelName(r.reviewerModel)} <span class="text-text-2">↑{pct(r.pctGrew.rate)}</span> {pctRange(r.pctGrew.ciLow, r.pctGrew.ciHigh)} · <span class="text-text-2">↓{pct(r.pctShrank.rate)}</span>
          </button>
        {/each}
      </div>
    {:else}
      <p class="p-6 text-text-3">Keine Reviews mit gemessener Netto-LOC in diesem Filter.</p>
    {/if}
  </Panel>

  <Panel title="Wie zufrieden wird der Reviewer von R1 → R4+?" class="xl:col-span-12">
    {#snippet meta()}
      <label class="flex items-center gap-1.5">Reviewer
        <select class="num h-6 border border-line bg-surface-0 px-1 text-[11.5px] text-text-1" value={reviewer} onchange={(e) => (pickedReviewer = e.currentTarget.value)}>
          {#each roundReviewers as r (r.model)}<option value={r.model}>{modelName(r.model)}</option>{/each}
        </select>
      </label>
      <Badge n={rounds.reduce((s, r) => s + r.cleanRate.n + r.otherReviews, 0)} level="E1" />
    {/snippet}
    {#if reviewer}
      <div class="grid grid-cols-1 lg:grid-cols-2">
        <EChart label="Review-Score je Runde, Boxplot mit 95%-CI" height={250} build={scoreChart} onpick={() => onopen(reviewers.find((r) => r.reviewerModel === reviewer)?.sampleThreadIds ?? [])} />
        <EChart label="Anteil CLEAN-Urteile je Runde mit Wilson-CI" height={250} build={cleanChart} />
      </div>
      <table class="num mx-2 mt-1 self-start text-[11px] text-text-3">
        <thead><tr><th class="pr-4 text-left font-normal">Runde</th>{#each rounds as r (r.round)}<th class="w-28 text-right font-normal text-text-2">{r.round}</th>{/each}</tr></thead>
        <tbody>
          <tr><td class="pr-4">% CLEAN [95%]</td>{#each rounds as r (r.round)}<td class="text-right text-text-1">{pct(r.cleanRate.rate)} <span class="text-text-3">{pctRange(r.cleanRate.ciLow, r.cleanRate.ciHigh)}</span></td>{/each}</tr>
          <tr><td class="pr-4">decided / other</td>{#each rounds as r (r.round)}<td class="text-right">{r.cleanRate.n} / {r.otherReviews}</td>{/each}</tr>
        </tbody>
      </table>
    {:else}
      <p class="p-6 text-text-3">Keine Review-Runden in diesem Filter.</p>
    {/if}
  </Panel>
</div>
