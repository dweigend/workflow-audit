import type { EChartsCoreOption } from "echarts/core";
import { formatPercent, formatTokens, ratio } from "./metrics";
import type { DailyCommits, DailyHarnessMetrics, StartupOverhead } from "./types";

/** Resolved CSS token values; charts read them so light and dark stay in sync with the shell. */
export interface ChartTheme {
  text1: string;
  text2: string;
  text3: string;
  line: string;
  surface: string;
  series: string[];
  crit: string;
  dark: boolean;
}

const symbols = ["circle", "rect", "triangle"];
const mono = "JetBrains Mono, ui-monospace, monospace";
/** Startup parts: violet, yellow, magenta from the validated categorical palette (slots 7, 4, 5). */
const startupColors = { light: ["#6a4ce2", "#f2a600", "#ee7fac"], dark: ["#9887ef", "#d28e05", "#e24d8b"] };

function base(theme: ChartTheme): EChartsCoreOption {
  return {
    animation: false,
    textStyle: { fontFamily: mono, color: theme.text2, fontSize: 11 },
    grid: { left: 8, right: 16, top: 36, bottom: 8, containLabel: true },
    tooltip: {
      trigger: "axis",
      backgroundColor: theme.surface,
      borderColor: theme.line,
      textStyle: { color: theme.text1, fontFamily: mono, fontSize: 11 },
      axisPointer: { type: "line", lineStyle: { color: theme.text3 } },
    },
    legend: { top: 0, left: 0, icon: "roundRect", itemWidth: 10, itemHeight: 10, textStyle: { color: theme.text2, fontFamily: mono } },
  };
}

function axis(theme: ChartTheme, format: (v: number) => string) {
  return {
    type: "value",
    axisLabel: { color: theme.text3, formatter: format },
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

/** One line per harness. Color and marker shape follow the harness, not its rank. */
export function harnessLines(
  theme: ChartTheme,
  days: string[],
  harnesses: { name: string; slot: number }[],
  daily: DailyHarnessMetrics[],
  value: (row: DailyHarnessMetrics) => number,
  format: (v: number) => string,
): EChartsCoreOption {
  return {
    ...base(theme),
    xAxis: dayAxis(theme, days),
    yAxis: axis(theme, format),
    tooltip: { ...(base(theme).tooltip as object), valueFormatter: (v: number) => format(v) },
    series: harnesses.map(({ name, slot }) => {
      const byDay = new Map(daily.filter((r) => r.harness === name).map((r) => [r.day, value(r)]));
      return {
        name,
        type: "line",
        data: days.map((d) => byDay.get(d) ?? null),
        color: theme.series[slot],
        symbol: symbols[slot],
        symbolSize: 8,
        showSymbol: days.length <= 14,
        lineStyle: { width: 2 },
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
    return { value: hit, itemStyle: { color: theme.series[slot], borderRadius: [0, 4, 4, 0] } };
  });
  return {
    ...base(theme),
    legend: { show: false },
    grid: { left: 8, right: 56, top: 8, bottom: 8, containLabel: true },
    tooltip: { ...(base(theme).tooltip as object), trigger: "item", valueFormatter: (v: number) => formatPercent(v) },
    xAxis: { ...axis(theme, (v) => `${Math.round(v * 100)}%`), max: 1 },
    yAxis: { type: "category", data: harnesses.map((h) => h.name), axisLabel: { color: theme.text1 }, axisTick: { show: false }, inverse: true },
    series: [
      {
        type: "bar",
        name: "cache hit rate",
        data: rows,
        barWidth: 14,
        label: { show: true, position: "right", color: theme.text1, fontFamily: mono, formatter: (p: { value: number }) => formatPercent(p.value) },
      },
    ],
  };
}

export function startupBars(theme: ChartTheme, startup: StartupOverhead[]): EChartsCoreOption {
  const colors = theme.dark ? startupColors.dark : startupColors.light;
  const parts = [
    { name: "instructions", pick: (s: StartupOverhead) => s.instructionTokens },
    { name: "skill metadata", pick: (s: StartupOverhead) => s.skillTokens },
    { name: "MCP tool schemas", pick: (s: StartupOverhead) => s.mcpSchemaTokens },
  ];
  const total = (s: StartupOverhead) => s.instructionTokens + s.skillTokens + s.mcpSchemaTokens;
  return {
    ...base(theme),
    grid: { left: 8, right: 96, top: 36, bottom: 8, containLabel: true },
    tooltip: { ...(base(theme).tooltip as object), axisPointer: { type: "shadow" }, valueFormatter: (v: number) => `${formatTokens(v)} tok` },
    xAxis: axis(theme, formatTokens),
    yAxis: { type: "category", data: startup.map((s) => s.harness), axisLabel: { color: theme.text1 }, axisTick: { show: false }, inverse: true },
    series: [
      ...parts.map((part, index) => ({
        name: part.name,
        type: "bar",
        stack: "startup",
        barWidth: 14,
        color: colors[index],
        itemStyle: { borderColor: theme.surface, borderWidth: 1 },
        data: startup.map(part.pick),
        ...(index === parts.length - 1
          ? {
              label: {
                show: true,
                position: "right",
                fontFamily: mono,
                formatter: (p: { dataIndex: number }) => {
                  const s = startup[p.dataIndex]!;
                  if (s.budgetTokens === null) return `${formatTokens(total(s))} · no budget`;
                  const over = total(s) - s.budgetTokens;
                  return over > 0 ? `{crit|▲ +${formatTokens(over)} over}` : `✓ ${formatTokens(-over)} left`;
                },
                color: theme.text1,
                rich: { crit: { color: theme.crit, fontFamily: mono, fontWeight: 600 } },
              },
            }
          : {}),
      })),
      {
        name: "budget",
        type: "scatter",
        symbol: "rect",
        symbolSize: [3, 24],
        color: theme.text1,
        z: 5,
        data: startup.map((s) => s.budgetTokens),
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
    grid: { left: 8, right: 16, top: 12, bottom: 8, containLabel: true },
    tooltip: { ...(base(theme).tooltip as object), valueFormatter: (v: number) => `${formatTokens(v)} tok/commit` },
    xAxis: dayAxis(theme, days),
    yAxis: axis(theme, formatTokens),
    series: [{ name: "tokens per integrated commit", type: "line", data, color: theme.text1, symbol: "circle", symbolSize: 8, showSymbol: days.length <= 14, lineStyle: { width: 2 }, connectNulls: false }],
  };
}
