import type { ChartConfig } from '#lib/components/ui/chart/index.js';
import { barChart } from '#lib/dataviz/frame.js';
import { formatDecimal, formatNumber, rate } from '#lib/format.js';
import type { PageData } from './$types';
import type { DriverKey } from './compare.js';

/** Exception to "no UI copy in .ts": LayerChart reads series labels from this config. */
const config = { value: { label: 'Spearman ρ' } } satisfies ChartConfig;

const decimal = (v: number | null) => (v === null ? '–' : formatDecimal(v));

/** Vergleiche tab: drivers ranked by rank correlation, models against expectation, dyads. */
export class CompareView {
	readonly #data: () => PageData;

	constructor(data: () => PageData) {
		this.#data = data;
	}

	get #page() {
		return this.#data();
	}

	readonly config = config;
	empty = $derived(!this.#page.models.length && !this.#page.dyads.length);

	coverage = $derived({
		threads: formatNumber(this.#page.coverage.threads),
		chains: formatNumber(this.#page.coverage.chains)
	});

	/** Strongest positive correlation first, unmeasured last; `is` lets the page name the row. */
	drivers = $derived(
		Object.entries(this.#page.drivers)
			.sort(([, a], [, b]) => (b.rho ?? -Infinity) - (a.rho ?? -Infinity))
			.map(([key, d], i) => ({
				...d,
				key,
				is: { [key]: true } as Partial<Record<DriverKey, true>>,
				rank: String(i + 1),
				value: d.rho,
				rho: decimal(d.rho),
				low: decimal(d.low),
				high: decimal(d.high),
				n: formatNumber(d.n)
			}))
	);

	/** One bar per measured driver; the x labels are the table's ranks. */
	chart = $derived.by(() => {
		const base = barChart({
			data: this.drivers.filter((d) => d.value !== null),
			x: 'rank',
			series: [{ key: 'value', label: config.value.label }]
		});
		return {
			...base,
			padding: { ...base.padding, left: 48 },
			props: { ...base.props, yAxis: { format: formatDecimal } }
		};
	});

	models = $derived(
		this.#page.models.map((m) => ({
			...m,
			threads: formatNumber(m.threads),
			observed: formatNumber(m.observed),
			expected: formatDecimal(m.expected),
			ratio: decimal(m.ratio),
			low: decimal(m.low),
			high: decimal(m.high)
		}))
	);

	dyads = $derived(
		this.#page.dyads.map((d) => ({
			...d,
			chains: formatNumber(d.chains),
			clean: rate(d.cleanByR2),
			medianRounds: formatDecimal(d.medianRounds)
		}))
	);
}
