import type { EChartsCoreOption } from "echarts/core";
import { formatPercent, formatTokens, ratio } from "./metrics";
import type { DailyCommits, DailyHarnessMetrics, StartupOverhead } from "./types";

/** Resolved CSS token values; charts read them so they stay in sync with the shell. */
export interface ChartTheme {
  text1: string;
  text2: string;
  text3: string;
  line: string;
  surface: string;
  series: string[];
  crit: string;
}

const plus = "path://M3 0H7V3H10V7H7V10H3V7H0V3H3Z";
const symbols = ["rect", "triangle", "diamond", plus] as const;
const mono = '"JetBrainsMono Nerd Font", "JetBrainsMono Nerd Font Mono", "JetBrainsMono NF", "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace';
/** Startup parts use their own hues so they never read as a harness series. */
const startupColors = ["#7c8cff", "#4fb8c9", "#e0a458"];

/** Marker shape for a harness slot; colors cycle through six series tokens. */
export function seriesShape(slot: number): (typeof symbols)[number] {
  return symbols[slot % symbols.length]!;
}

const seriesColor = (theme: ChartTheme, slot: number) => theme.series[slot % theme.series.length];

function base(theme: ChartTheme): EChartsCoreOption {
  return {
    animation: false,
    textStyle: { fontFamily: mono, color: theme.text2, fontSize: 11 },
    grid: { left: 4, right: 12, top: 30, bottom: 4, containLabel: true },
    tooltip: {
      trigger: "axis",
      backgroundColor: theme.surface,
      borderColor: theme.line,
      borderWidth: 1,
      borderRadius: 0,
      className: "chart-tooltip",
      extraCssText: "box-shadow: none;",
      textStyle: { color: theme.text1, fontFamily: mono, fontSize: 11 },
      axisPointer: { type: "line", lineStyle: { color: theme.text3 } },
    },
    legend: { top: 0, left: 0, icon: "rect", itemWidth: 8, itemHeight: 8, textStyle: { color: theme.text2, fontFamily: mono } },
  };
}

function axis(theme: ChartTheme, format: (v: number) => string) {
  return {
    type: "value",
    axisLabel: { color: theme.text3, formatter: format },
    splitNumber: 3,
    splitLine: { lineStyle: { color: theme.line } },
  };
}

function dayAxis(theme: ChartTheme, days: string[]) {
  return {
    type: "category",
    data: days,
    axisLabel: { color: theme.text3, formatter: (d: string) => d.slice(5) },
    axisLine: { lineStyle: { color: theme.line } },
    axisTick: { show: false },
  };
}

/**
 * One line per harness over UTC calendar days. Color and marker shape follow the
 * harness, not its rank; the header chips act as the legend. Days without a row
 * plot `missing` (0 for volumes, a gap for ratios).
 */
export function harnessLines(
  theme: ChartTheme,
  days: string[],
  harnesses: { name: string; slot: number }[],
  daily: DailyHarnessMetrics[],
  value: (row: DailyHarnessMetrics) => number | null,
  format: (v: number) => string,
  missing: number | null,
): EChartsCoreOption {
  return {
    ...base(theme),
    legend: { show: false },
    grid: { left: 4, right: 12, top: 10, bottom: 4, containLabel: true },
    xAxis: dayAxis(theme, days),
    yAxis: axis(theme, format),
    tooltip: { ...(base(theme).tooltip as object), valueFormatter: (v: number) => format(v) },
    series: harnesses.map(({ name, slot }) => {
      const byDay = new Map(daily.filter((r) => r.harness === name).map((r) => [r.day, value(r)]));
      return {
        name,
        type: "line",
        data: days.map((d) => (byDay.has(d) ? byDay.get(d) : missing)),
        color: seriesColor(theme, slot),
        symbol: seriesShape(slot),
        symbolSize: 7,
        showSymbol: days.length <= 14,
        lineStyle: { width: 1.75 },
        emphasis: { focus: "series" },
      };
    }),
  };
}

export function cacheHitBars(
  theme: ChartTheme,
  harnesses: { name: string; slot: number }[],
  daily: DailyHarnessMetrics[],
): EChartsCoreOption {
  const rows = harnesses.map(({ name, slot }) => {
    const own = daily.filter((r) => r.harness === name);
    const hit = ratio(own.reduce((s, r) => s + r.cacheReadTokens, 0), own.reduce((s, r) => s + r.inputTokens, 0));
    return { value: hit, itemStyle: { color: seriesColor(theme, slot), borderRadius: 0 } };
  });
  return {
    ...base(theme),
    legend: { show: false },
    grid: { left: 4, right: 56, top: 4, bottom: 4, containLabel: true },
    tooltip: { ...(base(theme).tooltip as object), trigger: "item", valueFormatter: (v: number) => formatPercent(v) },
    xAxis: { ...axis(theme, (v) => `${Math.round(v * 100)}%`), max: 1 },
    yAxis: { type: "category", data: harnesses.map((h) => h.name), axisLabel: { color: theme.text1 }, axisTick: { show: false }, inverse: true },
    series: [
      {
        type: "bar",
        name: "cache hit rate",
        data: rows,
        barWidth: 12,
        label: { show: true, position: "right", color: theme.text1, fontFamily: mono, formatter: (p: { value: number }) => formatPercent(p.value) },
      },
    ],
  };
}

export function startupBars(theme: ChartTheme, startup: StartupOverhead[]): EChartsCoreOption {
  const parts = [
    { name: "instructions", pick: (s: StartupOverhead) => s.instructionTokens },
    { name: "skill metadata", pick: (s: StartupOverhead) => s.skillTokens },
    { name: "MCP tool schemas", pick: (s: StartupOverhead) => s.mcpSchemaTokens },
  ];
  const total = (s: StartupOverhead) => s.instructionTokens + s.skillTokens + s.mcpSchemaTokens;
  return {
    ...base(theme),
    grid: { left: 4, right: 96, top: 30, bottom: 4, containLabel: true },
    legend: { ...(base(theme).legend as object), data: ["instructions", "skill metadata", "MCP tool schemas", "budget"] },
    tooltip: { ...(base(theme).tooltip as object), axisPointer: { type: "shadow" }, valueFormatter: (v: number) => `${formatTokens(v)} tok` },
    xAxis: axis(theme, formatTokens),
    yAxis: { type: "category", data: startup.map((s) => s.harness), axisLabel: { color: theme.text1 }, axisTick: { show: false }, inverse: true },
    series: [
      ...parts.map((part, index) => ({
        name: part.name,
        type: "bar",
        stack: "startup",
        barWidth: 12,
        color: startupColors[index],
        itemStyle: { borderColor: theme.surface, borderWidth: 1 },
        data: startup.map(part.pick),
      })),
      {
        name: "budget",
        type: "scatter",
        symbol: "rect",
        color: theme.text1,
        z: 5,
        symbolSize: [3, 20],
        data: startup.map((s) => s.budgetTokens),
      },
      {
        // Label-only series placed past both the bar end and the budget marker so they never collide.
        name: "verdict",
        type: "scatter",
        symbolSize: 0,
        silent: true,
        tooltip: { show: false },
        data: startup.map((s) => Math.max(s.budgetTokens ?? 0, total(s))),
        label: {
          show: true,
          position: "right",
          distance: 8,
          fontFamily: mono,
          color: theme.text2,
          formatter: (p: { dataIndex: number }) => {
            const s = startup[p.dataIndex]!;
            // The audit engine's verdict decides; the token gap is only shown when it agrees.
            const gap = s.budgetTokens === null ? 0 : total(s) - s.budgetTokens;
            if (s.overBudget) return `{crit|over${gap > 0 ? ` +${formatTokens(gap)}` : ""}}`;
            if (s.budgetTokens === null) return `${formatTokens(total(s))} · no budget`;
            return `${formatTokens(Math.max(0, -gap))} left`;
          },
          rich: { crit: { color: theme.crit, fontFamily: mono, fontWeight: 600 } },
        },
      },
    ],
  };
}

export function tokensPerCommitLine(
  theme: ChartTheme,
  days: string[],
  daily: DailyHarnessMetrics[],
  commits: DailyCommits[],
): EChartsCoreOption {
  const commitsByDay = new Map(commits.map((c) => [c.day, c.integratedCommits]));
  const data = days.map((day) => {
    const tokens = daily.filter((r) => r.day === day).reduce((s, r) => s + r.totalTokens, 0);
    const count = commitsByDay.get(day) ?? 0;
    return count > 0 ? Math.round(tokens / count) : null;
  });
  return {
    ...base(theme),
    legend: { show: false },
    grid: { left: 4, right: 12, top: 10, bottom: 4, containLabel: true },
    tooltip: { ...(base(theme).tooltip as object), valueFormatter: (v: number) => `${formatTokens(v)} tok/commit` },
    xAxis: dayAxis(theme, days),
    yAxis: axis(theme, formatTokens),
    series: [{ name: "tokens per integrated commit", type: "line", data, color: theme.text1, symbol: "rect", symbolSize: 7, showSymbol: days.length <= 14, lineStyle: { width: 1.75 }, connectNulls: false }],
  };
}
