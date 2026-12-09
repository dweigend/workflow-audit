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

export const mono = '"JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace';

export function alpha(hex: string, a: number): string {
  const value = hex.replace("#", "");
  if (value.length !== 6) return hex;
  const n = Number.parseInt(value, 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
}

export function base(theme: Theme, grid: Record<string, number> = {}) {
  return {
    animation: false,
    textStyle: { fontFamily: mono, color: theme.text2, fontSize: 11 },
    grid: { left: 8, right: 16, top: 12, bottom: 8, containLabel: true, ...grid },
    tooltip: {
      backgroundColor: theme.surface1, borderColor: theme.lineStrong, borderWidth: 1, borderRadius: 0,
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

/* ---------- Signed symlog: log-like on both sides of 0, linear inside ±linthresh. ---------- */

export const symlog = (x: number, linthresh = 1) => signedSymlog(x, linthresh);
export const symexp = (y: number, linthresh = 1) => Math.sign(y) * linthresh * Math.expm1(Math.abs(y));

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

/* ---------- Boxplot + bootstrap CI on the median (custom series, any value transform). ---------- */

export interface BoxRow { label: string; box: Boxplot; color: string; key?: string; index?: number }

export function boxCiSeries(rows: BoxRow[], horizontal: boolean, transform: (v: number) => number = (v) => v, name = "box") {
  const data = rows.map((row, index) => {
    const b = row.box;
    const values = [b.min, b.q1, b.median, b.q3, b.max, b.ciLow, b.ciHigh].map((v) => transform(v ?? 0));
    return { value: [row.index ?? index, ...values], key: row.key ?? row.label, color: row.color, raw: b, label: row.label };
  });
  return {
    type: "custom", name, data,
    encode: horizontal ? { x: [1, 2, 3, 4, 5, 6, 7], y: 0 } : { x: 0, y: [1, 2, 3, 4, 5, 6, 7] },
    renderItem: (params: { dataIndex: number }, api: CustomApi) => {
      const cat = api.value(0) as number;
      const pt = (v: number) => api.coord(horizontal ? [v, cat] : [cat, v]);
      const band = api.size(horizontal ? [0, 1] : [1, 0])[horizontal ? 1 : 0]!;
      const color = data[params.dataIndex]!.color;
      const [min, q1, med, q3, max, ciLo, ciHi] = [1, 2, 3, 4, 5, 6, 7].map((i) => pt(api.value(i) as number));
      const at = (p: number[]) => (horizontal ? p[0]! : p[1]!);
      const center = horizontal ? min![1]! : min![0]!;
      const span = (a: number[], b: number[], thick: number) => {
        const lo = Math.min(at(a!), at(b!));
        const len = Math.abs(at(a!) - at(b!));
        return horizontal ? { x: lo, y: center - thick / 2, width: Math.max(len, 1), height: thick }
          : { x: center - thick / 2, y: lo, width: thick, height: Math.max(len, 1) };
      };
      const line = (v: number[], half: number) => horizontal
        ? { x1: at(v!), y1: center - half, x2: at(v!), y2: center + half }
        : { x1: center - half, y1: at(v!), x2: center + half, y2: at(v!) };
      const boxThick = Math.min(band * 0.56, 22);
      const ciThick = Math.max(3, boxThick * 0.32);
      const whisker = horizontal ? { x1: at(min!), y1: center, x2: at(max!), y2: center }
        : { x1: center, y1: at(min!), x2: center, y2: at(max!) };
      return {
        type: "group",
        children: [
          { type: "line", shape: whisker, style: { stroke: alpha(color, 0.55), lineWidth: 1 } },
          { type: "line", shape: line(min!, boxThick / 4), style: { stroke: alpha(color, 0.55), lineWidth: 1 } },
          { type: "line", shape: line(max!, boxThick / 4), style: { stroke: alpha(color, 0.55), lineWidth: 1 } },
          { type: "rect", shape: span(q1!, q3!, boxThick), style: { fill: alpha(color, 0.14), stroke: alpha(color, 0.8), lineWidth: 1 } },
          { type: "rect", shape: span(ciLo!, ciHi!, ciThick), style: { fill: color } },
          { type: "line", shape: line(med!, boxThick / 2), style: { stroke: "#eceef1", lineWidth: 2 } },
        ],
      };
    },
  };
}

/* ---------- Point + interval per category, several series side by side (optionally connected). ---------- */

export interface IntervalRow { value: number | null; low: number | null; high: number | null; color: string }

export function intervalSeries(rows: IntervalRow[][], horizontal: boolean, names: string[], connect = false) {
  const step = names.length < 2 ? 0 : Math.min(0.32, 0.6 / (names.length - 1));
  return names.map((name, slot) => {
    const data = rows.map((row, index) => {
      const r = row[slot]!;
      const next = rows[index + 1]?.[slot]?.value ?? null;
      return { value: [index, r.value ?? 0, r.low ?? r.value ?? 0, r.high ?? r.value ?? 0, next ?? Number.NaN], color: r.color, empty: r.value == null };
    });
    const offset = (slot - (names.length - 1) / 2) * step;
    return {
      type: "custom", name, data,
      encode: horizontal ? { x: [1, 2, 3], y: 0 } : { x: 0, y: [1, 2, 3] },
      renderItem: (params: { dataIndex: number }, api: CustomApi) => {
        const item = data[params.dataIndex]!;
        if (item.empty) return { type: "group", children: [] };
        const band = api.size(horizontal ? [0, 1] : [1, 0])[horizontal ? 1 : 0]!;
        const cat = api.value(0) as number;
        const pt = (v: number, at = cat) => api.coord(horizontal ? [v, at] : [at, v]);
        const shift = offset * band;
        const [p, lo, hi] = [1, 2, 3].map((i) => pt(api.value(i) as number));
        const cap = Math.min(band * 0.12, 5);
        const c = horizontal ? p![1]! + shift : p![0]! + shift;
        const seg = (a: number[], b: number[]) => horizontal ? { x1: a[0]!, y1: c, x2: b[0]!, y2: c } : { x1: c, y1: a[1]!, x2: c, y2: b[1]! };
        const capAt = (a: number[]) => horizontal ? { x1: a[0]!, y1: c - cap, x2: a[0]!, y2: c + cap } : { x1: c - cap, y1: a[1]!, x2: c + cap, y2: a[1]! };
        const size = 7;
        const center = horizontal ? [p![0]!, c] : [c, p![1]!];
        const next = api.value(4) as number;
        const link = connect && !horizontal && Number.isFinite(next)
          ? [{ type: "line", silent: true, shape: { x1: center[0]!, y1: center[1]!, x2: pt(next, cat + 1)[0]! + shift, y2: pt(next, cat + 1)[1]! }, style: { stroke: alpha(item.color, 0.7), lineWidth: 1.5 } }]
          : [];
        return {
          type: "group",
          children: [
            ...link,
            { type: "line", shape: seg(lo!, hi!), style: { stroke: item.color, lineWidth: 1.5 } },
            { type: "line", shape: capAt(lo!), style: { stroke: item.color, lineWidth: 1.5 } },
            { type: "line", shape: capAt(hi!), style: { stroke: item.color, lineWidth: 1.5 } },
            { type: "rect", shape: { x: center[0]! - size / 2, y: center[1]! - size / 2, width: size, height: size }, style: { fill: item.color, stroke: "#0b0c0e", lineWidth: 1 } },
          ],
        };
      },
    };
  });
}

/* ---------- Rate point + Wilson-95%-CI interval (values in %). ---------- */

export interface RateRow { rate: Rate; color: string; label: string }

export function rateCiSeries(rows: RateRow[][], horizontal: boolean, names: string[], connect = false) {
  const pct = (v: number | null) => (v == null ? null : v * 100);
  return intervalSeries(rows.map((row) => row.map(({ rate, color }) =>
    ({ value: pct(rate.rate), low: pct(rate.ciLow), high: pct(rate.ciHigh), color }))), horizontal, names, connect);
}

export interface CustomApi {
  value: (dim: number) => number | string;
  coord: (data: (number | string)[]) => number[];
  size: (data: number[]) => number[];
}

/** Every tooltip is HTML; labels come from trace data and must never reach it unescaped. */
export const esc = (value: unknown) => String(value ?? "").replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

export function boxTooltip(label: string, b: Boxplot, fmt: (v: number | null) => string, evidence = "E1") {
  return `<b>${esc(label)}</b> · n=${b.n} · ${evidence}<br/>Median ${esc(fmt(b.median))} <span style="opacity:.7">95%-CI [${esc(fmt(b.ciLow))} – ${esc(fmt(b.ciHigh))}]</span><br/>Q1–Q3 ${esc(fmt(b.q1))} – ${esc(fmt(b.q3))}<br/>Min/Max ${esc(fmt(b.min))} / ${esc(fmt(b.max))}`;
}

export function rateTooltip(label: string, r: Rate) {
  if (r.rate == null) return `<b>${esc(label)}</b> · n=0`;
  return `<b>${esc(label)}</b> ${(r.rate * 100).toFixed(1)}% <span style="opacity:.7">Wilson-95% [${((r.ciLow ?? 0) * 100).toFixed(1)}–${((r.ciHigh ?? 0) * 100).toFixed(1)}]</span><br/>${r.k}/${r.n}`;
}
