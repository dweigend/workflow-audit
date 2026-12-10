/**
 * Shared chart presentation for LayerChart inside shadcn's Chart.Container.
 * Holds only the geometry SVG needs as props (CSS cannot reach it). Colours stay in
 * the stylesheet: every series paints with `var(--color-<key>)`, which the app's CSS
 * maps to a theme token, e.g. `[data-slot='chart'] { --color-requests: var(--chart-1); }`.
 */
import { scaleBand } from 'd3-scale';

export interface Series<K extends string = string> {
	key: K;
	label: string;
}

/** String field names of a data row: the accessors LayerChart takes for `x`, `y` and series. */
export type Field<T> = Extract<keyof T, string>;

/** Room for three-digit y labels at 12 px; x labels sit below the baseline. */
const frame = { top: 8, right: 8, bottom: 28, left: 36 };
const legendFrame = { ...frame, bottom: 64 };
const axis = { tickLength: 10 };
/** SVG bars ignore CSS border-radius, so square them here. */
const squareBars = { radius: 0, rounded: 'none' as const };

const paint = <K extends string>(series: Series<K>[]) =>
	series.map((s) => ({ ...s, color: `var(--color-${s.key})` }));

/** Area over `x`; `formatX` receives the row's own `x` value (e.g. a Date). */
export function areaChart<T, X extends Field<T>>(o: {
	data: T[];
	x: X;
	y: Field<T>;
	series: Series<Field<T>>[];
	formatX?: (value: T[X]) => string;
}) {
	return {
		data: o.data,
		x: o.x,
		y: o.y,
		padding: frame,
		props: { xAxis: { ...axis, format: o.formatX } },
		series: paint(o.series)
	};
}

/** Bars per `x`; every series key is a numeric field of the row. */
export function barChart<T>(o: {
	data: T[];
	x: Field<T>;
	series: Series<Field<T>>[];
	stack?: boolean;
	legend?: boolean;
}) {
	return {
		data: o.data,
		x: o.x,
		xScale: scaleBand().padding(0.3),
		padding: o.legend ? legendFrame : frame,
		props: { bars: squareBars, xAxis: axis },
		seriesLayout: o.stack ? ('stack' as const) : ('overlap' as const),
		series: paint(o.series)
	};
}

/** Points of `x` against `y`; each series brings its own subset of rows. */
export function scatterChart<T>(o: {
	data: T[];
	x: Field<T>;
	y: Field<T>;
	xDomain: [number, number];
	series: (Series & { data: T[] })[];
}) {
	return {
		data: o.data,
		x: o.x,
		y: o.y,
		xDomain: o.xDomain,
		padding: legendFrame,
		props: { xAxis: axis },
		series: paint(o.series)
	};
}
