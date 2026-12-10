import type { ChartConfig } from '#lib/components/ui/chart/index.js';
import { scatterChart } from '#lib/dataviz/frame.js';
import { formatNumber, formatPercent } from '#lib/format.js';
import { getLinks } from '../../layout.svelte.js';
import { rate } from '../reviews.svelte.js';
import type { PageData } from './$types';

/** Exception to "no UI copy in .ts": LayerChart reads series labels from this config. */
const config = {
	concentrated: { label: 'konzentriert' },
	repeatGrowth: { label: 'wiederholt' },
	other: { label: 'übrige' }
} satisfies ChartConfig;

const loc = (v: number | null) => (v === null ? '–' : formatNumber(v));

/** Dateien tab: two growth signals, one point per session, files that keep growing, coupling. */
export class FilesView {
	readonly #data: () => PageData;
	readonly #links = getLinks();

	constructor(data: () => PageData) {
		this.#data = data;
	}

	get #page() {
		return this.#data();
	}

	readonly config = config;
	empty = $derived(!this.#page.magnets.length && !this.#page.coupling.length);

	#share = $derived(this.#page.coverage.locCoverage);
	locCoverage = $derived(this.#share === null ? '–' : formatPercent(this.#share));
	excluded = $derived(
		Object.fromEntries(
			Object.entries(this.#page.coverage.excluded).map(([k, n]) => [k, formatNumber(n)])
		)
	);
	concentrated = $derived(rate(this.#page.concentrated));
	repeatGrowth = $derived(rate(this.#page.repeatGrowth));
	corroborated = $derived(formatNumber(this.#page.corroborated));

	scatter = $derived.by(() => {
		const points = this.#page.sessions.filter((s) => s.netLoc !== null);
		const kind = (s: (typeof points)[number]) =>
			s.repeatGrowth ? 'repeatGrowth' : s.concentrated ? 'concentrated' : 'other';
		const base = scatterChart({
			data: points,
			x: 'repeatEditShare',
			y: 'netLoc',
			xDomain: [0, 1],
			// `other` first, so the two signals paint on top.
			series: (['other', 'concentrated', 'repeatGrowth'] as const).map((key) => ({
				key,
				label: config[key].label,
				data: points.filter((s) => kind(s) === key)
			}))
		});
		const props = {
			xAxis: { ...base.props.xAxis, format: formatPercent },
			yAxis: { format: formatNumber }
		};
		return { ...base, padding: { ...base.padding, left: 48, right: 16 }, props };
	});

	magnets = $derived(
		this.#page.magnets.map((m) => ({
			...m,
			sessions: formatNumber(m.sessions),
			deepWrites: formatNumber(m.deepWrites),
			deepGrowth: loc(m.deepGrowthLoc),
			net: loc(m.netLoc),
			flyHref: this.#links.threadHref(m.threadId)
		}))
	);

	coupling = $derived(
		this.#page.coupling.map((c) => ({
			...c,
			shared: formatNumber(c.sharedBaskets),
			overlap: formatPercent(c.jaccard)
		}))
	);
}
