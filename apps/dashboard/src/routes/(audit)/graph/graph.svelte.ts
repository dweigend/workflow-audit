import { stratify } from 'd3-hierarchy';
import type { ChartConfig } from '#lib/components/ui/chart/index.js';
import { formatDate, formatNumber } from '#lib/format.js';
import { getLinks } from '../../layout.svelte.js';
import type { PageData } from './$types';
import type { GraphNode } from './graph.js';

// chart-label copy exception: LayerChart reads series labels from this config.
const config = { nodes: { label: 'Knoten' } } satisfies ChartConfig;

/** SVG text does not wrap or clip: longer titles would leave the canvas on phones. */
const short = (title: string) => (title.length > 14 ? `${title.slice(0, 13)}…` : title);

/** Graph tab: the delegation tree of one root (`?root=`) and the largest roots. */
export class GraphView {
	readonly #data: () => PageData;
	readonly #links = getLinks();
	readonly config = config;

	constructor(data: () => PageData) {
		this.#data = data;
	}

	get #page() {
		return this.#data();
	}

	empty = $derived(!this.#page.roots.length);

	coverage = $derived({
		roots: formatNumber(this.#page.coverage.roots),
		delegations: formatNumber(this.#page.coverage.delegations)
	});

	tree = $derived.by(() => {
		const tree = this.#page.tree;
		if (!tree) return null;
		const hierarchy = stratify<GraphNode & { label: string }>()
			.id((d) => d.id)
			.parentId((d) => d.parentId)(tree.nodes.map((n) => ({ ...n, label: short(n.title) })));
		return {
			hierarchy,
			truncated: tree.truncated,
			title: hierarchy.data.title,
			nodes: formatNumber(tree.nodes.length),
			/** One row of 32 px per leaf, so labels of siblings never collide. */
			height: `${Math.max(320, hierarchy.leaves().length * 32)}px`
		};
	});

	readonly treePadding = { top: 8, right: 56, bottom: 24, left: 56 };

	roots = $derived(
		this.#page.roots.map((r) => ({
			...r,
			/** `aria-current` of the root the tree shows; absent on the others. */
			current: r.threadId === this.#page.tree?.rootId ? ('true' as const) : undefined,
			descendants: formatNumber(r.descendants),
			depth: formatNumber(r.depth),
			started: formatDate(r.startedAtMs),
			rootHref: this.#links.rootHref(r.threadId),
			flyHref: this.#links.threadHref(r.threadId)
		}))
	);
}
