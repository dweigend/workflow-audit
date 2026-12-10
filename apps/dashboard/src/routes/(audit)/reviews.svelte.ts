import type { ChartConfig } from '#lib/components/ui/chart/index.js';
import { barChart } from '#lib/dataviz/frame.js';
import { formatDate, formatNumber, formatPercent } from '#lib/format.js';
import { getLinks } from '../layout.svelte.js';
import type { PageData } from './$types';
import type { Rate } from './payload.js';
import type { ReviewChain } from './reviews.js';

/**
 * Exception to "no UI copy in .ts": LayerChart reads series labels for tooltips and
 * legends from this config and the series definitions, not from markup.
 * Colours come from audit.css (--color-<key>).
 */
const config = {
	clean: { label: 'sauber' },
	closedUnclean: { label: 'unsauber geschlossen' },
	open: { label: 'offen' }
} satisfies ChartConfig;

export const rate = (r: Rate) => ({
	value: formatPercent(r.rate),
	low: formatPercent(r.low),
	high: formatPercent(r.high),
	k: formatNumber(r.k),
	n: formatNumber(r.n)
});

/** Reviews tab (`/`): coverage, CLEAN staircase, scope creep and the longest chains. */
export class ReviewsView {
	readonly #data: () => PageData;
	readonly #links = getLinks();

	constructor(data: () => PageData) {
		this.#data = data;
	}

	get #page() {
		return this.#data();
	}

	readonly config = config;
	empty = $derived(this.#page.coverage.chains === 0);

	coverage = $derived({
		reviews: formatNumber(this.#page.coverage.reviews),
		withVerdict: formatNumber(this.#page.coverage.withVerdict),
		hiddenUnclear: formatNumber(this.#page.coverage.hiddenUnclear),
		chains: formatNumber(this.#page.coverage.chains),
		markerChains: formatNumber(this.#page.coverage.markerChains)
	});

	staircase = $derived(
		barChart({
			data: this.#page.staircase,
			x: 'round',
			stack: true,
			legend: true,
			series: (['clean', 'closedUnclean', 'open'] as const).map((key) => ({
				key,
				label: config[key].label
			}))
		})
	);

	rounds = $derived(
		this.#page.staircase.map((s) => ({
			round: s.round,
			entered: formatNumber(s.entered),
			clean: formatNumber(s.clean),
			closedUnclean: formatNumber(s.closedUnclean),
			open: formatNumber(s.open),
			cumClean: rate(s.cumClean)
		}))
	);

	/** Cumulative clean share after the last round, for the chart's text alternative. */
	finalClean = $derived(this.rounds.at(-1)?.cumClean.value ?? '');

	scopeCreep = $derived(rate(this.#page.scopeCreep.all));

	reviewers = $derived(
		this.#page.scopeCreep.byReviewer.map((r) => ({
			key: r.reviewerKey,
			model: r.model,
			share: rate(r.share),
			sparse: r.sparse
		}))
	);

	chains = $derived(this.#page.chains.map((c) => this.#chain(c)));

	#chain(c: ReviewChain) {
		return {
			id: c.chainId,
			title: c.title,
			project: c.projectName,
			implementer: c.implementerModel,
			reviewer: c.reviewerModel,
			rounds: formatNumber(c.rounds),
			clean: c.clean,
			closedUnclean: c.closedUnclean,
			newBlockers: formatNumber(c.newBlockers),
			started: formatDate(c.startedAtMs),
			flyHref: this.#links.threadHref(c.threadId)
		};
	}
}
