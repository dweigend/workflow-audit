import type { Boxplot, Rate } from "#lib/insights-types.ts";
import { signedSymlog } from "#lib/stats.ts";

/** Resolved CSS tokens so ECharts matches the shell in both renderers. */
export interface Theme {
  text1: string; text2: string; text3: string; line: string; lineStrong: string; surface0: string; surface1: string;
  series: string[]; ok: string; warn: string; crit: string; select: string;
}

export function readTheme(): Theme {
  const css = getComputedStyle(document.documentElement);
  const v = (name: string) => css.getPropertyValue(name).trim();
  return {
    text1: v("--text-1"), text2: v("--text-2"), text3: v("--text-3"), line: v("--line"), lineStrong: v("--line-strong"),
    surface0: v("--surface-0"), surface1: v("--surface-1"), series: [1, 2, 3, 4, 5, 6].map((slot) => v(`--series-${slot}`)),
    ok: v("--status-ok"), warn: v("--status-warn"), crit: v("--status-crit"), select: v("--select"),
  };
}

const mono = '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace';

export function alpha(hex: string, a: number): string {
  const value = hex.replace("#", "");
  if (value.length !== 6) return hex;
  const n = Number.parseInt(value, 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
}

export function base(theme: Theme, grid: Record<string, number> = {}, formatter?: (item: never) => string) {
  return {
    animation: false,
    textStyle: { fontFamily: mono, color: theme.text2, fontSize: 11 },
    grid: { left: 8, right: 16, top: 12, bottom: 8, containLabel: true, ...grid },
    tooltip: {
      backgroundColor: theme.surface1, borderColor: theme.lineStrong, borderWidth: 1, borderRadius: 0,
      ...(formatter && { trigger: "item", formatter }),
      className: "chart-tooltip", extraCssText: "box-shadow:none;", padding: [6, 8],
      textStyle: { color: theme.text1, fontFamily: mono, fontSize: 11 },
    },
  };
}

export function axisName(theme: Theme, name: string, location: "middle" | "end" = "middle", gap = 26) {
  return { name, nameLocation: location, nameGap: gap, nameTextStyle: { color: theme.text2, fontFamily: mono, fontSize: 11 } };
}

export function categoryAxis(theme: Theme, data: string[], extra: Record<string, unknown> = {}) {
  return {
    type: "category", data, inverse: true,
    axisLine: { lineStyle: { color: theme.line } }, axisTick: { show: false },
    axisLabel: { color: theme.text2, fontFamily: mono, fontSize: 11 },
    ...extra,
  };
}

export function valueAxis(theme: Theme, extra: Record<string, unknown> = {}) {
  return {
    type: "value", splitNumber: 4,
    axisLine: { show: false }, axisTick: { show: false },
    splitLine: { lineStyle: { color: theme.line } },
    axisLabel: { color: theme.text3, fontFamily: mono, fontSize: 10.5 },
    ...extra,
  };
}

export function percentAxis(theme: Theme) {
  return valueAxis(theme, { min: 0, max: 100, axisLabel: { color: theme.text3, fontSize: 10.5, formatter: "{value}%" } });
}

export function referenceLine(color: string, data: object[], label: object = { show: false }) {
  return { type: "line", data: [], markLine: { silent: true, symbol: "none", data, label, lineStyle: { color, type: "solid", width: 1 } } };
}

/* ---------- Signed symlog: log-like on both sides of 0, linear inside ±linthresh. ---------- */

export const symlog = (x: number, linthresh = 1) => signedSymlog(x, linthresh);
const symexp = (y: number, linthresh = 1) => Math.sign(y) * linthresh * Math.expm1(Math.abs(y));

export function symlogAxis(theme: Theme, low: number, high: number, linthresh = 1, format: (v: number) => string = String) {
  const ticks = [0];
  const reach = Math.max(Math.abs(low), Math.abs(high)) * 1.05;
  // Sparse ranges get a 1-2-5 ladder; wide ranges keep one tick per decade.
  const steps = Math.log10(Math.max(reach / linthresh, 1)) <= 2.5 ? [1, 2, 5] : [1];
  for (let p = Math.floor(Math.log10(linthresh)); p <= 10; p++) {
    for (const step of steps) {
      const v = step * 10 ** p;
      if (v >= linthresh && v <= reach) ticks.push(v, -v);
    }
  }
  const visible = ticks.filter((v) => v >= Math.min(low, 0) && v <= Math.max(high, 0)).sort((a, b) => a - b);
  const pad = 0.06 * (symlog(high, linthresh) - symlog(low, linthresh) || 1);
  return valueAxis(theme, {
    min: symlog(Math.min(low, 0), linthresh) - (low < 0 ? pad : 0),
    max: symlog(Math.max(high, 0), linthresh) + pad,
    axisLabel: {
      color: theme.text3, fontFamily: mono, fontSize: 10.5, hideOverlap: true,
      customValues: visible.map((v) => symlog(v, linthresh)),
      formatter: (y: number) => format(Math.round(symexp(y, linthresh))),
    },
    axisTick: { show: false },
    splitLine: { lineStyle: { color: theme.line } },
  });
}

export function boxChart(
  theme: Theme, rows: { label: string; box: Boxplot; color: string }[], xAxis: object,
  transform: (v: number) => number, format: (v: number | null) => string, width?: number,
) {
  return {
    ...base(theme, { bottom: 30 }, ({ dataIndex }: { dataIndex: number }) => {
      const row = rows[dataIndex];
      return row ? boxTooltip(row.label, row.box, format) : "";
    }),
    xAxis,
    yAxis: categoryAxis(theme, rows.map(({ label, box }) => `${label}  n=${box.n}`),
      width ? { axisLabel: { color: theme.text2, fontSize: 11, width, overflow: "truncate" } } : {}),
    series: boxCiSeries(rows, transform),
  };
}

interface BoxRow { box: Boxplot; color: string }

function boxCiSeries(rows: BoxRow[], transform: (v: number) => number) {
  return [
    { type: "boxplot", boxWidth: ["56%", 22], emphasis: { disabled: true }, data: rows.map(({ box, color }) => ({
      value: [box.min, box.q1, box.median, box.q3, box.max].map((v) => transform(v ?? 0)),
      itemStyle: { color: alpha(color, 0.14), borderColor: alpha(color, 0.8) },
    })) },
    {
      // Keep the overlay in box order so the full interval shares its row tooltip and click target.
      type: "custom", z: 3, encode: { x: [1, 2, 3], y: 0 },
      data: rows.map(({ box }, i) => [i, ...[box.ciLow, box.ciHigh, box.median].map((v) => transform(v ?? 0))]),
      renderItem: ({ dataIndex }: { dataIndex: number }, api: CustomApi) => {
        const row = api.value(0);
        const [low, high, median] = [1, 2, 3].map((i) => api.coord([api.value(i), row]));
        const [x, y] = median!;
        const box = Math.min(api.size([0, 1])[1]! * 0.56, 22);
        const height = Math.max(3, box * 0.32);
        return { type: "group", children: [
          { type: "rect", shape: { x: low![0], y: y! - height / 2, width: Math.max(1, high![0]! - low![0]!), height }, style: { fill: rows[dataIndex]!.color } },
          { type: "line", shape: { x1: x, y1: y! - box / 2, x2: x, y2: y! + box / 2 }, style: { stroke: "#eceef1", lineWidth: 2 } },
        ] };
      },
    },
  ];
}

interface IntervalRow { value: number | null; low: number | null; high: number | null; color: string }

export function intervalSeries(rows: IntervalRow[][], horizontal: boolean, names: string[], connect = false) {
  const spacing = names.length < 2 ? 0 : Math.min(0.32, 0.6 / (names.length - 1));
  const orient = (category: number, value: number) => horizontal ? [value, category] : [category, value];
  return names.map((name, slot) => {
    const cells = rows.map((row) => {
      const { value, low, high, color } = row[slot]!;
      const mid = value ?? 0;
      return { value, range: [low ?? mid, high ?? mid] as const, color };
    });
    const offset = (slot - (names.length - 1) / 2) * spacing;
    return {
      type: "custom", name, encode: horizontal ? { x: [1, 2, 3], y: 0 } : { x: 0, y: [1, 2, 3] },
      data: cells.map(({ value, range }, index) => [index, value ?? 0, ...range]),
      renderItem: ({ dataIndex }: { dataIndex: number }, api: CustomApi) => {
        const { value, range: [low, high], color } = cells[dataIndex]!;
        if (value == null) return;
        const band = api.size(orient(1, 0))[horizontal ? 1 : 0]!;
        const point = (v: number, category = dataIndex, shift = 0) => {
          const pixel = api.coord(orient(category, v));
          pixel[horizontal ? 1 : 0]! += offset * band + shift;
          return pixel;
        };
        const line = ([x1, y1]: number[], [x2, y2]: number[], linked = false) => ({
          type: "line", shape: { x1, y1, x2, y2 }, silent: linked,
          style: { stroke: linked ? alpha(color, 0.7) : color, lineWidth: 1.5 },
        });
        const cap = Math.min(band * 0.12, 5);
        const [x, y] = point(value);
        const next = cells[dataIndex + 1]?.value;
        const children = [
          line(point(low), point(high)),
          ...[low, high].map((v) => line(point(v, dataIndex, -cap), point(v, dataIndex, cap))),
          { type: "rect", shape: { x: x! - 3.5, y: y! - 3.5, width: 7, height: 7 }, style: { fill: color, stroke: "#0b0c0e", lineWidth: 1 } },
        ];
        if (connect && !horizontal && typeof next === "number" && Number.isFinite(next)) children.unshift(line([x!, y!], point(next, dataIndex + 1), true));
        return { type: "group", children };
      },
    };
  });
}

export function rateCiSeries(rows: { rate: Rate; color: string }[][], horizontal: boolean, names: string[], connect = false) {
  const percent = (v: number | null) => v == null ? null : v * 100;
  return intervalSeries(rows.map((row) => row.map(({ rate, color }) =>
    ({ value: percent(rate.rate), low: percent(rate.ciLow), high: percent(rate.ciHigh), color }))), horizontal, names, connect);
}

export interface CustomApi {
  value: (dim: number) => number | string;
  coord: (data: (number | string)[]) => number[];
  size: (data: number[]) => number[];
}

/** Every tooltip is HTML; labels come from trace data and must never reach it unescaped. */
export const esc = (value: unknown) => String(value ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

export function boxTooltip(label: string, b: Boxplot, fmt: (v: number | null) => string) {
  return `<b>${esc(label)}</b> · n=${b.n} · E1<br/>Median ${esc(fmt(b.median))} <span style="opacity:.7">95%-CI [${esc(fmt(b.ciLow))} – ${esc(fmt(b.ciHigh))}]</span><br/>Q1–Q3 ${esc(fmt(b.q1))} – ${esc(fmt(b.q3))}<br/>Min/Max ${esc(fmt(b.min))} / ${esc(fmt(b.max))}`;
}

export function rateTooltip(label: string, r: Rate) {
  if (r.rate == null) return `<b>${esc(label)}</b> · n=0`;
  return `<b>${esc(label)}</b> ${(r.rate * 100).toFixed(1)}% <span style="opacity:.7">Wilson-95% [${((r.ciLow ?? 0) * 100).toFixed(1)}–${((r.ciHigh ?? 0) * 100).toFixed(1)}]</span><br/>${r.k}/${r.n}`;
}
